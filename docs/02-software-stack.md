# 02 · 软件栈：权重、NCCL 补丁、镜像离线源码链

## 2.1 权重：一份下载 + 环形分发（不要每台各自走 WAN）

`deepseek-ai/DeepSeek-V4.1-Flash-1017` @ rev `1bae0e1088993b9b82de08f59de5be5a34e42170`
= 475 GiB / 48 safetensors。出口按 IP 共享限流（TriSpark 同款），三台各下一份等于
1.4TB 且互相挤。正确姿势：

1. 任意一台下载（`hf-mirror.com` 国内可达）；
2. 本地 dereference 硬链接成真目录（`cp -rlL snapshot/. ~/dsv41-model/`）；
3. 沿环的**直连边** rsync 并行推（我们实测 530-860 MB/s/流，单台 ~10-15 分钟）：
   b010→b829 + b010→43e8 并行（两条不同边），完成后 b829→9b70 或 43e8→9b70。

每台验证：48 个 safetensors + `config.json` + `model.safetensors.index.json`，
`du -sh ~/dsv41-model` ≈ 476G。

磁盘预算：权重 476G + Engram 落表 ~48G/台 + 镜像 ~70G —— 每台留 ≥700G。

## 2.2 sparkring 补丁版 NCCL 2.30.7

环上对角节点无直连，RoCE QP 无法走 IP 路由，原生 NCCL 的 Tree/PAT 建链必死。
唯一受支持的传输是 **sparkring 的 switchless-cycle 补丁版 NCCL**（仓库明确：
只有 `NCCL_SWITCHLESS_RING_ONLY` 的库才算数，`NCCL_SKIP_TREE_CONNECT` 不够）。

构建配方（aarch64，四台各自编译后**统一用一份二进制分发**并比对 sha256）：

```bash
# 源码: NVIDIA/nccl @ 73cf112295c33aee2b895f329f592f2a9b4b0f97 (v2.30.7-1 merge)
git init && git remote add origin https://github.com/NVIDIA/nccl.git
git fetch --depth 1 origin 73cf112295c33aee2b895f329f592f2a9b4b0f97 && git checkout -q FETCH_HEAD
# 补丁: FujitsuPolycom/sparkring spark_transport/nccl/nccl-2.30.7-dual-pci-domain.patch
# 校验: sha256 = 8e2b8715d62d2b07a74caca3778da0eff2e7b54caf8a184bb728f179a5d1eba4 (见 dual-pci-domain.json)
patch -p1 < ~/nccl-2.30.7-dual-pci-domain.patch
# CPU 兼容自测（可去 -Werror）
g++ -std=c++11 -O2 -Wall -Wextra tests/routing_handle/compat.cc -o /tmp/rht && /tmp/rht
# 编译
make -j$(nproc) src.build CUDA_HOME=/usr/local/cuda CUDA_LIB=/usr/local/cuda/lib64 \
     NVCC_GENCODE='-gencode=arch=compute_121,code=sm_121'
mkdir -p ~/nccl-2.30.7 && cp -a build/lib/libnccl.so* ~/nccl-2.30.7/
# 判据: grep -a -c SWITCHLESS_RING_ONLY ~/nccl-2.30.7/libnccl.so.2.30.7 == 1
```

要点：
- 四台独立编译的 sha256 **必然不同**（编译非确定性）——按上游文档要求"装同一份"，
  我们选一台产物作为 canonical `cat libnccl.so.2.30.7 | ssh peer 'cat > ~/nccl-2.30.7/...'`
  推到其余三台，再逐台 `sha256sum` + marker 比对；
- 本站主机有 CUDA 13.0，manifest 记录的参考构建是 CUDA 13.3——可编译、可服务；
- 构建产物 61-64MB，编译 ~7-10 分钟/台（GB10 20 核）；
- `NCCL_HOST_DIR=$HOME/nccl-2.30.7` 由上游 `start.sh` 以只读 bind-mount 覆盖容器内
  pip NCCL（`NCCL_OVERLAY_PIP=1`，ring 模式默认开）。**警告：容器内绝对不能同时
  出现第二份 NCCL**（DeepEP `check_nccl_so()` 会 abort）。

## 2.3 镜像：离线源码链（绕过构建期 github 依赖）

`Dockerfile.canary` / `Dockerfile.canary-roce` 的 fetch 阶段要在构建机上访问
github + pypi。我们一台 head 无 github、国内 pypi 慢，所以走**离线源码链**：

1. 在 github 可靠的机器（沙箱/任何能出的机器）跑上游 `scripts/fetch_runtime.sh
   /tmp/fetched all`——它下载 manifest 里每个 pinned commit 并 sha256 校验
   （sglang-canary / b12x-sg17 / roce_ring×9 / b12x-main），我们全部校验通过；
2. `tar czf fetched.tgz fetched` → 推到构建机 `runtime/fetched-local-roce/`；
3. 用变体 Dockerfile（`Dockerfile.canary-roce-local`）：把 fetch 阶段换成
   `COPY runtime/fetched-local-roce /fetched/`，其余阶段逐字节同上游；
4. `docker build -f Dockerfile.canary-roce-local --build-arg PIP_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple -t dsv41-4x-spark:canary-roce .`

注意 `.dockerignore` 里上游有 `runtime/fetched` 一行——放本地源码的目录名避开它
（我们用 `fetched-local-roce`）。构建产物 ~33.4GB，构建 ~20 分钟（tuna pip + 全套
CPU 单测自动跑）。

镜像分发（环上每台都要）：`docker save | ssh <fabric-ip> docker load` 沿直连边
并行链式推（9b70→b829 + 9b70→43e8 并行，43e8→b010 接力），33GB 一跳 ~2-4 分钟。

## 2.4 配置

`etc/env.tp4-switchless.example` 是本站生产 env 全文（占位 IP）。三条纪律：

1. **`start.sh` 只转发它认识的变量**——`DSV41_FAST_LOAD`、Rust 三件套、HF 离线、
   `SGLANG_ENABLE_TP_MEMORY_INBALANCE_CHECK` 等全部必须写进
   `EXTRA_CONTAINER_ENV`（空格分隔 KEY=VALUE），写顶层=静默无效（我们因此空转 7 次启动）；
2. 环上**不开** RoCE one-shot：`SGLANG_ROCE_ALLREDUCE=0`；**不开** `DSV41_L2_PREFETCH`
   （仅 one-shot 路径有收益，TriSpark G14 同结论）；
3. EP1 后权重更大：`MEM_FRACTION_STATIC=0.85`（引擎会精确报最低可行值，我们实测
   0.829），`MAX_TOTAL_TOKENS=2000000`（KV 池 ~1.42M token，单流 1M 上下文仍可）。

`dsv41-local-weights` worker 卷（NFS_SHARE=0）：

```bash
docker volume create --driver local --opt type=none \
  --opt device=/home/nvidia/dsv41-model --opt o=bind dsv41-local-weights
```

Engram 分片由 `./start-tp4-switchless.sh pack` 生成（~2GB/s，每台 2×23.6GiB，
head ~26s、worker ~40s）。

## 2.5 验收口径

启动成功后在 `logs-tp4-switchless/dsv41.log` 逐项核对生产线标志行：

```
[moe_b12x_next] armed: routed MoE on b12x_next a7d7d29b ...      # EP1 路由 MoE 已活
DSV41 shared-expert K padding: (5120, 576) -> (5120, 640)
DSV41 indexer chunked ... ARMED
Initialized DSpark draft runner ... gamma=5
max_total_num_tokens=..., chunked_prefill_size=4096, max_running_requests=16
DSV41 fast load: phase=...                                        # 防 livelock 的关键行
DSV41 hc_fused: first call ... bit-identical
```

缺任何一行 = 对应组件没生效（多半是变量没进容器）。
