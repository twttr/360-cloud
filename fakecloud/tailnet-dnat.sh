#!/bin/sh
set -eu

FAKECLOUD_IP=${FAKECLOUD_IP:-172.30.0.2}
DNS_IP=${DNS_IP:-172.30.0.3}

for port in 80 443; do
  iptables -t nat -C PREROUTING -i tailscale0 -p tcp --dport "$port" \
    -j DNAT --to-destination "$FAKECLOUD_IP:$port" 2>/dev/null || \
  iptables -t nat -A PREROUTING -i tailscale0 -p tcp --dport "$port" \
    -j DNAT --to-destination "$FAKECLOUD_IP:$port"
done

for protocol in tcp udp; do
  iptables -t nat -C PREROUTING -i tailscale0 -p "$protocol" --dport 53 \
    -j DNAT --to-destination "$DNS_IP:53" 2>/dev/null || \
  iptables -t nat -A PREROUTING -i tailscale0 -p "$protocol" --dport 53 \
    -j DNAT --to-destination "$DNS_IP:53"
done
