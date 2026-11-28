# 07 · 踩坑与恢复手册

按"现象 → 根因 → 处置"排列，全部为本站实际发生。

## 7.1 pageable H2D 拷贝 livelock（★★★ 本站首次发现，最高优先级）

**现象**：启动时 rank 显存映射到 ~74 GiB 后，权重加载线程全部卡死在
`param.copy_(loaded_weight)` → native 栈为 `cuMemcpyHtoDAsync` 自旋。特征：
GPU util 1%、PSI memory=0、无 NVRM 错误、MemAvailable 充足、**新起一个 CUDA
进程做 512MB 拷贝一切正常**；串行加载和 8 线程异步加载同样死；四台 100% 复现；
换 4K/64K 内核不影响。

**根因**：原生加载器从 pageable 内存（mmap checkpoint / 普通匿名页）发起 H2D，
驱动在此平台（580.178.04）映射量 ~74GiB 后进入 livelock。

**处置**：`DSV41_FAST_LOAD=1`（pinned slab 预读路径，天然绕开 pageable 拷贝）。
加载耗时从"永远"变为 2.5s/阶段。

**衍生坑**：`DSV41_FAST_LOAD` 写在 `.env` 顶层**不会进容器**——`start.sh` 只转发
它认识的变量，必须放进 `EXTRA_CONTAINER_ENV`。我们因此空转了 7 次启动才定位
（每次失败都像别的原因）。

## 7.2 内存平衡守护误杀（4-HCA 双平面特有）

**现象**：fast load 修好后又死于
`RuntimeError: The memory capacity is unbalanced. pre_model_load_memory=98.3,
local_gpu_memory=112.5, 0.9×=101.2`。OS 侧 MemAvailable 全程 117GB 不掉（采样器
证明），即差额在 CUDA/驱动侧：4 HCAs × 双平面的 NCCL 传输缓冲使 rank0 的采样点
比 worker 低 ~14 GiB（三节点三角 2-HCA 不会过 0.9 阈值，4 环双平面会）。

**处置**：`SGLANG_ENABLE_TP_MEMORY_INBALANCE_CHECK=0`（源码内置开关，降级为
warning）。代价：真实失衡也只警告——四台是我们完全控制的专属集群，可接受。

## 7.3 Rust 工具链探测挂死（canary 镜像已知问题的国内变体）

**现象**：scheduler 卡在 `rust_extensions/loader.py → cargo --version`，时快时慢
（快时 77s 报 "failed to query the Rust toolchain" 走 PIL 路径，慢时无限挂起）。

**根因**：镜像里 cargo 是 rustup shim，工作目录有 `rust-toolchain.toml` 钉版本，
rustup 会去 static.rust-lang.org 下载——国内网络时通时断。

**处置**（三个变量都要进 `EXTRA_CONTAINER_ENV`）：
`RUSTUP_TOOLCHAIN=stable-aarch64-unknown-linux-gnu CARGO_NET_OFFLINE=true SGLANG_RUST_BUILD_MODE=never`

## 7.4 "变量没生效"类问题的统一排查法

启动日志（`logs-tp4-switchless/dsv41.log`）里 grep 生产线标志行
（见 docs/02 §2.5）。缺哪行=哪个组件没活。快速自检容器内：
`docker exec dsv41-<x> env | grep <VAR>`。万能根因：`start.sh` 只转发白名单变量。

## 7.5 RoCE GID 漂移窗口（TriSpark #40/#41 同款）

**现象**：任意节点重启/驱动重载后数分钟内，NCCL 预检报
`Ring: no common IPv4 RoCE v2 GID`（某些端口索引 2/3 的 IPv4 GID 暂缺或不齐）。

**处置**：等待收敛（分钟级）。boot-serve 的 3 次重试 + 看门狗在实践中全部自愈
（两次实测：attempt 2 成功）。集群运行中严禁对单台 `modprobe -r mlx5_ib`。
永久性漂移（link bounce 不恢复）：`modprobe -r mlx5_ib && modprobe mlx5_ib`
重载驱动（引擎停时）。

## 7.6 GPU 时钟锁存（TriSpark 6.1 同款，我们未发生但已预防）

serving 态 SM 钉 500~900MHz、Event Reasons 全 Not Active、`-lgc` 无效、重启无效
⇒ **拔 AC 断电 1~5 分钟**。预防：四台 `-lgc 0,2200` 锁频。判据在起服务后取
（冷启动 208MHz 是正常 DVFS）。

## 7.7 unattended-upgrades 劫持内核位

自动安装全新版本号内核（1025）并顶掉"最新"位，让 GRUB 默认钉与 one-shot
双双被无视（新内核 postinst 会重跑 update-grub）。处置：
`apt-mark hold` 全部内核包 + `/etc/apt/apt.conf.d/51dsv41-nokernel-auto` 黑名单
（见 docs/03 §3.6）。**purge hold 状态的包必须
`apt-get purge -y --allow-change-held-packages`**。

## 7.8 EP1 的内存分数

EP1 每 rank 权重更大，`MEM_FRACTION_STATIC=0.80` 会报
`Loaded weights leave no GPU memory for the KV cache ... minimum viable = 0.8284`
——引擎给出的最低值精确可信，设 0.85 + `MAX_TOTAL_TOKENS` 按 KV 容量下调。

## 7.9 head 的 systemd 服务环境

unit 里 `HOME` 必须是 `/home/<user>` 本身（设成仓库目录 → `~/nccl-2.30.7`、
`~/.ssh` 全错，症状是 "NCCL: no readable library" + "SSH key auth failed"）；
PATH 必须含 `~/.local/bin`（hf CLI）；普通用户 `systemctl start` 需 polkit，
脚本里统一走 `sudo`。

## 7.10 校园网抖动

管理网走 WiFi（DHCP 10.x/16）时会遇到分钟级全网 SSH 超时（自愈），跨会话操作
前先 ping；机器实际宕机的概率远小于路径抖动。IP 由 DHCP 分配，路由器重启可能
变化——失联先查 DHCP 表。

## 7.11 其他一次性坑

- `apt-get purge` 处于 hold 的包要 `--allow-change-held-packages`（见 7.7）；
- `update-grub` 后判断默认项要看 grub.cfg 的 `set default=` 行，别信
  "entry 0"（TriSpark 同款）；
- `e4defrag` 不认 `-q`，进度条 `\r` 刷新别吞进日志；
- SSH 批量远端：脚本走磁盘路径、密码走 tty（`-t` 会把 stdin 当密码读）；
- 远端后台化用 `nohup ... & disown` 且输出重定向到文件；
- gateway 的 `BASE` 若按脚本目录取，会指到 `bin/etc`——要取上两级。
