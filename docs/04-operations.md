# 04 · 运维：开机自启 / 顺序关机 / 看门狗 / 防火墙

全部单元在 `systemd/`（root 安装到 `/etc/systemd/system/`，`daemon-reload`）。

| 单元（head） | 作用 |
|---|---|
| `dsv41-cluster.service` | oneshot + RemainAfterExit。**ExecStart** = `boot-serve.sh`：等 3 台 worker SSH 可达（30s 一轮、40 轮）→ `serve`，失败自动重试 3 次（间隔 60s，每次先 stop 清场）；**ExecStop** = 上游 `start-tp4-switchless.sh stop`（依次停 worker 容器、再停 head）。`TimeoutStopSec=900` |
| `dsv41-gateway.service` | :8890 网关/看板，`Restart=always` |
| `dsv41-fw.service` | iptables：8888 仅允许 head 本机 + 3 台 worker；其余客户端必须走 8890 网关鉴权 |
| `dsv41-watchdog.timer` | 每 5 分钟探活 `/health`：曾正常 → 现在不健康 ⇒ `restart dsv41-cluster` |
| `dsv41-compact.timer`（四台） | 每 90s `vm.compact_memory=1`（issue #23 碎片防护） |
| `dsv41-gpu-clock.service`（四台） | 开机 `-lgc 0,2200` |

`systemctl is-enabled` 应全 enabled（含 docker）；`dsv41-watchdog.timer`、
`dsv41-compact.timer` 为 timers.target.wants。

## 4.1 boot-serve.sh 的设计要点

- **等待 worker**：head 先起时 worker 可能还在启动，30s 一轮探 SSH（40 轮 ≈ 20 分钟上限）；
- **重试**：serve 失败先 stop 清场再重试，3 次失败退出（exit 1 → unit failed →
  看门狗 5 分钟内接管再试）；
- **健康标记**：成功后 touch `/opt/dsv41/var/engine-up`；看门狗只在该标记存在时
  才重启（避免和正在进行的首次启动打架）；
- **HOME/PATH 必须显式**：unit 里 `Environment=HOME=/home/<user>`（设成仓库目录会让
  `~/nccl-2.30.7` 与 `~/.ssh` 全部解析错误——我们踩过）；PATH 要加 `~/.local/bin`
  （`hf` CLI 在那儿，缺了 serve 直接报 "hf CLI missing"）；
- serve 的完整引擎日志在上游 `logs-tp4-switchless/dsv41.log`，boot 过程日志在
  `/opt/dsv41/var/boot.log`（两处分开看）。

## 4.2 顺序关机语义

`systemctl stop dsv41-cluster`（或系统 shutdown 触发 ExecStop）→ 上游 stop 脚本
先 SSH 到 worker 停容器 → 最后停 head 容器。中断/掉电场景：下次开机
boot-serve 重新拉起并**替换**残留容器（serve 自带预检+替换语义）。

## 4.3 断电演练记录（2026-11-29 凌晨，四台同时 reboot）

- 四台 2 分钟内 SSH 全部回来（WiFi 自动重连）；
- boot-serve 自动等待 → 拉起：**attempt 1 失败**（恢复窗口内一次校园网 WiFi 抖动
  + spark2 刚重启后 RoCE GID 表分钟级不稳，见 07）→ **attempt 2 自动成功**；
- 恢复后全链路（鉴权 401/200、对话、看板、直连 8888 被拒）全部通过。

结论：重试 3 次 + 看门狗兜底的双层设计在真实抖动下有效。

## 4.4 防火墙语义

`fw.sh`（`dsv41-fw.service`）在管理口（`wlP9s9`）上：

```
-A INPUT -i wlP9s9 -p tcp --dport 8888 -s <worker1-mgmt-ip> -j ACCEPT   # ×3 workers
-A INPUT -i wlP9s9 -p tcp --dport 8888 -j REJECT                        # 其他外部来源
-A FORWARD -i wlP9s9 -p tcp --dport 8888 -j REJECT                      # bridge 场景兜底
```

head 本机到自身 8888 走 lo 不受影响；worker 上的评测脚本可直连；外部客户端一律
走 8890 网关（Bearer key）。`ExecStop` 精确删除这五条规则。

## 4.5 看门狗的防误杀

三重条件才动手：`engine-up` 标记存在（说明曾经成功）+ `/health` 超时 + 不在
boot-serve 运行窗口。日志 `journalctl -t dsv41-watchdog`。
