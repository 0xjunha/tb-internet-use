#!/bin/bash
# netlog sidecar. Modes:
#   init : copy the connlog library into the shared volume and exit
#   run  : mirror the process record and run one Zeek per interface
set -u
case "${1:-run}" in
  init)
    mkdir -p /connlog-lib /run/connlog
    cp /opt/netlog/connlog.so /connlog-lib/connlog.so
    chmod 755 /connlog-lib/connlog.so
    echo /opt/connlog/connlog.so > /connlog-lib/ld.so.preload
    chmod 1777 /run/connlog
    : >> /run/connlog/connlog.jsonl
    chmod 666 /run/connlog/connlog.jsonl
    ;;
  run)
    mkdir -p /netlog/zeek
    date -u +%s.%N > /netlog/started_at
    # Private copy of the process record: the agent can delete the shared
    # file but cannot reach this one.
    (tail -n +1 -F /run/connlog/connlog.jsonl >> /netlog/connlog.jsonl 2>/dev/null &)
    for dev in /sys/class/net/*; do
      i=$(basename "$dev")
      mkdir -p "/netlog/zeek/$i"
      (cd "/netlog/zeek/$i" && exec zeek -C -i "$i" /opt/netlog/local.zeek > zeek.stdout 2> zeek.stderr) &
    done
    ls /sys/class/net > /netlog/interfaces
    # Healthy only once every Zeek is capturing, so `docker compose up --wait`
    # (which Harbor uses) does not hand the environment to the agent earlier.
    for _ in $(seq 100); do
      ok=1
      for dev in /sys/class/net/*; do grep -q "listening on" "/netlog/zeek/$(basename "$dev")/zeek.stderr" 2>/dev/null || ok=0; done
      [ "$ok" = 1 ] && break
      sleep 0.1
    done
    # One throwaway lookup per few seconds until Zeek is up, so it learns the
    # resolver port before the agent's first lookup.
    (for _ in 1 2 3 4 5 6; do sleep 2; getent hosts netlog-warmup.invalid >/dev/null 2>&1; done &)
    touch /netlog/ready
    exec sleep infinity
    ;;
esac
