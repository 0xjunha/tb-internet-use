#!/bin/bash
# How much does the process record slow a task down? Start many short
# programs with and without the preload library and compare wall time.
#   usage: bench_overhead.sh [image]
set -euo pipefail
IMG="${1:-python:3.12-bookworm}"
HERE="$(cd "$(dirname "$0")" && pwd)"
TMP=$(mktemp -d)
docker run --rm --entrypoint cat netlog-pilot:dev /opt/netlog/connlog.so > "$TMP/connlog.so"
echo /opt/connlog/connlog.so > "$TMP/ld.so.preload"
LOOP='s=$(date +%s.%N); for i in $(seq 3000); do /bin/true; done; e=$(date +%s.%N); echo "spawn3000 $(echo "$e - $s" | bc -l 2>/dev/null || python3 -c "print($e-$s)")";
s=$(date +%s.%N); for i in $(seq 200); do python3 -c "pass"; done; e=$(date +%s.%N); python3 -c "print(\"python200\", $e-$s)";
s=$(date +%s.%N); for i in $(seq 300); do curl -s -o /dev/null http://127.0.0.1:9/ ; done; e=$(date +%s.%N); python3 -c "print(\"curl300-refused\", $e-$s)"'
for mode in off on off on; do
  if [ "$mode" = on ]; then
    M="-v $TMP/connlog.so:/opt/connlog/connlog.so:ro -v $TMP/ld.so.preload:/etc/ld.so.preload:ro --tmpfs /run/connlog:mode=1777"
  else M=""; fi
  echo "== preload $mode"
  docker run --rm --network none $M "$IMG" bash -c "$LOOP" 2>&1 | sed 's/^/   /'
done
rm -rf "$TMP"
