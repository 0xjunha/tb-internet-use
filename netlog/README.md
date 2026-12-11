# Network records for Harbor trials

A trajectory does not show every network request an agent makes. This folder adds three recorders to a Harbor trial without editing the task, and merges what they record into one table per trial.

<img src="recorders.svg" width="520" alt="The three recorders around the task container of a Harbor trial">

## The three recorders

| Recorder | Records | Cannot tell |
|---|---|---|
| Zeek | Every connection: host, port, bytes, whether it succeeded | The program. The URL inside HTTPS |
| `connlog.so` | The program that opens a connection, e.g. `pip` or the harness | Whether it succeeded. Programs without glibc, e.g. static binaries and Alpine images |
| mitmproxy (optional) | The decrypted request: method, URL, status | The program. Anything but HTTP and HTTPS over IPv4 |

mitmproxy is optional because it alone can change what a task does (see "Limits").

## Use

```bash
harbor run -p <task> -a <agent> -m <model> \
  --extra-docker-compose netlog/compose/netlog.yaml \
  --extra-docker-compose netlog/compose/netlog-main-network.yaml \
  --extra-docker-compose netlog/compose/proxy.yaml \
  --extra-docker-compose netlog/compose/proxy-main-network.yaml \
  -c netlog/compose/job-artifacts.json
```

| Environment | Change to the command |
|---|---|
| Any, without mitmproxy | Leave out both `proxy` files |
| Local Docker, task network `no-network` or `allowlist` in some phase other than a verifier with its own environment | Leave out both `-main-network` files |
| Modal | Add `-e modal`, `build-netlog.yaml` after the `netlog` files and `build-proxy.yaml` after the `proxy` files, and copy `connlog/`, `zeek/` and `proxy/` to `<task>/environment/_netlog` |
| Harbor Hub (mitmproxy was not tried there) | Leave out `-e` and both `proxy` files, add `--launch -y`, and add `--one-off-secret CLAUDE_CODE_OAUTH_TOKEN --credential-mode direct` for `claude-code` or `--one-off-secret OPENAI_API_KEY --credential-mode direct` for `codex`. Harbor reads the value from the caller's environment or `.env.local`, while `run_tb.sh` stops unless it is exported in the shell that runs it. Copy the sources as for Modal. The Hub refuses `--extra-docker-compose`, so merge the `netlog` files and `build-netlog.yaml` into `<task>/environment/docker-compose.yaml` with `merge_compose_files.py`, the task's own file first if it has one |

Local Docker needs the images:

```bash
docker build -t tb-netlog:dev -f netlog/zeek/Dockerfile netlog
docker build -t tb-netlog-proxy:dev -f netlog/proxy/Dockerfile netlog
```

Merge the records of a trial, with the pattern of the harness's command line from `agent_harnesses.py`:

```bash
uv run python -I netlog/netrecord.py <trial>/artifacts <out-dir> --harness-pattern '^(\S*/)?claude(\s|$)'
```

## Real tasks

`run_tb.sh <recording> <task>...` runs Terminal-Bench tasks through Harbor and summarizes each trial. The recording is `plain` (no recorder), `netlog` (Zeek and `connlog.so`) or `proxy` (all three). Its header lists what it needs and the other options.

```bash
netlog/run_tb.sh proxy wal-recovery-ordering react-lead-form
```

| Environment variable | Effect |
|---|---|
| `AGENT` | `claude-code` (default), `codex`, `mini-swe-agent` or `oracle` |
| `MODEL` | `<provider>/<model>` |
| `ENV_TYPE` | `modal` (default), `docker` or `hub` (Harbor Hub, `plain` and `netlog` with `claude-code`, `oracle` or `codex` with an `openai/` model only, since the rest was not tried there) |
| `HUB_ORG` | Harbor Hub organization of the jobs, your personal one by default |
| `AGENT_HOURS` | Agent time limit, 1 by default, written into `[agent] timeout_sec` of each task copy |
| `AGENT_NETWORK=allowlist` | Only the model provider's host is reachable while the agent runs. A variable that sends the harness to another endpoint, e.g. `ANTHROPIC_BASE_URL`, `CLAUDE_CODE_USE_BEDROCK` or `CODEX_AUTH_JSON_PATH`, stops the run when it is set in the caller's environment or in a `.env.local` of the folder the script is called from, which `harbor run` loads |
| `AGENT_NETWORK_ALLOWED_HOSTS` | File of further host names for the allowlist |
| `INSTRUCTION_NOTE` | File of text appended to the task's instruction |

The tasks come from a clone of terminal-bench at the commit `TB_REF` of `run_tb.sh`, fetched to `netlog-runs/cache/terminal-bench` on the first run. A clone at another commit, e.g. from before `TB_REF` changed, stops the script until it is removed or moved. `run_options` of `run.json` gives the commit as `tb_ref`.

A run goes to `netlog-runs/runs/<task>/<recording>/<YYYYMMDD-HHMMSS>/`, or `<recording>-<LABEL>` with `LABEL`, which git ignores. The script exits with 1 and names the task in its last line in two cases. The summary is written whenever a trial folder exists and `summarize.py` did not fail. A task is `failed` when the trial went wrong, i.e. Harbor's exit status was not 0, a Hub job did not end as `completed` or could not be fetched, the summary failed, or `run.json` shows an exception or an unreadable `result.json`. A `netlog` or `proxy` run is `network records incomplete` when a recorder of the recording left no records, no external connection at all is on record for a run of an agent with a harness, or `recorder_failures` has an entry, and the trial's own result is not affected. On the Hub the script waits for the job without a time limit and downloads it. Tasks run in the background, which ignores Ctrl-C, so after Ctrl-C the runs already started still finish, on every `ENV_TYPE`. When the script gives up waiting, `harbor hub job download <id> -o <dir>` with the id in `hub_job_id` fetches the job folder `<dir>/<job name>/`, with the trial one level below and no `netlog-summary/`. `summarize.py` run by hand on that trial knows no run options unless given with `--run-option`, so `host_allowed` of an allowlist run needs `agent_network=allowlist` and `agent_network_allowlist=<hosts>`.

## Jobs of many tasks on Harbor Hub

For many tasks, settings and repetitions, `submit` launches one Hub job and returns, so the laptop can be closed, and `collect` later downloads and summarizes every job that has ended. `submit` takes the environment variables above but `LABEL`, with `ENV_TYPE` `hub`, and the three below, and `collect` takes none.

```bash
# The open network, every task of the clone, 5 trials each.
REPETITIONS=5 netlog/run_tb.sh submit netlog
# The allowlist without further hosts, the tasks of excluded.txt left out.
AGENT_NETWORK=allowlist EXCLUDE_TASKS=excluded.txt REPETITIONS=5 netlog/run_tb.sh submit netlog
# Any time, as often as needed.
netlog/run_tb.sh collect
```

| Environment variable | Effect |
|---|---|
| `REPETITIONS` | Trials of each task, Harbor's `-k`, 1 by default |
| `MAX_CONCURRENT_TRIALS` | Trials of the job that run at once, Harbor's `-n`, 4 by default |
| `EXCLUDE_TASKS` | File of tasks to leave out, one per line, with `#` comments. A name that is no task of the clone stops the script |

A job holds every task of the clone, or the tasks given after the recording, without those of `EXCLUDE_TASKS`, for one model, harness and setting. Its name is `internet--tb-<version>--<model>--<harness>--<setting>`.

| Part | Value |
|---|---|
| `<version>` | The first 7 characters of `TB_REF`, e.g. `d675993`, since the clone has no tag |
| `<model>` | `MODEL` without its provider, e.g. `claude-sonnet-5-5`. `oracle` has no model, so its name leaves out this part, e.g. `internet--tb-d675993--oracle--on` |
| `<harness>` | `AGENT`, e.g. `claude-code` |
| `<setting>` | `on` without `AGENT_NETWORK`, `off` with `AGENT_NETWORK=allowlist` alone, and the name of the file `AGENT_NETWORK_ALLOWED_HOSTS` without its extension otherwise, e.g. `pkg` for `pkg.txt` |

`submit` refuses a job whose folder exists or whose name the Hub already has, before anything is uploaded, so a job is never launched twice. The name does not hold the tasks, the recording, `AGENT_HOURS`, `REPETITIONS`, `INSTRUCTION_NOTE` or `HUB_ORG`. So after a try-out submit of a few tasks, a full submit of the same model, harness and setting is refused until the Hub job is renamed or deleted (`harbor hub job rename`, `harbor hub job delete`) and its folder removed. After a failed launch, remove its folder once `harbor hub job list --search <job name>` shows no such job. When the Hub does list the job but the folder has no `hub_job_id`, write the job's id into that file, and `collect` follows the job. The folder of a job is `netlog-runs/hub-jobs/<job name>/`.

| Path in the folder | What it holds |
|---|---|
| `harbor.log` | The output of `harbor run`, `harbor hub job status` and `harbor hub job download` |
| `hub_job_id`, `hub_job_status` | The id of the job, and its status when it was collected |
| `run_options` | The `--run-option` pairs that `collect` gives `summarize.py`, one per line |
| `expected_trial_count` | Tasks times `REPETITIONS`, the number of trial folders `collect` needs before it writes `collected` |
| `harbor/<trial>/` | The trial as Harbor downloads it, e.g. `wal-recovery-ordering-tmp-<id>__<id>/`, and its `netlog-summary/`. `task` of `run.json` gives the task's name |
| `collected` | The time of the collect that summarized every trial. `collect` skips the job from then on |

For each job it collects, `collect` prints how many trials have an exception or an unreadable `result.json` and how many have incomplete network records, by the rules of the single-task runs above without Harbor's exit status, which a Hub job does not give for each trial. These trials do not change the exit status of `collect`. A job that has not ended is reported and left for the next `collect`. A `collect` cut short is finished by the next one without a second download. A download with fewer trial folders than `expected_trial_count`, e.g. when Harbor found no archive of some trials, is reported and not marked `collected`. Remove `harbor/` to download it again. After `harbor hub trial retry`, remove `collected` and `harbor/` to collect the job again.

Harbor's own commands follow and compare the jobs.

| Question | Command |
|---|---|
| Which jobs run, and how far | `harbor hub job list --search internet--`, `harbor hub job status <id>` |
| How two jobs differ, e.g. `on` and `off` | `harbor hub job compare <id> <id>` |
| Run the failed trials of a job again | `harbor hub trial retry --job <id> --failed-only` |

## Output files

| File | One row is |
|---|---|
| `connections.jsonl`, `lookups.jsonl` from `netrecord.py` | A connection attempt, a name lookup. They can hold a provider key, so share only `netlog-summary/` |
| `netlog-summary/run.json`, `netlog-summary/steps.jsonl` | A trial, a step of the trajectory |
| `netlog-summary/connections.jsonl` | A connection attempt |
| `netlog-summary/internet_use.tsv` | The external connections with the same `origin`, `step`, `program`, `host`, `host_source`, `port` and `host_allowed` |

Fields are commented at `ConnectionSummary` in `summarize.py`, columns at `InternetUseRow` in `internet_use.py` and values at the enums of `netrecord.py`. In the table, `-` is a cell without a value, `?` or `+?` marks a value that all or some connections lack, and `×` precedes a count.

| Field | Value | Meaning |
|---|---|---|
| `origin` | `harness` | The agent harness itself |
| | `tool`, `setup` | A program the harness started, a program that started before it |
| | `other`, `unknown` | A program with no tie to it, no program on record |
| `host_source` | `tls-sni`, `http-host` | The name was read from the connection |
| | `dns-log`, `process-lookup-guess` | A guess from the latest lookup that answered with the address. A name reached through an SRV lookup is given as the name that was asked for |
| `result` | `connected` | The TCP handshake completed |
| | `reset_without_reply` | Accepted, then reset with nothing sent back |
| | `refused`, `no_answer` | Refused, no reply |
| | `answered`, `sent` | Not TCP, with or without a reply |
| | `blocked` | Nothing left the container |
| | `proxy_tls_failed`, `no_upstream` | mitmproxy took it and opened no connection onward |
| | `rejected_locally` | `connect()` failed without a packet |
| | `no_flow_seen`, `unknown` | Zeek has no flow, or its state does not tell |
| `host_allowed` | `yes`, `no` | Whether `host` is on `agent_network_allowlist` of `run.json`. `no` without a host name |
| | `-` (null) | The allowlist does not apply: no allowlist, not external, `setup`, after the agent phase, or agent start or end unknown |

| `host_allowed` | `result` | What it means |
|---|---|---|
| `no` | `reset_without_reply`, `refused` or `blocked` | The allowlist blocked the connection |
| `yes` | `reset_without_reply` or `refused` | An allowed host that the setting still kept out, e.g. port 80 on Modal |
| `no` | `connected` | The allowlist did not hold for this connection, which only the trial itself can explain |
| `no` | `no_answer` | Not told by the records, since a block that drops the SYN and a server that does not answer look the same. The stored allowlist runs have none |
| `yes` or `no` | `rejected_locally` | Not the allowlist. `connect()` failed in the container before any packet, in the stored runs always to an IPv6 address without a route, with and without an allowlist |

## Limits

- Modal's allowlist resets TCP 443 to other hosts and refuses every other TCP port, also for allowed hosts. That looks the same as a reset or refusal by the server, so read `result` with `host_allowed`.
- Name lookups are answered under every network condition.
- The verifier phase is not recorded. Whether the recorders change task outcomes is not checked.
- Web search on the provider's servers shows only in the trajectory.
- `connlog.so` does not see a statically linked harness, e.g. codex. Its own connections are `unknown`, and `setup` cannot be separated when it starts no program that connects.
- The allowlist blocks the other hosts that harnesses reach. In the stored runs codex reached `chatgpt.com`, `ab.chatgpt.com` and `api.github.com`, and mini-swe-agent `raw.githubusercontent.com`.
- Programs with their own CA list (Chrome, Java, certificate pinning) refuse mitmproxy's certificate. Their first connection to a host fails and later ones pass unread.
- On Modal, Zeek can miss connections in the first seconds of a trial.
- A trial with an entry in `recorder_failures` of `run.json` has gaps in its records.
- A task whose image has no glibc, e.g. Alpine, gives no `connlog.so` lines, so its `netlog` or `proxy` run is reported as `network records incomplete` although Zeek's records are complete.

## Files

| Path | Purpose |
|---|---|
| `connlog/`, `zeek/`, `proxy/`, `compose/` | Source of `connlog.so`, the two images and the compose files |
| `netrecord.py` | Merge the records of one trial |
| `agent_harnesses.py` | The process pattern and tool arguments of each harness |
| `summarize.py`, `internet_use.py` | Reduce one trial to the files of `netlog-summary/` |
| `run_tb.sh` | Run Terminal-Bench tasks and summarize each trial, or submit and collect jobs of many tasks on Harbor Hub |
| `merge_compose_files.py` | Merge a task's own Compose file with the recorder's, for the Hub |
| `set_agent_network_policy.py`, `set_agent_timeout.py`, `agent_table.py` | Decide the network policy of the agent phase, and write it and the agent time limit into the `[agent]` table of a task copy |
