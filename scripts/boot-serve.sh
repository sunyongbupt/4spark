#!/bin/bash
# dsv41 boot-serve: wait for workers -> serve (with retries). Called by dsv41-cluster.service at boot.
set -u
VAR=/opt/dsv41/var
LOG=$VAR/boot.log
mkdir -p "$VAR"
log(){ echo "$(date '+%F %T') $*" >> "$LOG"; }
rm -f "$VAR/engine-up"
cd /home/nvidia/NewModels/DS4.1 || { log "boot: repo dir missing"; exit 1; }

workers="spark2 spark3 spark5"
ok=0
for round in $(seq 1 40); do
  ok=1
  for w in $workers; do
    ssh -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new \
        nvidia@$w true 2>/dev/null || ok=0
  done
  [ "$ok" = 1 ] && break
  log "boot: waiting for workers (round $round/40)"
  sleep 30
done
if [ "$ok" != 1 ]; then
  log "boot: workers unreachable after wait — watchdog will retry"
  exit 1
fi
log "boot: all workers reachable — starting cluster"
for attempt in 1 2 3; do
  if bash ./start-tp4-switchless.sh serve >/dev/null 2>>"$LOG"; then
    touch "$VAR/engine-up"
    log "boot: cluster up (attempt $attempt)"
    exit 0
  fi
  log "boot: serve failed (attempt $attempt) — cleaning and retrying in 60s"
  bash ./start-tp4-switchless.sh stop >>"$LOG" 2>&1 || true
  sleep 60
done
log "boot: serve failed 3x — giving up (watchdog will retry)"
exit 1
