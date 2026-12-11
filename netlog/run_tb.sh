#!/usr/bin/env bash
# Run Terminal-Bench tasks with an agent harness through Harbor, with or without
# the network records, and summarize each trial with summarize.py.
#
#   netlog/run_tb.sh <recording> <task> [<task> ...]
#
#   recording:  plain   no recording
#               netlog  Zeek and connlog.so
#               proxy   Zeek, connlog.so and mitmproxy
#
# Options, given as environment variables:
#   AGENT=claude-code                   or codex, mini-swe-agent, or oracle, the task's
#                                       reference solution without a model. The harnesses
#                                       are those of netlog/agent_harnesses.py.
#   MODEL=<provider>/<model>            anthropic/claude-sonnet-5-5 by default for
#                                       claude-code, required for codex and mini-swe-agent
#   ENV_TYPE=modal                      or docker, which builds the recorder images first
#   AGENT_HOURS=1                       agent time limit in hours, scaled from the task's own
#   LABEL=<word>                        appended to the recording in the run folder, e.g. proxy-note
#   AGENT_NETWORK=allowlist             while the agent runs, only the model provider's host
#                                       is reachable. Setup and the verifier keep the task's
#                                       own network. The hosts are passed to Harbor with
#                                       --allow-agent-host and recorded in run.json.
#   AGENT_NETWORK_ALLOWED_HOSTS=<file>  hosts also reachable under AGENT_NETWORK=allowlist,
#                                       one per line, e.g. pypi.org, with # comments
#   INSTRUCTION_NOTE=<file>             text added to the end of the task's instruction
#   MAX_CONCURRENT_TASKS=4              tasks that run at once
#   WORK=<repo>/netlog-runs             where the clone, notes and runs go (ignored by git)
#
# Each run gets its own folder under $WORK/runs/, laid out as netlog/README.md
# shows.
#
# Needs bash 4.4+, uv, harbor ("uv tool install 'harbor[modal]==0.28.0'"), and
# the model provider's credential. For claude-code that is
# `export CLAUDE_CODE_OAUTH_TOKEN=...` (from `claude setup-token`), and each trial
# uses subscription quota. For the other agents Harbor reports a missing key, e.g.
# OPENAI_API_KEY for codex or for an openai/ model of mini-swe-agent, and
# OPENROUTER_API_KEY for an openrouter/ model. On Modal it also needs a Modal token.
# The exit status is 1 when any task failed: Harbor failed, the summary failed,
# or the summary shows an exception, an unreadable result or a failed recorder.
set -euo pipefail
if [ "${BASH_VERSINFO[0]}" -lt 4 ] || { [ "${BASH_VERSINFO[0]}" -eq 4 ] && [ "${BASH_VERSINFO[1]}" -lt 4 ]; }; then
  echo "run_tb.sh: needs bash 4.4 or later for wait -n and inherit_errexit, found $BASH_VERSION" >&2
  exit 1
fi
# Also stop inside $(...), so that a failed helper is not read as an empty answer.
shopt -s inherit_errexit

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(dirname "$HERE")"
TB_REPO=https://github.com/harbor-framework/terminal-bench
TB_REF=0e13f62ec78bac0bd76121e6aa08d94069a4d3b0
PYTHON=(uv run --quiet --project "$REPO" python -I)
export HARBOR_TELEMETRY=off

AGENT="${AGENT:-claude-code}"
MODEL="${MODEL:-}"
ENV_TYPE="${ENV_TYPE:-modal}"
AGENT_HOURS="${AGENT_HOURS:-1}"
LABEL="${LABEL:-}"
AGENT_NETWORK="${AGENT_NETWORK:-}"
AGENT_NETWORK_ALLOWED_HOSTS="${AGENT_NETWORK_ALLOWED_HOSTS:-}"
# The hosts the agent may reach under AGENT_NETWORK=allowlist, i.e. the model
# provider's host and the hosts of the file AGENT_NETWORK_ALLOWED_HOSTS, set once by
# validate_options so that an edit of the file during the run changes no task.
ALLOWED_HOSTS=()
INSTRUCTION_NOTE="${INSTRUCTION_NOTE:-}"
MAX_CONCURRENT_TASKS="${MAX_CONCURRENT_TASKS:-4}"
WORK="${WORK:-$REPO/netlog-runs}"

main() {
  [ $# -ge 2 ] || die "usage: run_tb.sh <plain|netlog|proxy> <task> [<task> ...]"
  RECORDING="$1"; shift
  validate_options "$@"
  TB="$WORK/cache/terminal-bench"
  [ -d "$TB/tasks" ] || fetch_task_repository
  check_tasks_exist "$@"
  if [ "$ENV_TYPE" = docker ] && [ "$RECORDING" != plain ]; then build_recorder_images; fi
  run_tasks "$@"
}

die() {
  echo "run_tb.sh: $*" >&2
  exit 1
}

# Check every option and the task names before anything is created. Also set
# what depends on AGENT, which for claude-code is the default MODEL and
# CLAUDE_FORCE_OAUTH.
validate_options() {
  case "$RECORDING" in plain|netlog|proxy) ;; *) die "unknown recording: $RECORDING (plain, netlog or proxy)";; esac
  # The harnesses of netlog/agent_harnesses.py, which a test keeps equal to this list.
  case "$AGENT" in claude-code|codex|mini-swe-agent|oracle) ;; *) die "unknown AGENT: $AGENT, see the header of run_tb.sh";; esac
  case "$ENV_TYPE" in docker|modal) ;; *) die "unknown ENV_TYPE: $ENV_TYPE (docker or modal)";; esac
  case "$AGENT_NETWORK" in ''|allowlist) ;; *) die "unknown AGENT_NETWORK: $AGENT_NETWORK (allowlist or empty)";; esac
  [[ "$AGENT_HOURS" =~ ^([0-9]+\.?[0-9]*|\.[0-9]+)$ ]] && [[ "$AGENT_HOURS" =~ [1-9] ]] \
    || die "AGENT_HOURS must be a positive number, got: $AGENT_HOURS"
  [[ "$MAX_CONCURRENT_TASKS" =~ ^[1-9][0-9]*$ ]] \
    || die "MAX_CONCURRENT_TASKS must be a positive whole number, got: $MAX_CONCURRENT_TASKS"
  [[ -z "$LABEL" || "$LABEL" =~ ^[a-z0-9][a-z0-9-]*$ ]] \
    || die "LABEL must be lowercase letters, digits and hyphens, got: $LABEL"
  if [ "$AGENT" = claude-code ]; then MODEL="${MODEL:-anthropic/claude-sonnet-5-5}"; fi
  if [ "$AGENT" != oracle ]; then
    [ -n "$MODEL" ] || die "MODEL is required for AGENT=$AGENT, e.g. MODEL=openai/<model>"
    [[ "$MODEL" =~ ^[^/[:space:]]+/[^[:space:]]+$ ]] || die "MODEL must be <provider>/<model>, got: $MODEL"
  fi
  if [ -n "$INSTRUCTION_NOTE" ]; then
    [ -f "$INSTRUCTION_NOTE" ] && [ -r "$INSTRUCTION_NOTE" ] || die "INSTRUCTION_NOTE is not a readable file: $INSTRUCTION_NOTE"
    INSTRUCTION_NOTE="$(cd "$(dirname "$INSTRUCTION_NOTE")" && pwd)/$(basename "$INSTRUCTION_NOTE")"
  fi
  [ -n "$WORK" ] || die "WORK is empty"
  local task seen=" "
  for task in "$@"; do
    [[ "$task" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || die "not a task name: $task"
    [[ "$seen" != *" $task "* ]] || die "task given twice: $task"
    seen+="$task "
  done
  command -v uv >/dev/null || die "uv not found"
  command -v harbor >/dev/null || die "harbor not found"
  if [ -n "$AGENT_NETWORK_ALLOWED_HOSTS" ]; then
    [ "$AGENT_NETWORK" = allowlist ] || die "AGENT_NETWORK_ALLOWED_HOSTS needs AGENT_NETWORK=allowlist"
    [ -f "$AGENT_NETWORK_ALLOWED_HOSTS" ] && [ -r "$AGENT_NETWORK_ALLOWED_HOSTS" ] \
      || die "AGENT_NETWORK_ALLOWED_HOSTS is not a readable file: $AGENT_NETWORK_ALLOWED_HOSTS"
    AGENT_NETWORK_ALLOWED_HOSTS="$(cd "$(dirname "$AGENT_NETWORK_ALLOWED_HOSTS")" && pwd)/$(basename "$AGENT_NETWORK_ALLOWED_HOSTS")"
  fi
  if [ "$AGENT_NETWORK" = allowlist ]; then
    # run_tb.sh runs Claude Code with a subscription token, which reaches Anthropic
    # whatever provider the model name gives.
    [ "$AGENT" != claude-code ] || [[ "$MODEL" == anthropic/* ]] \
      || die "AGENT_NETWORK=allowlist with AGENT=claude-code needs an anthropic/ model, got: $MODEL"
    local -a allowed_hosts_arguments=()
    if [ "$AGENT" != oracle ]; then allowed_hosts_arguments+=(--model "$MODEL"); fi
    if [ -n "$AGENT_NETWORK_ALLOWED_HOSTS" ]; then
      allowed_hosts_arguments+=(--hosts-file "$AGENT_NETWORK_ALLOWED_HOSTS")
    fi
    local allowed_hosts_text
    allowed_hosts_text="$("${PYTHON[@]}" "$HERE/set_agent_network_policy.py" allowed-hosts "${allowed_hosts_arguments[@]}")" \
      || die "could not decide the hosts of AGENT_NETWORK=allowlist, see the line above"
    if [ -n "$allowed_hosts_text" ]; then mapfile -t ALLOWED_HOSTS <<< "$allowed_hosts_text"; fi
  fi
  if [ "$AGENT" = claude-code ]; then
    [ -n "${CLAUDE_CODE_OAUTH_TOKEN:-}" ] || die "CLAUDE_CODE_OAUTH_TOKEN is not set (run: claude setup-token)"
    # Use the subscription even if an API key is also set on this machine.
    export CLAUDE_FORCE_OAUTH=1
  fi
  if [ "$ENV_TYPE" = modal ] && [ ! -f "$HOME/.modal.toml" ] && [ -z "${MODAL_TOKEN_ID:-}" ]; then
    die "no Modal token (run: uvx modal token new)"
  fi
  if [ "$ENV_TYPE" = docker ] && [ "$RECORDING" != plain ]; then
    command -v docker >/dev/null || die "docker not found"
  fi
  WORK="$(mkdir -p "$WORK" && cd "$WORK" && pwd)"
}

# Clone the pinned commit with depth 1 into a temporary folder and rename it,
# so that a failed fetch leaves no half clone that later runs would take for a
# whole one.
fetch_task_repository() {
  mkdir -p "$WORK/cache"
  local clone
  clone="$(mktemp -d "$WORK/cache/terminal-bench.partial.XXXXXX")"
  echo "fetching $TB_REPO at $TB_REF"
  if ! { git init -q "$clone" \
      && git -C "$clone" fetch -q --depth 1 "$TB_REPO" "$TB_REF" \
      && git -C "$clone" checkout -q FETCH_HEAD; }; then
    rm -rf "$clone"
    die "could not fetch $TB_REPO at $TB_REF"
  fi
  # Another run of this script may have finished its clone first.
  if [ -d "$TB/tasks" ]; then rm -rf "$clone"; else mv "$clone" "$TB"; fi
}

# Check that each task exists and, under AGENT_NETWORK, that its agent phase gets
# no hosts beyond the ones run_tb.sh passes and records.
check_tasks_exist() {
  local task
  for task in "$@"; do
    [ -f "$TB/tasks/$task/task.toml" ] || die "no such task in $TB/tasks: $task"
    if [ -n "$AGENT_NETWORK" ]; then
      "${PYTHON[@]}" "$HERE/set_agent_network_policy.py" check "$TB/tasks/$task/task.toml" \
        || die "AGENT_NETWORK cannot be applied to $task, see the line above"
    fi
  done
}

# Build the recorder images that the compose files name, from the code of this
# repository, since local Docker uses them without the build- files.
build_recorder_images() {
  echo "building tb-netlog:dev"
  docker build -q -t tb-netlog:dev -f "$HERE/zeek/Dockerfile" "$HERE" >/dev/null
  if [ "$RECORDING" = proxy ]; then
    echo "building tb-netlog-proxy:dev"
    docker build -q -t tb-netlog-proxy:dev -f "$HERE/proxy/Dockerfile" "$HERE" >/dev/null
  fi
}

# Start one background run per task, at most MAX_CONCURRENT_TASKS at once, and
# exit with 1 after all have finished when any of them failed. A run that
# succeeds leaves a file named after its task in a temporary folder, so a run
# that stopped anywhere is one without it.
run_tasks() {
  local succeeded_dir task running=0
  succeeded_dir="$(mktemp -d)"
  for task in "$@"; do
    if [ "$running" -ge "$MAX_CONCURRENT_TASKS" ]; then
      wait -n || true
      running=$((running - 1))
    fi
    run_task "$task" "$succeeded_dir" &
    running=$((running + 1))
  done
  wait || true
  local -a failed_tasks=()
  for task in "$@"; do
    [ -f "$succeeded_dir/$task" ] || failed_tasks+=("$task")
  done
  rm -r "$succeeded_dir"
  [ "${#failed_tasks[@]}" -eq 0 ] || die "failed: ${failed_tasks[*]}"
}

# Make the run folder, copy the task into it, run Harbor, summarize the trial
# and check the summary. Touches <succeeded_dir>/<task> only when all of it
# went well.
run_task() {
  local task="$1" succeeded_dir="$2"
  local recording_folder="$RECORDING${LABEL:+-$LABEL}"
  local run_id
  run_id="$task/$recording_folder/$(date +%Y%m%d-%H%M%S)"
  local run_dir="$WORK/runs/$run_id"
  mkdir -p "$(dirname "$run_dir")"
  mkdir "$run_dir"
  copy_task "$TB/tasks/$task" "$run_dir/task"
  local settings restricted multiplier
  settings="$(task_settings_of "$run_dir/task/task.toml")"
  read -r restricted multiplier <<< "$settings"
  local -a compose_options=()
  if [ "$RECORDING" != plain ]; then
    local compose_files compose_file
    compose_files="$(compose_files_for "$restricted")"
    for compose_file in $compose_files; do
      compose_options+=(--extra-docker-compose "$HERE/compose/$compose_file")
    done
    compose_options+=(-c "$HERE/compose/job-artifacts.json")
  fi
  local -a agent_options=(-a "$AGENT")
  local model=""
  if [ "$AGENT" != oracle ]; then model="$MODEL"; agent_options+=(-m "$model"); fi
  # Hosts given this way replace Harbor's own guess of the model provider's host.
  local allowed_host
  for allowed_host in "${ALLOWED_HOSTS[@]}"; do agent_options+=(--allow-agent-host "$allowed_host"); done

  echo "[$(date +%H:%M:%S)] start  $run_id"
  local harbor_status=0
  harbor run -p "$run_dir/task" "${agent_options[@]}" -e "$ENV_TYPE" "${compose_options[@]}" \
    --agent-timeout-multiplier "$multiplier" -o "$run_dir" --job-name harbor \
    > "$run_dir/harbor.log" 2>&1 || harbor_status=$?
  echo "[$(date +%H:%M:%S)] finish $run_id, harbor exit status $harbor_status"

  local -a trial_dirs=("$run_dir"/harbor/*/)
  if [ ! -d "${trial_dirs[0]}" ]; then
    echo "  no trial folder in $run_dir/harbor, see $run_dir/harbor.log" >&2
    return 1
  fi
  local -a run_options=(
    "run_id=$run_id" "recording=$RECORDING" "label=$LABEL" "agent=$AGENT" "model=$model"
    "env_type=$ENV_TYPE" "agent_hours=$AGENT_HOURS" "agent_timeout_multiplier=$multiplier"
    "agent_network=$AGENT_NETWORK" "agent_network_allowed_hosts_file=${AGENT_NETWORK_ALLOWED_HOSTS##*/}"
    "agent_network_allowlist=$(IFS=,; echo "${ALLOWED_HOSTS[*]}")"
    "instruction_note=${INSTRUCTION_NOTE##*/}"
    "harbor_exit_status=$harbor_status"
  )
  local -a summary_arguments=() run_option
  for run_option in "${run_options[@]}"; do summary_arguments+=(--run-option "$run_option"); done
  "${PYTHON[@]}" "$HERE/summarize.py" "${trial_dirs[0]}" "$run_dir/netlog-summary" "${summary_arguments[@]}"
  [ "$harbor_status" -eq 0 ] || return 1
  check_run_summary "$run_dir/netlog-summary/run.json"
  touch "$succeeded_dir/$task"
}

# Copy a task and apply AGENT_NETWORK, AGENT_NETWORK_ALLOWED_HOSTS and
# INSTRUCTION_NOTE to the copy. On
# Modal the recorder sources go along, since the build- files build the images
# from /harbor/environment/_netlog, where Harbor uploads <task>/environment.
copy_task() {
  local source_dir="$1" task_dir="$2"
  cp -R "$source_dir" "$task_dir"
  if [ -n "$AGENT_NETWORK" ]; then
    # The hosts go to Harbor with --allow-agent-host, see run_task.
    "${PYTHON[@]}" "$HERE/set_agent_network_policy.py" set "$task_dir/task.toml" "$AGENT_NETWORK"
  fi
  if [ -n "$INSTRUCTION_NOTE" ]; then
    { echo; cat "$INSTRUCTION_NOTE"; } >> "$task_dir/instruction.md"
  fi
  if [ "$ENV_TYPE" = modal ] && [ "$RECORDING" != plain ]; then
    mkdir "$task_dir/environment/_netlog"
    cp -R "$HERE/connlog" "$HERE/zeek" "$HERE/proxy" "$task_dir/environment/_netlog/"
  fi
}

# Print two words for a task.toml. The first is yes when any table sets a
# network mode other than public, or the older `allow_internet = false`. The
# second is the multiplier of the [agent] timeout_sec that gives AGENT_HOURS.
task_settings_of() {
  "${PYTHON[@]}" -c '
import sys, tomllib

def modes_of(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "network_mode":
                yield item
            elif key == "allow_internet" and item is False:
                yield "no-network"
            else:
                yield from modes_of(item)
    elif isinstance(value, list):
        for item in value:
            yield from modes_of(item)

with open(sys.argv[1], "rb") as file:
    config = tomllib.load(file)
restricted = any(mode != "public" for mode in modes_of(config))
multiplier = float(sys.argv[2]) * 3600 / config["agent"]["timeout_sec"]
print("yes" if restricted else "no", multiplier)
' "$1" "$AGENT_HOURS"
}

# Print the compose files of the recording, one per line, in the order Harbor needs.
# On local Docker a task where some phase restricts the network gets Harbor's
# egress sidecar, whose network namespace the recorders join without the
# -main-network files.
compose_files_for() {
  local restricted="$1"
  [ "$ENV_TYPE" = docker ] || restricted=no
  echo netlog.yaml
  [ "$restricted" = yes ] || echo netlog-main-network.yaml
  [ "$ENV_TYPE" != modal ] || echo build-netlog.yaml
  [ "$RECORDING" = proxy ] || return 0
  echo proxy.yaml
  [ "$restricted" = yes ] || echo proxy-main-network.yaml
  [ "$ENV_TYPE" != modal ] || echo build-proxy.yaml
}

# Fail when run.json shows an exception, an unreadable result.json or a
# recorder that failed, and print which.
check_run_summary() {
  "${PYTHON[@]}" -c '
import json, sys

with open(sys.argv[1]) as file:
    run = json.load(file)
problems = []
if run["exception_type"]:
    problems.append("exception " + run["exception_type"])
if not run["result_readable"]:
    problems.append("result.json unreadable")
if run["recorder_failures"]:
    problems.append("recorder failures: " + "; ".join(run["recorder_failures"]))
if problems:
    sys.exit("  " + sys.argv[1] + ": " + ", ".join(problems))
' "$1"
}

main "$@"
