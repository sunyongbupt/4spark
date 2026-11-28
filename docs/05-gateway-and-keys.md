# 05 · 网关、监控看板与 API 密钥

`gateway/gateway.py`：**单文件、仅 stdlib**（http.server + http.client + hashlib），
head 上 `dsv41-gateway.service` 常驻 :8890。

## 5.1 路由

| 路径 | 鉴权 | 说明 |
|---|---|---|
| `GET /` | 无 | 监控看板（局域网可读，无敏感信息） |
| `GET /api/stats` | 无 | 四节点+引擎 JSON（4s TTL 缓存） |
| `GET /api/keys` | X-Admin-Token | 列出（只给前缀+用量，不给明文） |
| `POST /api/keys` | X-Admin-Token | `{name, expires_days?}` → 新密钥（明文仅此一次） |
| `POST /api/keys/revoke` | X-Admin-Token | `{id}` 吊销 |
| `/health` | 无 | 透传引擎 |
| 其余（`/v1/*` 等） | `Authorization: Bearer dsv41-*` | 透传引擎，支持 SSE 流式 |

密钥存储：`/opt/dsv41/etc/api-keys.json` **只存 SHA-256**（+前缀/创建/过期/
last_used/uses），管理员令牌哈希在 `admin-token.sha256`；明文只在创建响应里出现
一次。每秒级写盘用 tmp+rename 原子替换，跨线程加锁。

## 5.2 数据采集

`scripts/collect-node.py`（四台 `/opt/dsv41/bin/`）：单行 JSON（mem/load/uptime/
GPU（`--query-compute-apps` 求和——GB10 的 `--query-gpu=memory.used` 是 N/A，这是
我们踩过的坑）/ 容器状态 / fabric+WiFi 口累计字节数 / 磁盘）。head 本机直接跑，
worker 走 SSH（`ControlMaster=auto ControlPersist=600`，一次建连后每轮 <100ms），
四台并行采样、失败降级返回 stale 标记。

引擎指标来自 `:8888/metrics`（需引擎 EXTRA_SGLANG_ARGS 带
`--enable-metrics --enable-metrics-for-all-schedulers`）+ `/get_server_info`。
解析时注意 Prometheus 指标带 `{labels}`，正则要放行（我们踩过）。

## 5.3 看板

无外部依赖的单页（暗色）：四节点卡片（内存/GPU/负载/磁盘条形、容器 chip、网络
速率由客户端对累计字节数做差）+ 引擎面板（running/queued/KV 占用/缓存命中 +
running-req 10 分钟 sparkline，纯 canvas）+ 密钥管理面板。管理员令牌存
localStorage；清空浏览器后凭 `credentials.txt` 重填。

## 5.4 部署清单

```bash
mkdir -p /opt/dsv41/{bin,etc,var} && chown -R nvidia:nvidia /opt/dsv41
install -m755 gateway.py /opt/dsv41/bin/          # BASE = /opt/dsv41（注意取上两级！）
install -m755 collect-node.py /opt/dsv41/bin/     # 四台
install -m755 boot-serve.sh watchdog.sh fw.sh /opt/dsv41/bin/
# 首次生成凭据（head）：
python3 - <<'PY'
import hashlib, json, secrets
etc='/opt/dsv41/etc'; sha=lambda s:hashlib.sha256(s.encode()).hexdigest()
admin=secrets.token_hex(16); key='dsv41-'+secrets.token_hex(24)
open(etc+'/admin-token.sha256','w').write(sha(admin)+'\n')
json.dump({'keys':[{'id':secrets.token_hex(6),'name':'initial','sha':sha(key),
  'prefix':key[:13],'created_at':0,'expires_at':None,'revoked_at':None,
  'last_used_at':None,'uses':0}]},open(etc+'/api-keys.json','w'),indent=2)
open(etc+'/credentials.txt','w').write(f'ADMIN_TOKEN={admin}\nAPI_KEY={key}\n')
PY
# systemd/ 单元安装 + enable（见 docs/04），防火墙 fw.sh 的 worker IP 改成自己的
```

⚠ 三个我们踩过的实现坑：
1. `BASE` 要取脚本目录的**上两级**（脚本在 `bin/` 下）否则 etc/var 全部指错、
   密钥永远 401；
2. GB10 的 `--query-gpu=memory.used` 返回 N/A，必须用 `--query-compute-apps` 求和；
3. Prometheus 解析要容忍 `{labels}`。
