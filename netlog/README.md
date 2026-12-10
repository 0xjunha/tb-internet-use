# Network records for Harbor trials

A trajectory does not show every network request an agent makes. This folder adds three recorders to a Harbor trial without editing the task, and merges what they record into one table per trial.

<img src="recorders.svg" width="520" alt="The three recorders around the task container of a Harbor trial">

Thick arrows are network traffic and thin arrows are record files. Green boxes are sidecar containers. The orange band is a library loaded into every program of the task container. Without mitmproxy, ports 80 and 443 take the direct path.

## The three recorders

| Recorder | What it does | The question it answers | What it cannot tell |
|---|---|---|---|
| Zeek (sidecar) | Reads every packet on the task container's network | Was there a connection? To which host and port, how many bytes, did it succeed? | Which program sent it. The URL inside HTTPS |
| `connlog.so` (preloaded library) | Rides inside each program and notes the program when it opens a connection | Who sent it? e.g. `pip`, the agent harness itself, or its installer | Whether the connection succeeded and what was exchanged. Programs that do not use glibc, e.g. static binaries and programs in musl images such as Alpine, which do not read `/etc/ld.so.preload` |
| mitmproxy (optional sidecar) | Decrypts HTTPS on the way out and reads it | What was requested? e.g. `GET https://pypi.org/simple/pandas/`, status 200 | Anything that is not HTTP or HTTPS, including HTTP/3. Which program sent it |

All three are needed because each one answers a question the other two cannot.

- Zeek is the base. It misses no connection, so what the other two miss is still on record as a connection.
- Without `connlog.so`, the harness's own calls to the model API cannot be told from a `curl` the agent ran, and a connection cannot be tied to a step of the agent.
- Without mitmproxy, the record says `github.com` but not which repository or file. It is optional because it is the only recorder that can change what a task does (see "Limits").

## Use

The recorders are attached with `--extra-docker-compose`, so the task's own files stay as they are.

```bash
harbor run -p <task> -a <agent> -m <model> \
  --extra-docker-compose netlog/compose/netlog.yaml \
  --extra-docker-compose netlog/compose/netlog-main-network.yaml \
  --extra-docker-compose netlog/compose/proxy.yaml \
  --extra-docker-compose netlog/compose/proxy-main-network.yaml \
  -c netlog/compose/job-artifacts.json
```

Pass the files in the order of the table. Leave out the `proxy` files to record without mitmproxy.

| Environment | Task network | `netlog` arm | `proxy` arm adds | Also needed |
|---|---|---|---|---|
| Local Docker | `public` in every phase | `netlog.yaml`, `netlog-main-network.yaml` | `proxy.yaml`, `proxy-main-network.yaml` | The images (below) |
| Local Docker | `no-network` or `allowlist` in some phase | `netlog.yaml` | `proxy.yaml` | The images (below) |
| Modal | any | `netlog.yaml`, `netlog-main-network.yaml`, `build-netlog.yaml` | `proxy.yaml`, `proxy-main-network.yaml`, `build-proxy.yaml` | `-e modal`, and a copy of `connlog/`, `zeek/` and `proxy/` at `<task>/environment/_netlog` |

On local Docker a restricted network puts the recorders into the network namespace of Harbor's egress sidecar, so the `-main-network` files are left out. Modal enforces the network policy outside the sandbox, so the `-main-network` files fit every policy there. Modal cannot see local images, so the `build-` files build them inside the sandbox.

```bash
docker build -t tb-netlog:dev -f netlog/zeek/Dockerfile netlog
```

```bash
docker build -t tb-netlog-proxy:dev -f netlog/proxy/Dockerfile netlog
```

The records arrive as trial artifacts under `artifacts/netlog/`. Merge them:

```bash
uv run python -I netlog/netrecord.py <trial>/artifacts <out-dir> --harness-pattern '^(\S*/)?claude(\s|$)'
```

The harness pattern is a regular expression that the command line of the harness process matches, here Claude Code's `claude`. `agent_harnesses.py` holds the pattern of each harness that `summarize.py` knows.

## Real tasks

`run_tb.sh` runs Terminal-Bench tasks with an agent harness on Modal or local Docker, and summarizes each trial. Claude Code runs under a Claude subscription (`claude setup-token`). The other agents need the API key of the model's provider, e.g. `OPENAI_API_KEY` for codex, which Harbor checks. It needs bash 4.4+, `uv` and `harbor` 0.28.0. It exits with 1 when any task failed, i.e. Harbor or `summarize.py` failed, or `run.json` has an `exception_type`, `result_readable` false or a `recorder_failures` entry.

```bash
netlog/run_tb.sh proxy wal-recovery-ordering react-lead-form
```

| Arm | Recorders |
|---|---|
| `plain` | none |
| `netlog` | Zeek, `connlog.so` |
| `proxy` | Zeek, `connlog.so`, mitmproxy |

| Option | Effect |
|---|---|
| `AGENT=<name>` | `claude-code` by default, or `codex`, `mini-swe-agent`, the harnesses of `agent_harnesses.py`. `oracle` runs the task's reference solution without a model |
| `MODEL=<provider/model>` | Model, `anthropic/claude-sonnet-5-5` by default for `claude-code` and required for `codex` and `mini-swe-agent` |
| `ENV_TYPE=<modal or docker>` | `modal` by default. `docker` first builds the two images from this folder |
| `AGENT_HOURS=<n>` | Agent time limit in hours, 1 by default, set by scaling the `timeout_sec` of the task's `[agent]` |
| `LABEL=<word>` | Appended to the arm in the run folder, e.g. `proxy-note` |
| `AGENT_NETWORK=allowlist` | While the agent runs, only the model provider's host is reachable: `api.anthropic.com` for an `anthropic/` model, `api.openai.com` for `openai/` and `openrouter.ai` for `openrouter/`, and none for `oracle`. Setup and the verifier keep the task's own network. Harbor then also turns off the harness's web search and page fetch tools. The hosts go to Harbor with `--allow-agent-host` and into `run_options` as `agent_network_allowlist`, since Harbor otherwise adds a guess of the provider's host and records the list it applied nowhere, e.g. none for Claude Code with a subscription token. Hosts given this way replace that guess. Only the provider's host is opened, and Claude Code needs an `anthropic/` model, since it runs with a subscription token. Harnesses also reach other hosts, which are then blocked. In the stored runs codex reached `chatgpt.com`, `ab.chatgpt.com` and `api.github.com` (connections without a program in codex runs, since `connlog.so` cannot ride in its native binary), and mini-swe-agent, through litellm, `raw.githubusercontent.com`, while Claude Code reached only `api.anthropic.com`. Whether to open those hosts is undecided |
| `AGENT_NETWORK_ALLOWED_HOSTS=<file>` | Hosts also reachable while the agent runs, with `AGENT_NETWORK=allowlist` only, e.g. package indexes. One host name per line, e.g. `files.pythonhosted.org`, with `#` comments. No wildcards, ports or URLs. They are passed with the provider's host, and Modal allows them by the name in the TLS handshake, so only port 443 (see "Limits") |
| `INSTRUCTION_NOTE=<file>` | Text added to the end of the task's instruction, e.g. a request to use the internet |
| `MAX_CONCURRENT_TASKS=<n>` | Tasks that run at once, 4 by default |
| `WORK=<folder>` | Where the folders below go, `netlog-runs/` at the top of the repository by default |

`AGENT=oracle ENV_TYPE=docker` is a free check of the script, without a model or Modal. Every option is checked before anything is created, and each run writes its options into `run.json` under `run_options`.

```
netlog-runs/
  cache/terminal-bench/                          clone of the task repository at a fixed commit
  notes/                                         a place for INSTRUCTION_NOTE files
  runs/<task>/<arm[-label]>/<YYYYMMDD-HHMMSS>/   one run, deleted with one rm -r
    task/                                        the task as it ran, with the note and network policy applied
    harbor/                                      Harbor's job folder, holding one trial folder task__<id>/
    harbor.log                                   Harbor's output
    summary/                                     run.json, steps.jsonl, connections.jsonl, internet_use.tsv
```

Runs moved from the earlier layout have no `task/` folder, and their `run_options` hold only `run_id`, `arm`, `label` and `migrated`.

Git ignores `netlog-runs/`, since task files and trajectories must not be published.

## Output files

| File | Written by | One row is | Fields |
|---|---|---|---|
| `connections.jsonl` | `netrecord.py` | A connection attempt | `ts`, `proto`, `dst_ip`, `dst_port`, `scope`, `result`, `records`, `origin`, `host`, `host_source`, `dns_name_ambiguous`, `zeek_conn_state`, `zeek_progress_state`, `bytes_out`, `bytes_in`, `requests` (mitmproxy's lines: `ts`, `kind`, `client_port`, `server_ip`, `server_port`, `proxy_src_port`, `method`, `url`, `status`, `resp_bytes`), `proxy_error_kinds`, `proxy_passthrough`, `exe`, `argv`, `proc_start`, `ancestor_argvs`, `harness_proc_start` (the earliest start of a harness process among the program and its ancestors) |
| `lookups.jsonl` | `netrecord.py` | A name lookup | `recorded_by`, `ts`, `name`, `answers`, and `qtype`, `rcode` from Zeek or `api`, `return_code`, `exe`, `pid` from `connlog.so` |
| `summary/run.json` | `summarize.py` | A trial | `task`, `trial`, `run_options`, `reward`, `exception_type`, `started_at`, `finished_at`, `result_readable`, `trajectory_readable`, `has_records`, `recorder_failures`, `unjoined_proxy_lines`, `unclaimed_proxy_flows`, `missing_files`, `unreadable_lines`, `external_connections_by_origin`, `external_hosts_by_origin` |
| `summary/steps.jsonl` | `summarize.py` | A step of the trajectory | `step_id`, `ts`, `tools` |
| `summary/connections.jsonl` | `summarize.py` | A connection attempt | `ts`, `proto`, `host`, `host_source`, `dns_name_ambiguous`, `dst_ip`, `dst_port`, `scope`, `result`, `host_allowed`, `bytes_out`, `bytes_in`, `records`, `origin`, `program` (base name of `exe`), `candidate_step_id`, `step_command_match`, `requests` (`method`, `host`, the first 80 characters of the path, `status`, `resp_bytes`), `proxy_error_kinds`, `proxy_passthrough` |
| `summary/internet_use.tsv` | `summarize.py` with `internet_use.py` | A group of external connections | See the table below |

`bytes_out` and `bytes_in` are null where Zeek gave no count or saw no flow. `host_source` is `tls-sni`, `http-host`, `dns-log` or `process-lookup-guess`, tried in that order. The last two are guesses, since several names can share an address. `result` is one of `connected`, `reset_without_reply`, `refused`, `no_answer`, `answered`, `sent`, `blocked`, `proxy_tls_failed`, `no_upstream`, `rejected_locally`, `no_flow_seen` and `unknown`, where Zeek's state does not tell (see `ConnectionResult` in `netrecord.py`). `origin`, the sender, is `harness` for the agent harness itself, `tool` for a program it started, `other` for a program with no tie to it and `unknown` for a connection without a program on record. The summary adds `setup` for a program that started before the harness, e.g. the installer of Claude Code. The harness's start is the earliest start that `connlog.so` wrote for a harness process, either the `proc_start` of the harness's own line or the `proc_start` that each `anc` entry of a line gives for a parent, e.g. `codex` above the `node` of an `npm` it ran. The two differ a little. A program's own `proc_start` is when `connlog.so` loaded in it, while a parent's is when the kernel created that pid, cut to a clock tick (10 ms by default), so a harness found as a parent can start slightly earlier. When the shell that launches the harness runs it with `exec` instead of forking, the parent's start is the start of that shell. Lines of older `connlog.so` give no start in `anc`. `candidate_step_id` is a guess. For a tool it is the last step with a tool call before the program started, and `step_command_match` says whether the program or an ancestor ran with arguments that are all words of that step's command. For the harness it is the last step with a tool call on a URL of the host, e.g. `WebFetch`. Which tool arguments hold a command or a URL depends on the harness and is set in `agent_harnesses.py`, e.g. `Bash.command` of Claude Code and `exec_command.cmd` of codex. The harness comes from the agent name in the trial's `result.json`, or in its `config.json` when `result.json` cannot be read. `oracle` and `nop` start no harness, so their connections are `other` or `unknown`, never `harness`, `tool` or `setup`, and an agent missing from `agent_harnesses.py` stops `summarize.py` with an error.

`internet_use.tsv` is `connections.jsonl` grouped for a person to read. One trial had 1,240 lines in `connections.jsonl`, most of them repeats of one program reaching one host. A row stands for every external connection with the same `origin`, `step`, `program`, `host`, `host_source`, `port` and `host_allowed`, so the sum of `connections` over the rows equals the external lines of `connections.jsonl`, and per origin it equals `external_connections_by_origin` of `run.json`. Loopback and task-internal connections are left out, since they never reach the internet. The key holds only columns that the table shows, so a row can mix protocols, e.g. TCP and UDP to port 443. Credentials are replaced after grouping, so two rows can look the same when their hosts differ only inside a credential. Rows follow the time of their first connection.

| Column | What it holds |
|---|---|
| `origin` | `origin` of the connections |
| `step` | `candidate_step_id` of the connections, a guess |
| `tool` | The tool names of the step's calls in their order, e.g. `Bash,Bash`, which shows when several calls could have made the connections |
| `program` | `program` of the connections |
| `host` | `host` of the connections, or `dst_ip` when no name is on record |
| `host_source` | `host_source` of the connections, `-` when no name is on record. `tls-sni` is the server name of the TLS handshake in `ssl.log`, and `http-host` the `Host` header of a request in `http.log`. `dns-log` is the latest lookup in `dns.log` that answered with the address before the connection began, a guess since several names can share an address. `process-lookup-guess` is the latest libc lookup of the same program in `connlog.jsonl` that answered with the address before the call, a guess since the program may have looked up several names with that address. Connections to one host whose names come from different sources are separate rows |
| `port` | `dst_port` of the connections |
| `connections` | The number of connections |
| `result` | Each `result` with its count, e.g. `connected×3 refused×1` |
| `host_allowed` | `yes` when the host is on the agent allowlist, `no` when it is not, `-` where the question does not apply (see below) |
| `requests` | The number of requests that mitmproxy read on the connections. `-` in a trial without mitmproxy records, since `0` would claim that a proxy saw none |
| `status` | Each response status with its count, e.g. `200×4 404×1` |
| `sent`, `received` | The sum of `bytes_out` or `bytes_in`, in B, K, M or G, where K is 1,024 bytes. `+?` follows the sum when Zeek gave no count for some connections, and `?` stands alone when it gave none |
| `step_matches_command` | `yes` or `no` when every `step_command_match` on record agrees, `mixed` when they differ. `+?` follows when some connections have no match on record, and `-` stands alone when none has one |
| `example_paths` | The first three distinct request paths as `connections.jsonl` gives them, then `(+N more)` for the rest and `(passthrough)` when mitmproxy passed a connection through unread |

A count lists the most frequent value first, and values of the same count in the order first seen. `-` marks a cell without a value, also an empty one, and `?` a value that the records lack inside a cell. A backslash, tab, line feed or carriage return in a value is written as `\\`, `\t`, `\n` or `\r`, any other control character as `\x` with two hex digits, and the line separators U+2028 and U+2029 as ` ` and ` `, so a value cannot break a line. Read the file as UTF-8 with a plain split at tabs, or with `csv` and `QUOTE_NONE`, since no cell is quoted. A cell that starts with `=`, `+`, `@` or `-`, other than the lone `-`, gets a `'` in front, since a tool name, program or path is text from the trial that a spreadsheet would otherwise run as a formula. `example_paths` keeps three paths because it gives examples for a person, while `connections.jsonl` holds every path.

`host_allowed` tells whether a connection's host is on `agent_network_allowlist` of `run_options`, the list `run_tb.sh` passed to Harbor with `--allow-agent-host`, compared without case. It is null in a run without `AGENT_NETWORK=allowlist`, in a run made before that list was recorded, for a loopback or task-internal connection, which the allowlist does not cover, and for a `setup` connection or one that began after the agent phase, since Harbor sets the task's own policy back when the agent returns. The end of the agent phase is `agent_execution.finished_at` of `result.json`, moved earlier but never later by the difference between Harbor's clock and the sandbox's, see `agent_end_of`. It is null for every connection when the harness's start or that end is not on record, e.g. for `oracle`. A connection without a host name is not on a list of names, so it is false. When `host_source` is `dns-log` or `process-lookup-guess`, the host name and so `host_allowed` rest on a guess. Runs made before the list was recorded have `agent_network_allowed_hosts`, the hosts of the hosts file only, while Harbor added a guess of the provider's host that it did not record, so that key is not read. Read it together with `result`:

| `host_allowed` | `result` | What it means |
|---|---|---|
| `no` | `reset_without_reply`, `refused`, `blocked` or `rejected_locally` | The allowlist blocked the connection |
| `yes` | Failed, e.g. `refused` | An allowed host that the setting still kept out, e.g. port 80 on Modal, which allows hosts by the name in the TLS handshake |
| `no` | `connected` | The allowlist did not hold for this connection, which only the trial itself can explain |

The summary leaves out the task's instruction, command lines, model output, exception messages, the harness's error text, query strings, bodies and mitmproxy's error text. A URL path can still hold words of a task, e.g. the name of a package the task asked for. The value of every environment variable with `API_KEY`, `TOKEN` or `SECRET` as a part of its name between underscores, e.g. `OPENAI_API_KEY` and `AWS_SECRET_ACCESS_KEY`, and every key with the prefix of Anthropic, OpenAI or OpenRouter, e.g. `sk-ant-`, is replaced in every file, in a request path before it is cut. Raw records are never shared, since `connlog.jsonl` can hold a provider key. Harbor passes the key to mini-swe-agent on its command line as `-c model.model_kwargs.api_key=...` (`harbor/agents/installed/mini_swe_agent.py`), and `connlog.so` writes the command line of every program that connects and of its parents.

## Limits

| Where a connection is blocked | What the program sees | Result in `connections.jsonl` |
|---|---|---|
| Local Docker, Harbor's egress sidecar | The connection never leaves | `blocked` |
| Modal, TCP 443 to a host off the allowlist | Accepted, then reset | `reset_without_reply` |
| Modal, any other TCP port under a restricted policy | Refused, also for allowed hosts | `refused` |

Name lookups are answered under every network condition, so a lookup alone does not show that a host was reachable.

- **mitmproxy can change a task.** Programs with their own CA list (Chrome, Java, certificate pinning) refuse its certificate, so their first connection to a host fails. Later connections to that host pass through unread. Use the `netlog` arm when that would change the task.
- **Web search on the provider's servers is in no record.** It never touches the container's network and shows only in the trajectory. A page fetch by the harness itself (e.g. `WebFetch` of Claude Code) is recorded.
- **mitmproxy needs Docker Compose 2.30+ and Engine 26+** on local Docker, for the `post_start` hook and the volume `subpath` of `proxy.yaml`. The proxy's certificate is appended to the system store only where `/etc/ssl/certs/ca-certificates.crt` exists.
- **Start-up on Modal.** Harbor does not wait for the Zeek container there, so connections in the first seconds of a trial can be missed.
- **A recorder can fail.** `recorder_failures` in `run.json` lists a recorder that did not start or stopped (the lines of `artifacts/netlog/failed`), a restart of mitmproxy, and a Zeek that saw no flow while programs reached the internet. mitmdump's errors are in `artifacts/netlog/mitm/mitmdump.log`.
- **A server the proxy cannot reach looks reachable.** The program's connect and TLS handshake with mitmproxy succeed, and then the request gets no answer.
- **mitmproxy does not see IPv6.** Only Zeek and `connlog.so` record IPv6 traffic.
- **The CA variables of `proxy.yaml` replace a value the task sets itself**, e.g. its own `SSL_CERT_FILE`.
- **A statically linked harness is invisible to `connlog.so`**, e.g. the native binary of codex. Its own connections, e.g. to its model provider, are `unknown` without a program. Its start comes only from the programs it starts, so in a trial where it starts no program that connects, `setup` cannot be separated. `agent_start_of` then counts every connection as `setup` when `result.json` has an agent setup and the trajectory is missing, which means the setup failed, and otherwise none.
- **`connlog.so` can drop a line right after a fork.** The first thread of a forked child that logs describes the process, and a thread that loses that race drops its line.
- **Not recorded or not checked.** The verifier phase (artifacts are collected before it), and whether the recorders change task outcomes.

## Files

| Path | Purpose |
|---|---|
| `connlog/connlog.c` | Source of `connlog.so` |
| `zeek/` | Zeek image, which also builds and installs `connlog.so` |
| `proxy/` | mitmproxy image and its logging addon |
| `compose/` | Compose files that attach the recorders to a task |
| `netrecord.py` | Merge the records of one trial |
| `agent_harnesses.py` | The harness of each Harbor agent: its process pattern and the tool arguments that hold a command or a URL |
| `recorders.mmd`, `recorders.svg` | The diagram above: its Mermaid source and the picture rendered from it |
| `run_tb.sh` | Run Terminal-Bench tasks with an agent harness through Harbor and summarize each trial |
| `summarize.py` | Reduce one trial to `run.json`, `steps.jsonl`, `connections.jsonl` and `internet_use.tsv` |
| `internet_use.py` | Group the external connections of `summary/connections.jsonl` into the rows of `summary/internet_use.tsv` |
