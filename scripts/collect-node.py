#!/usr/bin/env python3
"""dsv41 node collector — prints one JSON line with system/GPU/container/net stats."""
import argparse
import glob
import json
import shutil
import subprocess
import time

FABRIC = ["enp1s0f0np0", "enp1s0f1np1", "enP2p1s0f0np0", "enP2p1s0f1np1", "wlP9s9"]


def mem():
    d = {}
    for line in open("/proc/meminfo"):
        k, v = line.split(":")
        if k in ("MemTotal", "MemAvailable", "MemFree"):
            d[k] = int(v.split()[0]) / 1048576.0  # GB
    return d


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _clean(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def gpu():
    d = {"used": None, "total": None, "util": None, "temp": None,
         "power": None, "board_temp": None}
    # GB10: --query-gpu=memory.used is N/A; per-process sum works
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=used_memory",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=6).stdout.strip()
        d["used"] = sum(float(x) for x in out.splitlines()
                        if x.strip().isdigit()) / 1024.0
    except Exception:
        pass
    try:  # util / die temp / power draw are supported on GB10
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=utilization.gpu,temperature.gpu,power.draw",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=6).stdout.strip().splitlines()
        row = [c.strip() for c in out[0].split(",")]
        d["util"], d["temp"], d["power"] = (_clean(x) for x in row[:3])
    except Exception:
        pass
    try:  # hottest ACPI board zone (millidegrees C)
        temps = []
        for z in glob.glob("/sys/class/thermal/thermal_zone*"):
            try:
                temps.append(int(open(z + "/temp").read()) / 1000.0)
            except Exception:
                pass
        d["board_temp"] = max(temps) if temps else None
    except Exception:
        pass
    return d


def containers():
    try:
        out = subprocess.run(
            ["docker", "ps", "--format", "{{.Names}}|{{.Status}}"],
            capture_output=True, text=True, timeout=6).stdout
        return [l.strip() for l in out.splitlines() if l.startswith("dsv41")]
    except Exception:
        return []


def net():
    d = {}
    for i in FABRIC:
        base = "/sys/class/net/" + i
        try:
            d[i] = {"rx": int(open(base + "/statistics/rx_bytes").read()),
                    "tx": int(open(base + "/statistics/tx_bytes").read()),
                    "carrier": int(open(base + "/carrier").read())}
        except Exception:
            pass
    return d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--role", default="worker")
    a = ap.parse_args()
    m = mem()
    la = open("/proc/loadavg").read().split()
    up = float(open("/proc/uptime").read().split()[0])
    du = shutil.disk_usage("/")
    g = gpu()
    print(json.dumps({
        "host": __import__("socket").gethostname(),
        "role": a.role, "ts": time.time(),
        "mem_total": m.get("MemTotal"), "mem_avail": m.get("MemAvailable"),
        "mem_used": round(m.get("MemTotal", 0) - m.get("MemAvailable", 0), 2),
        "load1": float(la[0]), "load5": float(la[1]), "load15": float(la[2]),
        "uptime_s": up,
        "gpu_used": g["used"], "gpu_total": g["total"], "gpu_util": g["util"],
        "temp": g["temp"], "power": g["power"], "board_temp": g.get("board_temp"),
        "containers": containers(),
        "net": net(),
        "disk_used": round((du.total - du.free) / 1073741824.0, 1),
        "disk_total": round(du.total / 1073741824.0, 1),
    }))


if __name__ == "__main__":
    main()
