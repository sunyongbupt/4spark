# 01 · 拓扑与网络

## 1.1 布线判据：别相信想象，用 ARP 实测

四台 Spark 每台两张 ConnectX-7 卡（4 个 200G 口：`enp1s0f0np0` / `enp1s0f1np1` /
`enP2p1s0f0np0` / `enP2p1s0f1np1`，对应 RDMA 设备 `rocep1s0f0` / `rocep1s0f1` /
`roceP2p1s0f0` / `roceP2p1s0f1`）。环形要求每条边两根线（双卡各一根，`f0→对端f1`）。

**接线必须实测**：给每个 fabric 口临时配一个测试地址后，从每台用原始套接字发 ARP
探测其余接口地址（代码见本文末尾），记录"哪个口能听到哪个 MAC 回应"。我们实测结论：

- 每条边两根线确认存在（双平面），且**每个口只会听到对端那一根线的回应**——
  回复端口归属 + 入端口响应两个特性合起来就能还原完整接线图；
- **同一条边的两个平面在机器内部同 L2 段**（卡间桥接），4 个独立广播域、无环路；
- 实际接线与我们最初从残留配置猜的"每边配对"不同——**猜的一定要验**。

实测拓扑（r0-r1-r2-r3-r0，每条边：平面1 `f0↔f1` + 平面2 `P2f0↔P2f1`）：

```
r0.f0 ══ e1 ══ r1.f1      r0.P2f0 ── e1' ── r1.P2f1
r1.f0 ══ e2 ══ r2.f1      r1.P2f0 ── e2' ── r2.P2f1
r2.f0 ══ e3 ══ r3.f1      r2.P2f0 ── e3' ── r3.P2f1
r3.f0 ══ e4 ══ r0.f1      r3.P2f0 ── e4' ── r0.P2f1
```

## 1.2 双平面编址（每边每平面独立 /24）

| 边 | 平面1（10.10.x.0/24） | 平面2（10.20.x.0/24） |
|---|---|---|
| e1 r0→r1 | r0.f0=10.10.1.10 ↔ r1.f1=10.10.1.11 | 10.20.1.10 ↔ 10.20.1.11 |
| e2 r1→r2 | r1.f0=10.10.2.10 ↔ r2.f1=10.10.2.11 | 10.20.2.10 ↔ 10.20.2.11 |
| e3 r2→r3 | r2.f0=10.10.3.10 ↔ r3.f1=10.10.3.11 | 10.20.3.10 ↔ 10.20.3.11 |
| e4 r3→r0 | r3.f0=10.10.4.10 ↔ r0.f1=10.10.4.11 | 10.20.4.10 ↔ 10.20.4.11 |

规则：**每根线自己的 /24**（环补丁按子网选口）；两个平面分开（`10.10` / `10.20`），
配合 dual-PCI-domain 补丁让四个 RDMA 设备全部被 NCCL 使用；MTU 9000；
避免 `198.18.0.0/15`（fake-DNS 段）。管理网走 WiFi（`wlP9s9`，校园网 DHCP），
RJ45 铜口（`enP7s7`）空置——配方默认的 `NCCL_SOCKET_IFNAME=enP7s7` 在本机不存在，
必须改（TriSpark 同款坑）。

## 1.3 netplan 落地（唯一不会被 NM 打回的地方）

TriSpark 的重要教训：systemd oneshot 或 `nmcli` 设 MTU 都会被 NetworkManager 重新
activate 打回 1500，**只有 netplan 本身持久**。写 `/etc/netplan/99-ring.yaml`
（先 `cp` 备份旧的 `99-nvidia-sync-cluster.yaml` 为 `.disabled`，那里面是不匹配
实际接线的旧编址）：

```yaml
network:
  version: 2
  renderer: NetworkManager
  ethernets:
    enp1s0f0np0:
      addresses: ["10.10.1.10/24"]   # ← 逐台逐口替换
      dhcp4: false
      dhcp6: false
      mtu: 9000
      optional: true                  # 永远不阻塞开机
    # ... 其余 3 个口同理
```

`netplan apply` 后验证（四台 × 4 口 × 对端全部 OK 才算过）：

```bash
ip -br addr | grep -E '10\.10\.|10\.20\.'
ping -c2 -W2 -q <peer>                          # 基础连通
ping -c2 -W2 -M do -s 8972 -q <peer>            # MTU 9000 大包
```

RDMA 带宽抽测（每条边任取一平面）：

```bash
# 对端: ib_send_bw -R -d rocep1s0f1 -s 8388608 -n 64 &
# 本端: ib_send_bw -R -d rocep1s0f0 -s 8388608 -n 64 <peer-plane1-ip>
# 单平面 ~109-111 Gb/s 为正常
```

## 1.4 ARP 实测接线（零依赖，root 下运行）

```python
# arprobe.py — iface, target: 原始 ARP 请求，只接受目标 IP 的 ARP 回复
import socket, struct, sys, time, threading

def mac_of(iface):
    return open('/sys/class/net/%s/address' % iface).read().strip()

def probe(iface, target, timeout=0.8, results=None, key=None):
    try:
        smac = bytes.fromhex(mac_of(iface).replace(':', ''))
        pkt = (b'\xff'*6) + smac + struct.pack('!H', 0x0806)
        pkt += struct.pack('!HHBBH', 1, 0x0800, 6, 4, 1)
        pkt += smac + socket.inet_aton('0.0.0.0') + b'\x00'*6 + socket.inet_aton(target)
        s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0003))
        s.bind((iface, 0x0003)); s.settimeout(timeout); s.send(pkt)
        end = time.time() + timeout
        while time.time() < end:
            try: data = s.recv(2048)
            except socket.timeout: break
            if len(data) < 42 or struct.unpack('!H', data[12:14])[0] != 0x0806: continue
            arp = data[14:]
            if struct.unpack('!H', arp[6:8])[0] != 2: continue
            spa = socket.inet_ntoa(arp[14:18])
            if spa != target: continue
            results[key] = ':'.join('%02x' % b for b in arp[8:14]); return
    except Exception: pass

if __name__ == '__main__':
    ifaces, targets = sys.argv[1].split(','), sys.argv[2:]
    results, ths = {}, []
    for ifc in ifaces:
        for t in targets:
            th = threading.Thread(target=probe, args=(ifc, t, 0.8, results, '%s %s' % (ifc, t)))
            th.start(); ths.append(th)
    for th in ths: th.join()
    for ifc in ifaces:
        for t in targets:
            r = results.get('%s %s' % (ifc, t))
            if r: print('%s -> %s via %s' % (ifc, t, r))
```

用法：每台把四个口配同一批临时测试地址，然后
`python3 arprobe.py <本机4口逗号分隔> <其余所有测试地址...>`，MAC 第 5-6 字节
就是机器短名（`4c:bb:47:2f:b8:2a` → b829），对照接口 MAC 前缀即可还原接线。
ARP 是 L2 广播、不跨路由，结果就是物理事实。

## 1.5 管理面杂项

- `/etc/hosts` 写入 `spark1..spark5` 逻辑名 → 管理 IP；
- **清掉 NVIDIA Sync 工具的残留**：`~/.ssh/config` 里的旧条目（指向已失效的
  10.100.x）会让 `ssh spark2` 走错地址——ssh config 优先于 /etc/hosts；
- 管理网若走 WiFi：`GLOO/NCCL_SOCKET_IFNAME` 填 WiFi 口名，不要信配方默认；
- 校园网偶发 WiFi 重关联抖动（分钟级）：自愈逻辑见 `docs/04`。
