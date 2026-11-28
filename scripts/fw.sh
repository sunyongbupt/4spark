#!/bin/bash
# dsv41 firewall: engine port 8888 is for head-local + workers only; everyone else uses gateway :8890 with API key.
WIF=wlP9s9   # management NIC; adjust per host
PORT=8888
case "$1" in
stop)
  iptables -D INPUT -i $WIF -p tcp --dport $PORT -s <worker1-mgmt-ip> -j ACCEPT 2>/dev/null
  iptables -D INPUT -i $WIF -p tcp --dport $PORT -s <worker2-mgmt-ip> -j ACCEPT 2>/dev/null
  iptables -D INPUT -i $WIF -p tcp --dport $PORT -s <worker3-mgmt-ip> -j ACCEPT 2>/dev/null
  iptables -D INPUT -i $WIF -p tcp --dport $PORT -j REJECT 2>/dev/null
  iptables -D FORWARD -i $WIF -p tcp --dport $PORT -j REJECT 2>/dev/null
  ;;
*)
  for ip in <worker1-mgmt-ip> <worker2-mgmt-ip> <worker3-mgmt-ip>; do
    iptables -C INPUT -i $WIF -p tcp --dport $PORT -s $ip -j ACCEPT 2>/dev/null || \
      iptables -I INPUT 1 -i $WIF -p tcp --dport $PORT -s $ip -j ACCEPT
  done
  iptables -C INPUT -i $WIF -p tcp --dport $PORT -j REJECT 2>/dev/null || \
    iptables -A INPUT -i $WIF -p tcp --dport $PORT -j REJECT
  iptables -C FORWARD -i $WIF -p tcp --dport $PORT -j REJECT 2>/dev/null || \
    iptables -I FORWARD 1 -i $WIF -p tcp --dport $PORT -j REJECT
  ;;
esac
