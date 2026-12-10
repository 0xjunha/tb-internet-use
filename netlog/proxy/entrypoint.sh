#!/bin/sh
# Entrypoint of the recording proxy image. Modes:
#   init  : create the proxy CA and the bundle for the task container, then exit
#   run   : transparent proxy, one JSON line per request (see mitm_log.py)
#   check : exit 0 when the proxy accepts connections (the healthcheck)
#   rules : send the task's outbound IPv4 HTTP and HTTPS to the proxy, then exit.
#           It fails when no proxy listens in its network namespace, e.g. when
#           proxy-main-network.yaml was left out on an unrestricted network.
set -eu

# Port of the proxy in the task's network namespace. netrecord.py knows it, to
# tell a program's connection to the proxy from the proxy's to the server.
# It is a port that task programs are unlikely to listen on.
PROXY_PORT=61080
# The proxy runs as this uid, so that the rules can leave its own connections
# alone. A program of the task running as this uid would bypass the proxy, so
# it is a uid that task images are unlikely to use.
PROXY_UID=4750
# Mark that Harbor's egress proxy (gost, local Docker with a restricted network)
# puts on its own connections. From GOST_MARK in Harbor 0.28.0,
# harbor/environments/docker/harbor-docker-egress-control-sidecar/bin/network-policy.
HARBOR_EGRESS_MARK=114514

case "${1:-run}" in
  init)
    python /opt/netlog-mitm/gen_ca.py /mitm-conf /mitm-ca
    chown -R "$PROXY_UID:$PROXY_UID" /mitm-conf /mitm-out
    chmod 644 /mitm-ca/*
    ;;
  run)
    # block_global=false: mitmproxy turns away clients with a public address by
    # default, so as not to be an open proxy. The clients here are the task's
    # programs, whose address is the container's, and a runner may give the
    # container a public one.
    # connection_strategy=lazy: in the pilot, eager (mitmproxy's default) gave
    # the same records except one request that netrecord.py could not join to
    # its connection. The `error` hook of mitm_log.py also relies on it, since
    # only under lazy does a request whose server connection never opened mean
    # an unreachable server.
    # Unbuffered, so that an error is in mitmdump.log before the process ends.
    export PYTHONUNBUFFERED=1
    # One line per start, so that a restart of the proxy is on record.
    echo "netlog-mitm started $(date +%s)" >> /mitm-out/mitmdump.log
    exec setpriv --reuid="$PROXY_UID" --regid="$PROXY_UID" --clear-groups \
      mitmdump --mode transparent --listen-port "$PROXY_PORT" --set confdir=/mitm-conf \
      --set block_global=false --set connection_strategy=lazy \
      -s /opt/netlog-mitm/mitm_log.py -q >> /mitm-out/mitmdump.log 2>&1
    ;;
  check)
    exec python -c "import socket; socket.create_connection(('127.0.0.1', $PROXY_PORT), 2)"
    ;;
  rules)
    "$0" check || { echo "no proxy listens on port $PROXY_PORT in this network namespace" >&2; exit 1; }
    # The container's own IPv4 addresses, which a program may reach on 80 or 443
    # without leaving the container.
    own_addresses=$(hostname -I | tr ' ' '\n' | grep -F . | paste -sd, -)
    # Priority -110 runs before Harbor's egress chain (priority dstnat, -100),
    # so with a restricted network the order is program, recording proxy,
    # Harbor's egress proxy, internet. Left alone are the recording proxy's own
    # connections, those of Harbor's egress proxy, and addresses that are not
    # on the internet, since only internet traffic is to be read. These are
    # loopback, the container's own addresses, private ranges, e.g. another
    # service of the task, link-local, and 100.64.0.0/10, the shared address
    # space (RFC 6598) that providers use inside their own networks. Loopback
    # and own addresses are listed rather than matched by
    # `fib daddr type local`, which needs a kernel module that some hosts lack,
    # e.g. Docker Desktop.
    # Only IPv4 is redirected, since netrecord.py pairs only IPv4 connections
    # to the proxy with the proxy's connections to the server. IPv6 traffic is
    # recorded by Zeek and connlog.so only.
    exec nft -f - <<EOF
table inet netlog_mitm {
  chain output {
    type nat hook output priority -110; policy accept;
    meta skuid $PROXY_UID return
    meta mark $HARBOR_EGRESS_MARK return
    ip daddr { 127.0.0.0/8, ${own_addresses:+$own_addresses, }10.0.0.0/8, 100.64.0.0/10, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16 } return
    meta nfproto ipv4 tcp dport { 80, 443 } redirect to :$PROXY_PORT
  }
}
EOF
    ;;
  *)
    echo "unknown mode: $1 (init, run, check or rules)" >&2
    exit 64
    ;;
esac
