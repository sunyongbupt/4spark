# 03 · 主机调优与 64 KiB 内核统一（TriSpark 借鉴项落地）

一键脚本 `scripts/host-tune.sh apply`（root），覆盖以下全部项；`host-tune.sh status` 回读。

## 3.1 GPU 锁频（G11，预防时钟锁存 + 防 rank 拖累）

```bash
nvidia-smi -lgc 0,2200
```

做成 `dsv41-gpu-clock.service`（`systemd/`）开机自启。GB10 有一个阴险故障：
serving 态 SM 钉 500~900 MHz、`Clocks Event Reasons` 全部 Not Active、功耗 8-10W、
`-lgc` 下发成功但无效、热重启无效——**唯一解法是拔 AC 断电 1~5 分钟**
（判据必须在起服务之后取；冷启动空闲 208 MHz 是正常 DVFS 不是锁存）。
四机 TP4 每层 all-reduce 全员等待，一台被锁存全场变慢 ~45%。四台锁频后实测
2190 MHz 一致。

## 3.2 NVMe：中断合并关闭 + APST 保活（G15/G16）

Engram 行读取是 4KiB 级小读：中断合并开启时每次要等"8 次完成或 100µs 定时器"，
TriSpark 作者实测 8 流时 GPU 因等 Engram 行空转过 1.5 s。

```bash
# 运行时关闭合并（DGX 的 unit: nvidia-nvme-interrupt-coalescing.service → mask）
nvme set-feature /dev/nvme0 -f 0x08 -v 0
systemctl mask --now nvidia-nvme-interrupt-coalescing.service
# APST 保活（ TriSpark: 8 流 +3%，避免盘休眠唤醒的秒级停顿）
echo 'options nvme_core default_ps_max_latency_us=2000000' > /etc/modprobe.d/dsv41-nvme.conf
update-initramfs -u     # nvme_core 从 initramfs 加载，只写 modprobe.d 不重建=没写
```

## 3.3 内存 sysctl（G17）

```bash
cat > /etc/sysctl.d/99-dsv41.conf <<'EOF'
vm.watermark_boost_factor = 0
vm.swappiness = 10
EOF
sysctl -p /etc/sysctl.d/99-dsv41.conf
```

⚠ 与 issue #23 相关的两个参数（`vm.min_free_kbytes`、`vm.watermark_scale_factor`）
**不要动**：加载后内存已碎片化，调大会立刻 livelock。

## 3.4 headless（G10/G19）

桌面栈白吃内存且占着 `/dev/dri/card0`（display carve-out）：

```bash
systemctl set-default multi-user.target
systemctl disable --now gdm.service gdm3.service
```

回退：`systemctl set-default graphical.target && systemctl start gdm`。
（注意 TriSpark 6.3 的坑：`gdm3.service` 是 alias，alias 不能 `start`，要 `gdm`。）

## 3.5 内存碎片防护（issue #23，配合 MiAI 栈）

GB10 UMA 下驱动分配=不可移动主机页，加载权重与页缓存交替进行会把 buddy
allocator 打碎：`/proc/buddyinfo` zone Normal 的 order-8+ 从数千跌到个位、
order-10+ 归零后驱动拿不到物理连续块。防护：`dsv41-compact.timer` 每 90 秒
`sysctl vm.compact_memory=1`（加载窗口的保险，已四台启用）。
观察判据：`grep Normal /proc/buddyinfo`，order10+ 两列为 0 时危险。
**不要**用 `vm.min_free_kbytes`/`watermark_scale_factor` 解决（会 livelock）。

## 3.6 64 KiB 页内核统一（四台 `7.0.0-1019-nvidia-64k`）

价值：`MemTotal 121.69 → 123.79 GiB`（+2.10 GiB 纯页表开销下降），长上下文场景
真金白银。我们四台的路径总结（TriSpark 的 MOK/DKMS/memory-saver 链条对 MiAI 栈
**不需要**——Ubuntu 签名内核可直接引导）：

```bash
apt-get install -y linux-image-7.0.0-1019-nvidia-64k linux-modules-7.0.0-1019-nvidia-64k \
                   linux-headers-7.0.0-1019-nvidia-64k linux-tools-7.0.0-1019-nvidia-64k \
                   linux-modules-nvidia-580-open-7.0.0-1019-nvidia-64k
# 驱动版本核对（ TriSpark: 档案 +2 后缀是正常的）
modinfo -k 7.0.0-1019-nvidia-64k -F version nvidia     # == 580.178.04
```

GRUB 钉默认（root UUID 逐台不同）：

```bash
UUID=$(findmnt -n -o SOURCE / | grep -oE 'UUID=[a-f0-9-]+' | cut -d= -f2)
cat > /etc/default/grub.d/zz-dsv41-kernel.cfg <<EOF
GRUB_DEFAULT="gnulinux-advanced-$UUID>>gnulinux-7.0.0-1019-nvidia-64k-advanced-$UUID"
EOF
update-grub && grub-script-check /boot/grub/grub.cfg
```

试起判据必须是**开机后回读**（`uname -r` / `getconf PAGESIZE`=65536 /
`MemTotal`≈123.79 GiB），命令成功≠生效（TriSpark 同款：我们一台"重试第二次才上去"）。

### unattended-upgrades 的坑（我们实测）

自动升级会**安装全新版本号的内核**（我们一台被装入了发布两周的新内核）并顶掉
"最新内核"位，让所有 GRUB 钉法失效，GRUB 默认/one-shot 双双被无视。收尾：

```bash
apt-mark hold <全部已装内核 image/modules 包>          # 逐包 hold
cat > /etc/apt/apt.conf.d/51dsv41-nokernel-auto <<'EOF'
Unattended-Upgrade::Package-Blacklist {
        "linux-image-";
        "linux-modules-";
        "linux-headers-";
        "linux-tools-";
};
EOF
# 若已被顶: purge 新内核套件 → update-grub → 让目标版本同时成为"最新"与"默认"
# ⚠ purge hold 状态的内核包必须: apt-get purge -y --allow-change-held-packages <pkgs>
```

回滚：GRUB 菜单里保留的 4K 项 + 已 hold 的旧套件，`unhold` 后重装即可；
权重、镜像、配置均不用动。

## 3.7 权重文件 ext4 碎片（可选，便宜）

`e4defrag /home/nvidia/dsv41-model`（每台 ~2 分钟；该版本不认 `-q`，进度条是 `\r`
刷新注意别吞进日志）。加载与 Engram 落表都吃顺序大块读。
