# 06 · 实测数据

平台：4× DGX Spark（GB10 / 128 GiB UMA / 4×200G ConnectX-7 双平面环形 /
内核 7.0.0-1019-nvidia-64k / 驱动 580.178.04 / SGLang dsv4.1 canary-roce /
TP=4 EP=1 / DSpark k=5 / 补丁版 NCCL 2.30.7 环传输）。
方法：同提示词贪心 A/B（256 输出 token，thinking off，第 2 轮取样）；
prefill 用唯一前缀防 radix-cache 污染（第二轮加时间戳标记）。

## 6.1 生产线迁移 A/B（2026-11-28，唯一变量日）

升级前 = MiaAI canary 镜像 / EP2 / 少量适配器；升级后 = canary-roce 镜像 /
**EP1** / 全套生产线适配器 + 主机调优（锁频、NVMe、sysctl、headless）。四机环。

| 指标 | 升级前 | 升级后 | Δ |
|---|---:|---:|---:|
| decode prose c1（聚合） | 35.4 tok/s | **43.6 tok/s** | +23% |
| decode c8（聚合） | 108.1 tok/s | **134.9 tok/s** | +25% |
| decode c16（聚合） | 165.8 tok/s | **205.2 tok/s** | +24% |
| prefill 64k（唯一前缀） | ~4,020 tok/s | **~5,000 tok/s** | +24% |
| prefill 117k（唯一前缀） | 3,843 tok/s | **4,728 tok/s** | +23% |

解读：
- decode 增益主要来自 **EP1**（MoE all-reduce 从"等最慢专家组"变为均衡切片）+
  b12x_next 确定性路由内核；prefill 增益主要来自 **prefill 序列并行 + fp8**（≥16k
  生效，chunk 4096）与 4KiB→64KiB 统一后的页表开销下降（幅度混合，未单独分离）；
- c1 的绝对值与提示词强相关（DSpark 接受率因内容而异），**对比请锁提示词**；
- 代价：KV 池 7.0M → 1.42M token（EP1 权重更大 + fraction 0.85）。单流 1M
  上下文不受影响；多路超长上下文并发容量下降。

## 6.2 参考运行参数

`max_running_requests=16`（CUDA graph bs 1-16）、`chunked_prefill_size=4096`、
`MEM_FRACTION_STATIC=0.85`、`max_total_num_tokens` 实测 ~1.42M、
`context_length=1048576`、启动到 `/health` 200 ≈ 3 分钟（autotune 缓存热）。

## 6.3 与三节点方案的对比口径

TriSpark（3 机全互连三角，TP3，另一引擎配方 spark-ds41f + sparknet one-shot RoCE）
公布 c1 prose 56.9 / c8 270.7 / prefill 32k 5,345。提示词与采样方式不同，**不可
直接对比**；结构差异：4 环每条边 400G 但无对角路径（bisection=1 链路），三角每对
节点 400G 全互连（prefill 占优）；4 环多一台的并行度（c16 容量、EP1 无专家组
straggler）。换引擎配方是另一个量级的工程（需重新过质量门），本站选择留在
MiaAI 生产线内消化改进。
