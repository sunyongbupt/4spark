#!/bin/bash
# dsv41 host tuning (borrowed from TriSpark docs/01 gap list): run as root: host-tune.sh <apply>
set -u
MODE=${1:-apply}
SYS=/etc/sysctl.d/99-dsv41.conf

if [ "$MODE" = status ]; then
  echo "gdm: $(systemctl is-active gdm 2>/dev/null)"; echo "default: $(systemctl get-default)"
  echo "clocks: $(nvidia-smi --query-gpu=clocks.sm --format=csv,noheader)"
  echo "coalesce-units: $(systemctl list-unit-files 2>/dev/null | grep -iE "coalesc|nvme" | head -5 | tr "\n" " ")"
  for n in /sys/class/nvme/nvme*; do echo "$n apst: $(cat $n/power/pm_timeout 2>/dev/null || echo na)"; done
  grep -h . /proc/sys/vm/watermark_boost_factor /proc/sys/vm/swappiness
  exit 0
fi

# 1) GPU clock floor/ceiling lock (prevents P8 downclock + rank straggler)
nvidia-smi -lgc 0,2200 >/dev/null 2>&1 && echo "lgc set" || echo "lgc FAILED"

# 2) sysctl
cat > $SYS <<'EOF'
vm.watermark_boost_factor = 0
vm.swappiness = 10
EOF
sysctl -q -p $SYS && echo "sysctl applied"

# 3) NVMe APST latency: keep drives awake (TriSpark G16: +3% c8, avoids 1.5s Engram stalls)
cat > /etc/modprobe.d/dsv41-nvme.conf <<'EOF'
options nvme_core default_ps_max_latency_us=2000000
EOF
update-initramfs -u >/dev/null 2>&1 && echo "apst modprobe.d + initramfs done"

# 4) NVMe interrupt coalescing off (runtime + find DGX unit to mask)
if command -v nvme >/dev/null 2>&1; then
  for d in /dev/nvme0 /dev/nvme1; do
    [ -e "$d" ] && nvme set-feature "$d" -f 0x08 -v 0 >/dev/null 2>&1 && echo "coalescing off $d"
  done
fi
for u in $(systemctl list-unit-files 2>/dev/null | grep -iE "coalesc" | awk "{print \$1}"); do
  systemctl mask --now "$u" && echo "masked $u"
done

# 5) headless: stop GNOME, free ~6 GiB on UMA
systemctl set-default multi-user.target
systemctl disable --now gdm.service gdm3.service 2>/dev/null
systemctl stop gdm gdm3 display-manager 2>/dev/null
echo "headless applied (rollback: systemctl set-default graphical.target && systemctl start gdm)"
echo "TUNE-DONE on $(hostname)"
