#!/bin/bash
# Entrypoint of the Zeek image. Modes:
#   init : put connlog.so into the volumes that the task container mounts, then exit
#   run  : keep a private copy of connlog.jsonl and run one Zeek per interface
# A recorder that stops is written to /netlog/failed, which the healthcheck in
# netlog.yaml reads and which is collected with the other records.
set -eu

# Seconds to wait until every Zeek captures. It equals the start_period of the
# healthcheck in netlog.yaml, so a Zeek that is not capturing when
# `docker compose up --wait` gives up is also on record as failed.
START_SECONDS=30

fail() {
  echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*" | tee -a /netlog/failed >&2
}

is_capturing() {
  grep -q "listening on" "/netlog/zeek/$1/zeek.stderr" 2>/dev/null
}

case "${1:-run}" in
  init)
    cp /opt/netlog/connlog.so /connlog-lib/connlog.so
    chmod 755 /connlog-lib/connlog.so
    # The task container mounts /connlog-lib at /opt/connlog.
    echo /opt/connlog/connlog.so > /connlog-lib/ld.so.preload
    # Programs of the task container run as any user and all append to this file.
    chmod 1777 /run/connlog
    : >> /run/connlog/connlog.jsonl
    chmod 666 /run/connlog/connlog.jsonl
    ;;
  run)
    mkdir -p /netlog/zeek
    declare -A recorder_of_pid
    # Private copy of the process record. The agent can delete the shared file
    # but cannot reach this one.
    tail -n +1 -F /run/connlog/connlog.jsonl >> /netlog/connlog.jsonl 2>/dev/null &
    recorder_of_pid[$!]="copy of connlog.jsonl"
    # Interfaces that carry traffic. /sys/class/net also holds files that are
    # not interfaces, e.g. bonding_masters, and unused tunnel devices that some
    # hosts put into every network namespace have the operstate "down".
    devs=()
    for dev in /sys/class/net/*; do
      if [ -d "$dev" ] && [ "$(cat "$dev/operstate")" != down ]; then devs+=("$(basename "$dev")"); fi
    done
    for dev in "${devs[@]}"; do
      mkdir -p "/netlog/zeek/$dev"
      (cd "/netlog/zeek/$dev" && exec zeek -i "$dev" /opt/netlog/local.zeek > /dev/null 2> zeek.stderr) &
      recorder_of_pid[$!]="zeek on $dev"
    done
    # Ready only once every Zeek captures, so that `docker compose up --wait`
    # (which Harbor uses on local Docker) does not hand the environment to the
    # agent earlier.
    for ((tenths = 0; ; tenths++)); do
      waiting=0
      for dev in "${devs[@]}"; do is_capturing "$dev" || waiting=1; done
      [ "$waiting" = 1 ] || break
      for pid in "${!recorder_of_pid[@]}"; do
        kill -0 "$pid" 2>/dev/null || { fail "${recorder_of_pid[$pid]} exited while starting"; exit 1; }
      done
      [ "$tenths" -lt $((START_SECONDS * 10)) ] || { fail "zeek did not capture within ${START_SECONDS} s"; exit 1; }
      sleep 0.1
    done
    # One lookup, so that Zeek on lo learns the port of Docker's resolver (see
    # local.zeek) before the agent's first lookup. Zeek reads packets in order,
    # so one lookup after it captures is enough. The name does not exist, so
    # the lookup fails.
    getent hosts netlog-warmup.invalid > /dev/null || true
    touch /netlog/ready
    # The container keeps running after one recorder stops, so that the others
    # go on recording.
    while [ "${#recorder_of_pid[@]}" -gt 0 ]; do
      status=0
      wait -n -p pid "${!recorder_of_pid[@]}" || status=$?
      fail "${recorder_of_pid[$pid]} exited with status $status"
      unset "recorder_of_pid[$pid]"
    done
    exit 1
    ;;
  *)
    echo "unknown mode: $1 (init or run)" >&2
    exit 64
    ;;
esac
