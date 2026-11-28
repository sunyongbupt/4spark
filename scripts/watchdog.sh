#!/bin/bash
# dsv41 watchdog: if the engine was up before but is unhealthy now, restart the cluster service.
VAR=/opt/dsv41/var
if [ -f "$VAR/engine-up" ]; then
  if ! curl -sf -m 10 http://127.0.0.1:8888/health >/dev/null 2>&1; then
    logger -t dsv41-watchdog "engine unhealthy — restarting dsv41-cluster.service"
    rm -f "$VAR/engine-up"
    systemctl restart dsv41-cluster.service
  fi
fi
