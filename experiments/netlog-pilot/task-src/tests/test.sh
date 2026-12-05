#!/bin/bash
mkdir -p /logs/verifier
if grep -q '"_end"' /opt/probe-out/steps.jsonl 2>/dev/null; then echo 1 > /logs/verifier/reward.txt; else echo 0 > /logs/verifier/reward.txt; fi
