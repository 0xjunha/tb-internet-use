#!/bin/bash
# Bring up the fake internet on this Docker host:
#   1. (re)start dockerd so containers resolve names through the fake DNS,
#   2. put the TEST-NET addresses on the host loopback,
#   3. create a throwaway CA and one server certificate for every fake name,
#   4. start fakenet.py.
# Meant for a disposable machine or CI runner: it restarts the Docker daemon.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
STATE="${1:?usage: setup.sh <state-dir>}"
mkdir -p "$STATE/ca"
IPS=$(python3 - "$HERE/hosts.json" <<'PY'
import json,sys
c=json.load(open(sys.argv[1]))
print(" ".join(sorted({c["dns"],*c["hosts"].values(),*c["extra_ips"].values()})))
PY
)
NAMES=$(python3 -c "import json,sys;print(' '.join(json.load(open(sys.argv[1]))['hosts']))" "$HERE/hosts.json")

# Containers resolve through Docker's embedded DNS, which forwards to the
# nameserver in this resolv.conf. A loopback nameserver is queried from the
# host side, so lookups keep working when Harbor's egress sidecar restricts the
# container (the same situation as a host running systemd-resolved).
DNS=$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['dns_host_loopback'])" "$HERE/hosts.json")
echo "nameserver $DNS" > "$STATE/resolv.conf"
if ! grep -qs "$STATE/resolv.conf" "$STATE/dockerd.cmd" || ! pgrep -x dockerd >/dev/null; then
  pkill -x dockerd 2>/dev/null || true
  for _ in $(seq 20); do pgrep -x dockerd >/dev/null || break; sleep 0.5; done
  # dockerd gets its own view of /etc/resolv.conf; the host's file is untouched.
  echo "unshare -m: bind $STATE/resolv.conf over /etc/resolv.conf" > "$STATE/dockerd.cmd"
  nohup unshare -m sh -c "mount --bind '$STATE/resolv.conf' /etc/resolv.conf && exec dockerd" > "$STATE/dockerd.log" 2>&1 &
  for _ in $(seq 40); do docker info >/dev/null 2>&1 && break; sleep 0.5; done
fi

docker run --rm --network host --cap-add NET_ADMIN alpine:3.20 sh -c "for i in $IPS; do ip addr add \$i/32 dev lo 2>/dev/null || true; done; ip -4 -o addr show dev lo | wc -l"

if [ ! -f "$STATE/ca/ca.crt" ]; then
  openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/CN=netlog-pilot test CA" \
    -keyout "$STATE/ca/ca.key" -out "$STATE/ca/ca.crt" 2>/dev/null
  SAN=$( (for n in $NAMES; do echo "DNS:$n"; done; for i in $IPS; do echo "IP:$i"; done) | paste -sd, -)
  openssl req -newkey rsa:2048 -nodes -subj "/CN=fakenet" -keyout "$STATE/ca/server.key" -out "$STATE/ca/server.csr" 2>/dev/null
  openssl x509 -req -in "$STATE/ca/server.csr" -CA "$STATE/ca/ca.crt" -CAkey "$STATE/ca/ca.key" -CAcreateserial \
    -days 30 -extfile <(echo "subjectAltName=$SAN") -out "$STATE/ca/server.crt" 2>/dev/null
fi

[ -f "$STATE/fakenet.pid" ] && kill "$(cat "$STATE/fakenet.pid")" 2>/dev/null || true
sleep 0.5
nohup python3 "$HERE/fakenet.py" --state "$STATE" > "$STATE/fakenet.out" 2>&1 &
echo $! > "$STATE/fakenet.pid"
sleep 1.5
cat "$STATE/fakenet.out"

docker info --format 'dockerd up: {{.ServerVersion}}'
