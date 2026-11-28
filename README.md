# 4spark：四台 DGX Spark 无交换机环形组网，TP4 生产画像部署 DeepSeek-V4.1-Flash-1017

四台 NVIDIA DGX Spark（GB10 / ARM64 / 128 GiB 统一内存）以 **4×200G DAC 无交换机环形**
（每条边两根线、双平面独立编址）部署 `deepseek-ai/DeepSeek-V4.1-Flash-1017` 的全套落地记录：
环形寻址与网络、离线源码链与镜像构建、sparkring 补丁版 NCCL、TP4 生产画像（EP1 路由 MoE +
prefill 序列并行 + fast load 等）、TriSpark 式主机调优、64 KiB 页内核统一、开机自启/顺序关机、
网关鉴权与监控看板，以及我们实际踩过的全部坑。

上游配方：[MiaAI-Lab/DeepSeek-v4.1-Flash-DGX-Sparks](https://github.com/MiaAI-Lab/DeepSeek-v4.1-Flash-DGX-Sparks)
（TP4 生产线见其 `docs/tp4.md`）。NCCL 环形补丁：[FujitsuPolycom/sparkring](https://github.com/FujitsuPolycom/sparkring)。
主机调优项借鉴 [sunyongbupt/TriSpark](https://github.com/sunyongbupt/TriSpark) 的差距清单（G11/G15/G16/G17/G19）。
所有数字均为本站四机实测（同提示词 A/B），不是引用。

## 结论表

| 项 | 值 |
|---|---|
| 拓扑 | 4 台，每边 2×200G DAC（双卡双平面），无交换机；每边等效 400G，无对角直连 |
| 传输 | sparkring 补丁版 NCCL 2.30.7（dual-PCI-domain 累合补丁，四台同一二进制） |
| 引擎 | SGLang `dsv4.1` 分支（canary-roce 镜像，离线源码链构建），**EP_SIZE=1** + b12x_next 路由 MoE + prefill 序列并行 + fast load + 全套 TP4 适配器 |
| 上下文 | 1,048,576 token；KV 池 1.42M token（EP1 权重更大，`MEM_FRACTION_STATIC=0.85`，最低可行 0.829） |
| decode c1 | prose **43.6 tok/s**（升级前 EP2 35.4，+23%） |
| decode c8 聚合 | **134.9 tok/s**（升级前 108.1，+25%） |
| decode c16 聚合 | **205.2 tok/s**（升级前 165.8，+24%） |
| prefill 64k | **~5,000 tok/s**（升级前 ~4,020，+24%）；117k 4,728 |
| 冷启动 | ~3 分钟（fast load 权重装载 ~2.5 s/阶段） |
| 断电恢复 | 全集群断电演练通过：boot 自动等待 worker → serve，重试 3 次，看门狗 5 分钟兜底 |
| 页内核 | 四台统一 `7.0.0-1019-nvidia-64k`（65536 页，MemTotal 123.79 GiB） |

## 最重要的三个坑（先读，能省一整天）

1. **原生加载器在 GB10 + 驱动 580.178.04 上有 pageable H2D 拷贝 livelock**（本站首次发现）：
   rank 显存映射 ~74 GiB 后所有 `copy_` 永久挂起——GPU 空闲、PSI=0、无 NVRM 错误、
   新进程拷贝一切正常。**解法 = `DSV41_FAST_LOAD=1`**（pinned slab 路径绕开）。
   没有它，任何启动都会在 7 次里失败 7 次。且注意：**`start.sh` 只转发它认识的变量进容器**，
   `DSV41_FAST_LOAD` 写在 env 顶层无效，必须放进 `EXTRA_CONTAINER_ENV`。
2. **canary 镜像的 Rust 工具链探测会挂死**：rustup shim 按 `rust-toolchain.toml` 去
   static.rust-lang.org 下载（国内被墙），时快时慢地永久挂起 scheduler。
   解法 = `RUSTUP_TOOLCHAIN=stable-aarch64-unknown-linux-gnu` + `CARGO_NET_OFFLINE=true` +
   `SGLANG_RUST_BUILD_MODE=never`（同样必须进 `EXTRA_CONTAINER_ENV`）。
3. **GB10 时钟锁存**（TriSpark 同款）：serving 态 SM 钉 500~900 MHz、重启无效，
   唯一解法拔 AC 1~5 分钟。四台统一 `-lgc 0,2200` 锁频做预防（`dsv41-gpu-clock.service`）。

## 文档目录

| 文件 | 内容 |
|---|---|
| `docs/01-topology-and-network.md` | 环形布线判据（ARP 实测法）、双平面编址方案、netplan 落地、MTU 9000 验证 |
| `docs/02-software-stack.md` | 权重"一份下载+环形分发"、NCCL 补丁构建（pinned 源码+校验）、镜像离线源码链（绕过构建期 github）、`--allow-change-held-packages` |
| `docs/03-host-tuning.md` | 锁频 / NVMe 合并与 APST / 内存 sysctl / headless / 64 KiB 内核统一（含 unattended-upgrades 的坑） |
| `docs/04-operations.md` | 开机自启 + 顺序关机 + 看门狗 + 防火墙（systemd 单元全量）；断电演练记录 |
| `docs/05-gateway-and-keys.md` | :8890 网关（鉴权代理 + 监控看板 + API 密钥管理），单文件 stdlib 实现 |
| `docs/06-benchmarks.md` | 升级前后 A/B 实测全表与测量方法 |
| `docs/07-pitfalls-and-recovery.md` | 全部踩坑与恢复手册（pageable livelock / 内存平衡守护 / GID 漂移窗口 / 时钟锁存 / `--allow-change-held-packages` …） |

## 使用

```bash
git clone https://github.com/sunyongbupt/4spark
cp etc/env.tp4-switchless.example <repo>/NewModels/DS4.1/.env.tp4-switchless   # 改 IP
# systemd/ 下的单元按 docs/04 安装；scripts/ 与 gateway/ 按对应文档落位
cd <repo>/NewModels/DS4.1 && ./start-tp4-switchless.sh serve
```

API 调用（经网关，需密钥）：

```bash
curl http://<head>:8890/v1/chat/completions \
  -H "Authorization: Bearer dsv41-..." \
  -H "Content-Type: application/json" \
  -d '{"model":"deepseek-v4.1-flash","messages":[{"role":"user","content":"你好"}],"max_tokens":256}'
```

监控看板：`http://<head>:8890/`（四节点内存/GPU/负载/网络速率/容器健康 + 引擎 running/queued/KV 占用）。直连 8888 被防火墙限制为 head 本机 + 三台 worker。

## 本仓库刻意不写的内容

管理网 IP、机器序列号/主机名、API key 与管理员令牌、WiFi 凭据、校园网身份。
它们属于 node-local（ TriSpark 同款原则）：写进仓库就再也收不回来。文档里
`<head-mgmt-ip>` / `<workerN-mgmt-ip>` / `spark2` 等都是占位或逻辑名。

## 致谢与许可

- [MiaAI-Lab/DeepSeek-v4.1-Flash-DGX-Sparks](https://github.com/MiaAI-Lab/DeepSeek-v4.1-Flash-DGX-Sparks)（AGPL-3.0）：
  启动器 `start-tp4-switchless.sh`、boot.py、adapter 体系、TP4 生产线画像、NVMe Engram 全部出自该仓库，本站只做落地与调参。
- [FujitsuPolycom/sparkring](https://github.com/FujitsuPolycom/sparkring)：NCCL 环形传输补丁。
- [sunyongbupt/TriSpark](https://github.com/sunyongbupt/TriSpark)：主机调优差距清单与 GB10 时钟锁存手册。
- [knapcio](https://github.com/knapcio) / [rhys101](https://github.com/rhys101) / b12x / local-inference-lab 等：TP4 生产线的内核与适配器（详见上游 credits）。

本仓库文档与 `gateway/`、`scripts/` 中的自研脚本以 **AGPL-3.0-or-later** 发布（见 LICENSE / NOTICE）。
