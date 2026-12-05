#!/bin/bash
# Run the probe task under the four network conditions with Harbor's oracle
# agent on local Docker. No LLM, no Harbor Hub, no real internet.
#   usage: run_pilot.sh <work-dir> <state-dir> [tag]
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
WORK="${1:?work dir}"; STATE="${2:?state dir}"; TAG="${3:-1}"
export HARBOR_TELEMETRY=off
bash "$HERE/fixture/setup.sh" "$STATE"
docker build -q -t netlog-pilot:dev -f "$HERE/netlog/Dockerfile" "$HERE"
python3 "$HERE/make_variants.py" "$WORK" "$STATE/ca/ca.crt"
cd "$WORK"
for cond in public nonet llm llmreg; do
  overlay=netlog-controlled.yaml; [ "$cond" = public ] && overlay=netlog-public.yaml
  date +%s.%N > "$WORK/start-$cond-$TAG"
  harbor run -p "tasks/netprobe-$cond" -a oracle \
    --extra-docker-compose "$HERE/overlay/$overlay" \
    -o jobs --job-name "$cond-$TAG" > "run-$cond-$TAG.log" 2>&1 || true
  echo "$cond-$TAG done" >> runs.status
done
cp "$STATE/fakenet.access.jsonl" "$WORK/fakenet.access-$TAG.jsonl"
