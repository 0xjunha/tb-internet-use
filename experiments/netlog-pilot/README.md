# Network-logging pilot

Can a Harbor run record what each trial did on the network exactly, so that
internet use is measured instead of inferred from the trajectory?

This pilot attaches two recorders to a Harbor task and checks them against a
task whose network behaviour is known. Everything runs on local Docker with
Harbor's `oracle` agent: no LLM call, no Harbor Hub, no real internet.

## The two records

| Record | What it is | What it knows |
|---|---|---|
| Flow record | [Zeek](https://zeek.org) in a sidecar container that shares the task's network | Every connection: destination, host name (TLS SNI, HTTP Host, DNS), connected or blocked, bytes each way. For plain HTTP also URL and status |
| Process record | `connlog.so`, a small library loaded into every program through `/etc/ld.so.preload` | Which program opened the connection: executable, arguments, parent chain, start time, source port |

`netrecord.py` joins them on source port and destination into one row per
connection attempt.

Both are added with a job-level Compose overlay, so the task itself is not
edited:

```bash
harbor run -p <task> -a <agent> \
  --extra-docker-compose overlay/netlog-public.yaml \
  -c overlay/job-netlog-public.json
```

Use `overlay/netlog-controlled.yaml` when any phase of the task restricts the
network (`no-network` or `allowlist`).

## The test

`task-src/` is a probe task with 53 scenarios (`environment/probe/scenarios.py`).
Each one reproduces a reason the trajectory-only pipeline could not decide what
happened: output discarded, address built in code or read from a file,
redirects, downloads hidden inside a library or build tool, background jobs,
the harness's own traffic, static binaries, non-HTTP protocols, failed
attempts, task-internal traffic, and attempts to remove the recorder.

`fixture/` is a fake internet on the Docker host: one process answers DNS,
HTTP and HTTPS for names such as `pypi.org` and `files.rcsb.org` on TEST-NET
addresses, and keeps its own access log as ground truth.

The probe ran under four agent-phase network conditions: `public`,
`no-network`, allowlist with the LLM host only, and allowlist with the LLM
host plus package registries.

## Result

`results/scores.md` has every check. Totals (record correct / applicable checks):

| Condition | Flow: attempt seen | Flow: host named | Flow: connected or blocked | Process: attempt seen | Process: tied to the right step | Agrees with the fake internet's log |
|---|---|---|---|---|---|---|
| public | 62/62 | 45/45 | 53/53 | 58/62 | 52/55 | 47/47 |
| no-network | 53/53 | 39/39 | 47/47 | 51/55 | 45/48 | 41/41 |
| LLM host only | 53/53 | 39/39 | 47/47 | 51/55 | 45/48 | 41/41 |
| LLM host + registries | 54/54 | 40/40 | 48/48 | 52/56 | 46/49 | 42/42 |

- The flow record had no miss. Every connection the fake internet accepted is
  in it, and every blocked attempt is in it with its intended destination.
- The process record missed the same four scenarios in each condition:
  a static Go binary, a static C binary, a direct `connect` system call, and
  the name inside a hand-built DNS query. The flow record has all four; their
  rows carry `origin: unknown`.
- The harness's own traffic (LLM API, telemetry, a harness-native fetch) was
  separated from tool-call traffic in every case.

Cost: about 0.2 ms per process start (`bench_overhead.sh`), about 1 s of
environment start-up, about 0.3 to 0.4 MB of logs for this trial.

Three legacy Terminal-Bench tasks with prebuilt images (`regex-log`,
`cancel-async-tasks`, `fix-ocaml-gc`) also ran with the overlay and no trial
error. Their verifiers need the real internet, which this sandbox lacks, so
reward was 0 with and without the overlay.

## What this does not show

- **Modal / Harbor Hub.** Whether the sidecar may capture packets there, and
  how a blocked attempt looks, is untested. "Blocked" is detected here from the
  way Harbor's local-Docker egress sidecar redirects traffic.
- **Real harnesses.** The harness is simulated. Whether Claude Code or Codex
  binaries go through libc `connect` is untested.
- **HTTPS content.** The path and status of an HTTPS request are not visible.
  A 404 and a download differ only in byte count.
- **Whether the agent used what it fetched.** Still a reading task.
- **Provider-side web search.** It never touches the container's network.
- **The verifier phase.** Harbor collects artifacts before the verifier runs.

Other things found on the way:

- With `no-network` or `allowlist`, another container of the same task could
  not be reached by name (Harbor issue 3992).
- Name lookups still leave the container under `no-network`.
- `pip install` of an already installed package still contacted `pypi.org`.
- Under Harbor's egress sidecar, container DNS broke when the Docker host's
  resolver was a non-loopback address. The fixture uses a loopback resolver.

## Run it

Needs Docker, Harbor (`uv tool install harbor`), Python 3, `openssl`, `git`.
`fixture/setup.sh` restarts the Docker daemon and adds addresses to the host
loopback, so use a disposable machine.

```bash
./run_pilot.sh /tmp/netlog-work /tmp/netlog-state 1
```

```bash
python3 score.py /tmp/netlog-work 1 results
```

## Files

| Path | Purpose |
|---|---|
| `connlog/connlog.c` | Process record library |
| `netlog/` | Sidecar image: Zeek, Zeek script, entrypoint |
| `overlay/` | Compose overlays and job config that attach both records |
| `netrecord.py` | Merge both records into one table per trial |
| `task-src/` | Probe task and scenarios |
| `fixture/` | Fake internet |
| `make_variants.py`, `run_pilot.sh` | One task copy per condition, run all |
| `score.py` | Compare the merged record with ground truth |
| `bench_overhead.sh` | Process-start overhead of the library |
| `results/` | Scores and merged records of the last run |
