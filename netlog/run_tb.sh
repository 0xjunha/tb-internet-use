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
#   ENV_TYPE=modal                      or docker, which builds the recorder images first,
#                                       or hub for Harbor Hub, tried only with
#                                       the recordings plain and netlog and the
#                                       agents claude-code, oracle and codex with
#                                       an openai/ model
#   HUB_ORG=<organization>              the Harbor Hub organization that runs the jobs, your
#                                       personal one when empty
#   AGENT_HOURS=1                       agent time limit in hours, scaled from the task's own
#   LABEL=<word>                        appended to the recording in the run folder, e.g. proxy-note
#   AGENT_NETWORK=allowlist             while the agent runs, only the model provider's host
#                                       is reachable. Setup and the verifier keep the task's
#                                       own network. The hosts are passed to Harbor with
#                                       --allow-agent-host and recorded in run.json.
#                                       A variable that sends the harness to another
#                                       host, e.g. ANTHROPIC_BASE_URL or CLAUDE_CODE_USE_BEDROCK,
#                                       stops the script when it is set in the environment
#                                       or in a .env.local of the folder it is called from.
#   AGENT_NETWORK_ALLOWED_HOSTS=<file>  hosts also reachable under AGENT_NETWORK=allowlist,
#                                       one per line, e.g. pypi.org, with # comments
#   INSTRUCTION_NOTE=<file>             text added to the end of the task's instruction
#   MAX_CONCURRENT_TASKS=4              tasks that run at once
#   WORK=<repo>/netlog-runs             where the clone, notes and runs go (ignored by git).
#                                       The tasks come from a clone of terminal-bench at
#                                       TB_REF, fetched on the first run. A clone at another
#                                       commit stops the script until it is removed or moved.
#
# Each run gets its own folder under $WORK/runs/, laid out as netlog/README.md
# shows.
#
# Needs bash 4.4+, uv, harbor ("uv tool install 'harbor[modal]==0.28.0'"), and
# the model provider's credential. For claude-code that is
# `export CLAUDE_CODE_OAUTH_TOKEN=...` (from `claude setup-token`), and each trial
# uses subscription quota. For the other agents on Modal and local Docker Harbor
# reports a missing key, e.g. OPENAI_API_KEY for codex or for an openai/ model of
# mini-swe-agent, and OPENROUTER_API_KEY for an openrouter/ model. On Modal it also
# needs a Modal token, and on Harbor Hub harbor must be logged in to the Hub. A Hub
# job of codex needs OPENAI_API_KEY exported in the shell that runs this script,
# which stops when it is not. A key only in .env.local is refused here, although
# Harbor itself would read it from there.
# The wait for a Hub job has no time limit. Each task runs in the background, and
# bash makes background commands ignore Ctrl-C, so after Ctrl-C the runs already
# started go on waiting, downloading and summarizing, on every ENV_TYPE. A Hub
# job also goes on when its run is killed, and `harbor hub job download <id>
# -o <dir>` fetches it with the id in hub_job_id of the run folder.
# The exit status is 1 when any task failed or has incomplete network records. A task
# failed when Harbor or the Hub job failed, the summary failed, or the summary shows an
# exception or an unreadable result. Its network records are incomplete when the summary
# shows a failed recorder, a recorder of the recording without records, or no external
# connection at all for an agent with a harness. The summary is written whenever a trial
# folder exists and summarize.py did not fail, and incomplete records do not change the
# trial's own result. Each task with a problem gets a line, and the last line names the
# tasks of each kind.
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
TB_REF=d67599388f60e132642ea8b428f31a2f7e3268cc
PYTHON=(uv run --quiet --project "$REPO" python -I)
export HARBOR_TELEMETRY=off

AGENT="${AGENT:-claude-code}"
MODEL="${MODEL:-}"
ENV_TYPE="${ENV_TYPE:-modal}"
HUB_ORG="${HUB_ORG:-}"
# Seconds between two asks of `harbor hub job status` while a Hub job runs.
HUB_POLL_SECONDS=60
# Failed asks in a row after which the wait for a Hub job gives up. A single
# failure can be a network blip during a wait of an hour or more, which should
# not end a run whose job goes on.
MAX_FAILED_HUB_STATUS_CALLS_IN_A_ROW=3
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
  check_task_repository_commit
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
  case "$ENV_TYPE" in docker|modal|hub) ;; *) die "unknown ENV_TYPE: $ENV_TYPE (docker, modal or hub)";; esac
  if [ "$ENV_TYPE" = hub ]; then
    [ "$RECORDING" != proxy ] || die "the recording proxy was not tried on Harbor Hub, use plain or netlog"
    hub_secret_variable_of "$AGENT" > /dev/null \
      || die "AGENT=$AGENT was not tried on Harbor Hub, use claude-code, codex or oracle"
  fi
  [ -z "$HUB_ORG" ] || [ "$ENV_TYPE" = hub ] || die "HUB_ORG needs ENV_TYPE=hub"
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
  if [ "$ENV_TYPE" = hub ] && [ "$AGENT" = codex ]; then
    [[ "$MODEL" == openai/* ]] \
      || die "AGENT=codex with a model of another provider than openai/ was not tried on Harbor Hub, got: $MODEL"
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
    local -a endpoint_variables_arguments=(--agent-network "$AGENT_NETWORK" --agent "$AGENT")
    if [ "$AGENT" != oracle ]; then endpoint_variables_arguments+=(--model "$MODEL"); fi
    "${PYTHON[@]}" "$HERE/set_agent_network_policy.py" check-endpoint-variables "${endpoint_variables_arguments[@]}" \
      || die "AGENT_NETWORK=allowlist cannot hold for this harness, see the line above"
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
  if [ "$ENV_TYPE" = hub ]; then
    local hub_secret_variable
    hub_secret_variable="$(hub_secret_variable_of "$AGENT")"
    # Harbor reads the value of this variable from the environment of this script
    # when it launches the job. Harbor would also take it from .env.local, but this
    # check accepts only an exported variable.
    [ -z "$hub_secret_variable" ] || [ -n "${!hub_secret_variable:-}" ] \
      || die "$hub_secret_variable is not exported in this shell, which a Hub job of AGENT=$AGENT needs. A key only in .env.local is not used"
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

# Stop when the clone of the tasks, e.g. one made before TB_REF changed, holds
# another commit than TB_REF. The clone is left as it is.
check_task_repository_commit() {
  local commit=""
  if [ -e "$TB/.git" ]; then commit="$(git -C "$TB" rev-parse HEAD 2>/dev/null || true)"; fi
  [ "$commit" = "$TB_REF" ] \
    || die "$TB holds commit ${commit:-none (not a git clone)} instead of TB_REF $TB_REF, remove or move that folder to fetch the pinned commit"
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
# exit with 1 after all have finished when any of them failed or has incomplete
# network records. A run that gets through leaves a file named after its task in
# a temporary folder, holding `succeeded` or `network records incomplete`, so a
# run that stopped anywhere is one without it.
run_tasks() {
  local outcome_dir task running=0
  outcome_dir="$(mktemp -d)"
  for task in "$@"; do
    if [ "$running" -ge "$MAX_CONCURRENT_TASKS" ]; then
      wait -n || true
      running=$((running - 1))
    fi
    run_task "$task" "$outcome_dir" &
    running=$((running + 1))
  done
  wait || true
  local -a failed_tasks=() incomplete_tasks=()
  for task in "$@"; do
    if [ ! -f "$outcome_dir/$task" ]; then
      failed_tasks+=("$task")
    elif [ "$(cat "$outcome_dir/$task")" != succeeded ]; then
      incomplete_tasks+=("$task")
    fi
  done
  rm -r "$outcome_dir"
  local outcome_message=""
  [ "${#failed_tasks[@]}" -eq 0 ] || outcome_message="failed: ${failed_tasks[*]}"
  if [ "${#incomplete_tasks[@]}" -ne 0 ]; then
    outcome_message+="${outcome_message:+; }network records incomplete: ${incomplete_tasks[*]}"
  fi
  [ -z "$outcome_message" ] || die "$outcome_message"
}

# Make the run folder, copy the task into it, run Harbor, summarize the trial
# and check the summary. Writes <outcome_dir>/<task> only when the trial went
# well, with `succeeded` or, when only its network records are incomplete,
# `network records incomplete`.
run_task() {
  local task="$1" outcome_dir="$2"
  local recording_folder="$RECORDING${LABEL:+-$LABEL}"
  local started_at run_id run_dir mkdir_error
  while true; do
    started_at="$(date +%Y%m%d-%H%M%S)"
    run_id="$task/$recording_folder/$started_at"
    run_dir="$WORK/runs/$run_id"
    mkdir -p "$(dirname "$run_dir")"
    if mkdir_error="$(mkdir "$run_dir" 2>&1)"; then break; fi
    if [ ! -d "$run_dir" ]; then
      echo "  $mkdir_error" >&2
      return 1
    fi
    # Another run of the task with the same recording began in the same second.
    sleep 1
  done
  copy_task "$TB/tasks/$task" "$run_dir/task"
  local settings restricted multiplier
  settings="$(task_settings_of "$run_dir/task/task.toml")"
  read -r restricted multiplier <<< "$settings"
  local -a compose_options=()
  if [ "$RECORDING" != plain ]; then
    local compose_files compose_file
    compose_files="$(compose_files_for "$restricted")"
    if [ "$ENV_TYPE" = hub ]; then
      write_task_compose_file "$run_dir/task" $compose_files
    else
      for compose_file in $compose_files; do
        compose_options+=(--extra-docker-compose "$HERE/compose/$compose_file")
      done
    fi
    compose_options+=(-c "$HERE/compose/job-artifacts.json")
  fi
  local -a agent_options=(-a "$AGENT")
  local model=""
  if [ "$AGENT" != oracle ]; then model="$MODEL"; agent_options+=(-m "$model"); fi
  # Hosts given this way replace Harbor's own guess of the model provider's host.
  local allowed_host
  for allowed_host in "${ALLOWED_HOSTS[@]}"; do agent_options+=(--allow-agent-host "$allowed_host"); done

  echo "[$(date +%H:%M:%S)] start  $run_id"
  local -a harbor_options=(
    -p "$run_dir/task" "${agent_options[@]}" "${compose_options[@]}"
    --agent-timeout-multiplier "$multiplier"
  )
  # It goes to the run option harbor_exit_status. On Harbor Hub it is the 0 or 1
  # that run_hub_job returns.
  local harbor_status=0
  if [ "$ENV_TYPE" = hub ]; then
    run_hub_job "$run_dir" "$task--$recording_folder--$AGENT--$started_at" "${harbor_options[@]}" \
      || harbor_status=$?
  else
    harbor run "${harbor_options[@]}" -e "$ENV_TYPE" -o "$run_dir" --job-name harbor \
      > "$run_dir/harbor.log" 2>&1 || harbor_status=$?
  fi
  echo "[$(date +%H:%M:%S)] finish $run_id, harbor exit status $harbor_status"

  local -a trial_dirs=("$run_dir"/harbor/*/)
  if [ ! -d "${trial_dirs[0]}" ]; then
    local see_also=""
    if [ "$ENV_TYPE" = hub ]; then see_also=" and $run_dir/hub_job_status"; fi
    echo "  failed: $task: no trial folder in $run_dir/harbor, see $run_dir/harbor.log$see_also" >&2
    return 1
  fi
  local -a run_options=(
    "run_id=$run_id" "tb_ref=$TB_REF" "recording=$RECORDING" "label=$LABEL" "agent=$AGENT" "model=$model"
    "env_type=$ENV_TYPE" "agent_hours=$AGENT_HOURS" "agent_timeout_multiplier=$multiplier"
    "agent_network=$AGENT_NETWORK" "agent_network_allowed_hosts_file=${AGENT_NETWORK_ALLOWED_HOSTS##*/}"
    "agent_network_allowlist=$(IFS=,; echo "${ALLOWED_HOSTS[*]}")"
    "instruction_note=${INSTRUCTION_NOTE##*/}"
    "harbor_exit_status=$harbor_status"
  )
  if [ "$ENV_TYPE" = hub ]; then
    run_options+=(
      "hub_job_id=$(cat "$run_dir/hub_job_id" 2>/dev/null || true)"
      "hub_job_status=$(cat "$run_dir/hub_job_status" 2>/dev/null || true)"
      "hub_org=$HUB_ORG"
    )
  fi
  local -a summary_arguments=() run_option
  for run_option in "${run_options[@]}"; do summary_arguments+=(--run-option "$run_option"); done
  if ! "${PYTHON[@]}" "$HERE/summarize.py" "${trial_dirs[0]}" "$run_dir/netlog-summary" "${summary_arguments[@]}"; then
    echo "  failed: $task: summarize.py failed, see the lines above" >&2
    return 1
  fi
  local summary_status=0
  check_run_summary "$task" "$run_dir/netlog-summary/run.json" "$harbor_status" || summary_status=$?
  case "$summary_status" in
    0) echo succeeded > "$outcome_dir/$task" ;;
    "$NETWORK_RECORDS_INCOMPLETE_STATUS") echo "network records incomplete" > "$outcome_dir/$task" ;;
    *) return 1 ;;
  esac
}

# Copy a task and apply AGENT_NETWORK, AGENT_NETWORK_ALLOWED_HOSTS and
# INSTRUCTION_NOTE to the copy. On Modal and Harbor Hub the recorder sources go
# along, since the build- files build the images from
# /harbor/environment/_netlog, where Harbor uploads <task>/environment.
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
  if [ "$ENV_TYPE" != docker ] && [ "$RECORDING" != plain ]; then
    mkdir "$task_dir/environment/_netlog"
    cp -R "$HERE/connlog" "$HERE/zeek" "$HERE/proxy" "$task_dir/environment/_netlog/"
  fi
}

# Print two words for a task.toml. The first is yes when a phase that runs in
# the task's container restricts the network, see is_network_restricted of
# set_agent_network_policy.py. The second is the multiplier of the [agent]
# timeout_sec that gives AGENT_HOURS.
task_settings_of() {
  "${PYTHON[@]}" -c '
import sys, tomllib

sys.path.insert(0, sys.argv[3])
from set_agent_network_policy import is_network_restricted

with open(sys.argv[1], "rb") as file:
    config = tomllib.load(file)
multiplier = float(sys.argv[2]) * 3600 / config["agent"]["timeout_sec"]
print("yes" if is_network_restricted(config) else "no", multiplier)
' "$1" "$AGENT_HOURS" "$HERE"
}

# Print the compose files of the recording, one per line, in the order Harbor needs.
# On local Docker a task where some phase restricts the network gets Harbor's
# egress sidecar, whose network namespace the recorders join without the
# -main-network files. Modal and Harbor Hub build the images from the build- files.
compose_files_for() {
  local restricted="$1"
  [ "$ENV_TYPE" = docker ] || restricted=no
  echo netlog.yaml
  [ "$restricted" = yes ] || echo netlog-main-network.yaml
  [ "$ENV_TYPE" = docker ] || echo build-netlog.yaml
  [ "$RECORDING" = proxy ] || return 0
  echo proxy.yaml
  [ "$restricted" = yes ] || echo proxy-main-network.yaml
  [ "$ENV_TYPE" = docker ] || echo build-proxy.yaml
}

# Merge the task's own environment/docker-compose.yaml, if it has one, and the
# given files of netlog/compose into that file of the task copy. Harbor Hub
# refuses extra compose files but merges a task's own file at their place.
write_task_compose_file() {
  local task_dir="$1"; shift
  local task_compose_file="$task_dir/environment/docker-compose.yaml"
  local -a compose_paths=()
  [ ! -f "$task_compose_file" ] || compose_paths+=("$task_compose_file")
  local compose_file
  for compose_file in "$@"; do compose_paths+=("$HERE/compose/$compose_file"); done
  "${PYTHON[@]}" "$HERE/merge_compose_files.py" "$task_compose_file" "${compose_paths[@]}"
}

# Launch one trial as a Harbor Hub job with the given options of `harbor run`,
# wait until the job ends and download it into <run_dir>/harbor/, where a local
# run leaves its trial folder. Harbor's output goes to <run_dir>/harbor.log, the
# job id to <run_dir>/hub_job_id, so that a job can be downloaded by hand when
# this script stops early, and the final status of the job to
# <run_dir>/hub_job_status. Return 1 when the job could not be launched,
# followed or downloaded, or ended in another status than completed.
# Every step checks its own status, since a caller's || turns off errexit here.
run_hub_job() {
  local run_dir="$1" job_name="$2"; shift 2
  local -a hub_options=()
  local hub_secret_variable
  hub_secret_variable="$(hub_secret_variable_of "$AGENT")" || return 1
  if [ -n "$hub_secret_variable" ]; then
    # Only the name of the variable is passed. Harbor reads its value.
    hub_options+=(--one-off-secret "$hub_secret_variable" --credential-mode direct)
  fi
  if [ -n "$HUB_ORG" ]; then hub_options+=(--org "$HUB_ORG"); fi
  harbor run "$@" "${hub_options[@]}" --job-name "$job_name" --launch -y \
    > "$run_dir/harbor.log" 2>&1 || return 1
  local job_id
  job_id="$(hub_job_id_of "$run_dir/harbor.log")" || {
    echo "  no line 'Launched job <id>' in $run_dir/harbor.log" >&2
    return 1
  }
  echo "$job_id" > "$run_dir/hub_job_id" || return 1
  local job_status
  job_status="$(wait_for_hub_job "$job_id" "$run_dir/harbor.log")" || {
    print_hub_download_command "$job_id" "$run_dir"
    return 1
  }
  echo "$job_status" > "$run_dir/hub_job_status" || return 1
  # The Hub names the downloaded job folder, so it goes to a folder of its own.
  harbor hub job download "$job_id" -o "$run_dir/hub-download" >> "$run_dir/harbor.log" 2>&1 || {
    echo "  could not download Hub job $job_id, see $run_dir/harbor.log" >&2
    print_hub_download_command "$job_id" "$run_dir"
    return 1
  }
  local -a downloaded_paths
  shopt -s nullglob
  downloaded_paths=("$run_dir"/hub-download/*)
  shopt -u nullglob
  if [ "${#downloaded_paths[@]}" -ne 1 ] || [ ! -d "${downloaded_paths[0]}" ]; then
    echo "  expected one job folder in $run_dir/hub-download, found ${#downloaded_paths[@]} entries" >&2
    return 1
  fi
  mv "${downloaded_paths[0]}" "$run_dir/harbor" || return 1
  rmdir "$run_dir/hub-download" || true
  [ "$job_status" = completed ]
}

# Print the name of the variable that holds the model provider's credential of the
# given agent on Harbor Hub, or nothing for oracle, which calls no model. Return 1
# for an agent that was not tried on the Hub, so this list is also the one that
# validate_options checks.
hub_secret_variable_of() {
  case "$1" in
    claude-code) echo CLAUDE_CODE_OAUTH_TOKEN ;;
    codex) echo OPENAI_API_KEY ;;
    oracle) ;;
    *) return 1 ;;
  esac
}

# Print to stderr the command that fetches a Hub job by hand, quoted so that it
# can be pasted.
print_hub_download_command() {
  local job_id="$1" run_dir="$2"
  echo "  Fetch it with" >&2
  printf '    harbor hub job download %q -o %q\n' "$job_id" "$run_dir/hub-download" >&2
}

# Print the job id of the line `Launched job <id> (<job name>)` that
# `harbor run --launch` writes, and fail when the log has none.
hub_job_id_of() {
  local job_id
  job_id="$(sed -n 's/.*Launched job \([0-9A-Za-z-]*\).*/\1/p' "$1" | head -n 1)"
  [ -n "$job_id" ] || return 1
  echo "$job_id"
}

# Ask `harbor hub job status --json` every HUB_POLL_SECONDS until its `status`
# is final, and print that status. The answer of harbor goes to the log file when
# the ask fails or gives no status of pending, running, completed, failed and
# canceled. Fail, with the reason on stderr, after
# MAX_FAILED_HUB_STATUS_CALLS_IN_A_ROW failed asks in a row, or at once on an
# answer without a known status.
wait_for_hub_job() {
  local job_id="$1" log_file="$2" status_text job_status failed_status_calls_in_a_row=0
  while true; do
    # Harbor prints its errors on stdout too, and only the JSON on success.
    if ! status_text="$(harbor hub job status --json "$job_id" 2>> "$log_file")"; then
      log_hub_status_answer "$log_file" "$job_id" failed "$status_text"
      failed_status_calls_in_a_row=$((failed_status_calls_in_a_row + 1))
      if [ "$failed_status_calls_in_a_row" -ge "$MAX_FAILED_HUB_STATUS_CALLS_IN_A_ROW" ]; then
        echo "  gave up asking for the status of Hub job $job_id after $failed_status_calls_in_a_row failed asks in a row, see $log_file. The job may still run." >&2
        return 1
      fi
      sleep "$HUB_POLL_SECONDS"
      continue
    fi
    failed_status_calls_in_a_row=0
    job_status="$("${PYTHON[@]}" -c 'import json, sys; print(json.load(sys.stdin).get("status", ""))' <<< "$status_text" 2>/dev/null || true)"
    case "$job_status" in
      pending|running) sleep "$HUB_POLL_SECONDS" ;;
      completed|failed|canceled) echo "$job_status"; return 0 ;;
      *)
        log_hub_status_answer "$log_file" "$job_id" "gave no known status" "$status_text"
        echo "  Hub job $job_id gave no known status, see $log_file" >&2
        return 1
        ;;
    esac
  done
}

# Append an answer of `harbor hub job status` to the log file, under a line with
# the time, the command and what went wrong.
log_hub_status_answer() {
  local log_file="$1" job_id="$2" problem="$3" status_text="$4"
  {
    echo "[$(date +%H:%M:%S)] harbor hub job status --json $job_id $problem:"
    echo "$status_text"
  } >> "$log_file"
}

# The exit status of check_run_summary for a trial that went well but whose
# network records are incomplete.
NETWORK_RECORDS_INCOMPLETE_STATUS=3

# Check run.json of a task with Harbor's exit status, given apart since run.json
# holds it after credential values were replaced, and print what is wrong. The
# status is 1 when the trial failed, i.e. Harbor's exit status was not 0, or run.json shows an
# exception or an unreadable result.json, and NETWORK_RECORDS_INCOMPLETE_STATUS
# when only the network records are incomplete, i.e. a recorder failed, a
# recorder of the recording left no records or no external connection at all
# is on record for an agent with a harness. The rules are run_problems_of of summarize.py.
check_run_summary() {
  "${PYTHON[@]}" -c '
import json, sys

task, run_json_path, harbor_exit_status, netlog_dir, incomplete_status = sys.argv[1:]
sys.path.insert(0, netlog_dir)
from summarize import run_problems_of

with open(run_json_path) as file:
    problems = run_problems_of(json.load(file), harbor_exit_status=int(harbor_exit_status))
reasons = ", ".join(problems.trial_problems + problems.network_record_problems)
if problems.trial_problems:
    sys.exit(f"  failed: {task}: {reasons} ({run_json_path})")
if problems.network_record_problems:
    print(f"  network records incomplete: {task}: {reasons} ({run_json_path})", file=sys.stderr)
    sys.exit(int(incomplete_status))
' "$1" "$2" "$3" "$HERE" "$NETWORK_RECORDS_INCOMPLETE_STATUS"
}

main "$@"
