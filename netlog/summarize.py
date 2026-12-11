"""Reduce one Harbor trial to four files without task text, command text or model output.

    python3 netlog/summarize.py <trial-dir> <out-dir> [--run-option KEY=VALUE]...

| File | One line is | Holds | Leaves out |
|---|---|---|---|
| `run.json` | The trial | Task, trial, the `--run-option` pairs, reward, exception type, times, which recorders left records, which failed, what input could not be read, mitmproxy's lines and flows that joined no connection, counts and hosts of external connections by origin | Exception message, the harness's error text, the trajectory |
| `steps.jsonl` | A step of the trajectory | Step id, time, tool names | Arguments of the tool calls, model text |
| `connections.jsonl` | A connection attempt | Host, port, program name, origin, result, whether the agent allowlist held the host, bytes, the candidate step, and the method, host, first 80 characters of the path, status and size of each request | Command lines, query strings, bodies, mitmproxy's error text |
| `internet_use.tsv` | A group of external connections with the same origin, candidate step, program, host, host source, port and `host_allowed`, made by `internet_use.py` | Counts of connections, results, requests and statuses, bytes, and up to three paths | What `connections.jsonl` leaves out, and the time, protocol and address of each connection |

A URL path can still hold words of a task, e.g. the name of a package the task asked for. Credentials of the model providers are replaced in every file as a last guard.

What differs between harnesses, i.e. the command line of the harness process and the tool arguments that hold a command or a URL, comes from `agent_harnesses.py` by the agent name Harbor gives the trial.
"""

import argparse
import json
import os
import re
import sys
from collections import Counter
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields, is_dataclass, replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import SplitResult, urlsplit

sys.path.insert(0, str(Path(__file__).parent))
from agent_harnesses import (
    Harness,
    HarnessToolArgument,
    UnknownAgentError,
    harness_for,
)
from internet_use import internet_use_rows_from, internet_use_tsv_of
from netrecord import (
    Connection,
    NetworkRecords,
    Origin,
    Recorder,
    Scope,
    merge_network_records,
)

# A pattern that no command line matches, for an agent that starts no harness process, e.g. `oracle`.
NO_PROCESS_PATTERN = re.compile(r"(?!)")
# How much of a URL path is kept. A path names what was fetched, while its end often holds long ids.
URL_PATH_LENGTH = 80
# Characters that separate the words of a shell command.
SHELL_WORD_SEPARATORS = re.compile(r"[\s'\"\\$`|;&<>(){}]+")
# Keys of the model providers that the harnesses of `agent_harnesses.py` run with, by the prefix each provider gives its keys, so that a key is replaced even when the shell that runs this script does not hold it.
PROVIDER_KEY_PATTERNS = {
    "Anthropic": re.compile(r"sk-ant-[A-Za-z0-9_-]+"),
    "OpenAI": re.compile(r"sk-proj-[A-Za-z0-9_-]+"),
    "OpenRouter": re.compile(r"sk-or-v1-[A-Za-z0-9_-]+"),
}
# Names of environment variables whose values are replaced in every file, i.e. names with `API_KEY`, `TOKEN` or `SECRET` as a part between underscores, e.g. `OPENAI_API_KEY`, `AWS_BEARER_TOKEN_BEDROCK` and `AWS_SECRET_ACCESS_KEY`. A bare `KEY` is left out, since a variable such as `FOO_KEY=1` would turn every `1` into the marker.
CREDENTIAL_VARIABLE_PATTERN = re.compile(r"(^|_)(API_KEY|TOKEN|SECRET)(_|$)")


@dataclass(frozen=True)
class TrajectoryStep:
    """A step of the ATIF trajectory with the parts of its tool calls that `candidate_step_for` and `fetch_step_for` compare. Only `step_id`, `ts` and `tools` are written."""

    step_id: int | None
    ts: float | None
    tools: tuple[str | None, ...]
    # The command texts of the calls, from the arguments that `Harness.command_arguments` names, e.g. `Bash.command`.
    commands: tuple[str, ...]
    # The hosts of the URLs of the calls, from the arguments that `Harness.url_arguments` names, e.g. `WebFetch.url`.
    url_hosts: frozenset[str]


@dataclass(frozen=True)
class RequestSummary:
    """A request that mitmproxy read on a connection, part of a `ConnectionSummary`."""

    method: str | None
    host: str | None
    path: str | None
    status: int | None
    resp_bytes: int | None


@dataclass(frozen=True)
class ConnectionSummary:
    """A connection attempt without command lines, one line of the summary's `connections.jsonl`."""

    ts: float
    proto: str
    host: str | None
    host_source: str | None
    dns_name_ambiguous: bool
    dst_ip: str
    dst_port: int | None
    scope: str
    result: str
    # Whether the host is in `agent_network_allowlist` of the run options, see `host_allowed_of`. None where the question does not apply.
    host_allowed: bool | None
    bytes_out: int | None
    bytes_in: int | None
    records: str
    origin: Origin
    # The base name of the program, e.g. `pip`.
    program: str | None
    # The step that probably started the connection, picked by `candidate_step_for` or `fetch_step_for`. A guess. None for `setup` and for `unknown`, which has no program whose start could be compared.
    candidate_step_id: int | None
    # For a tool, whether the program or an ancestor ran with arguments that are all words of the candidate step's command. None when either is missing.
    step_command_match: bool | None
    requests: tuple[RequestSummary, ...]
    proxy_error_kinds: tuple[str, ...]
    proxy_passthrough: bool


@dataclass(frozen=True)
class RunSummary:
    """What a reader needs to use and to trust one trial, written as `run.json`."""

    task: str | None
    trial: str | None
    # Pairs given with `--run-option`, e.g. the run id and the recording.
    run_options: dict[str, str]
    reward: float | None
    exception_type: str | None
    started_at: str | None
    finished_at: str | None
    # Whether `result.json` and the trajectory were read. Without them most fields above are null.
    result_readable: bool
    trajectory_readable: bool
    has_records: dict[str, bool]
    # Lines of `artifacts/netlog/failed`, each a recorder that did not start or stopped. Empty when every recorder ran.
    recorder_failures: tuple[str, ...]
    # mitmproxy's lines that joined no connection, and its flows that no connection claimed, see `NetworkRecords`. None without network records.
    unjoined_proxy_lines: int | None
    unclaimed_proxy_flows: int | None
    missing_files: tuple[str, ...]
    unreadable_lines: dict[str, int]
    external_connections_by_origin: dict[str, int]
    # `host:port` and the number of external connections to it, for each origin.
    external_hosts_by_origin: dict[str, dict[str, int]]


@dataclass(frozen=True)
class RunProblems:
    """Reasons that one trial must not be read as a whole record, kept apart by whether the trial itself went wrong, for `run_tb.sh` to report the run as failed or as one whose network records are incomplete."""

    # Reasons that the trial itself went wrong, e.g. an exception. Its reward is not to be trusted.
    trial_problems: list[str]
    # Reasons that the network records of the trial are incomplete, e.g. a recorder without records. The trial's own result is not affected.
    network_record_problems: list[str]


def main() -> None:
    """Summarize the trial named on the command line and write the four files."""
    parser = argparse.ArgumentParser(
        description="Reduce one Harbor trial to run.json, steps.jsonl, connections.jsonl and internet_use.tsv."
    )
    parser.add_argument("trial_dir", type=Path)
    parser.add_argument("out_dir", type=Path)
    parser.add_argument(
        "--run-option",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="a pair written to run.json under run_options, e.g. recording=proxy, and can be given again",
    )
    arguments = parser.parse_args()
    run_options = run_options_from(arguments.run_option, parser)
    try:
        run, steps, connections = summarize_trial(
            arguments.trial_dir, run_options=run_options
        )
    except UnknownAgentError as error:
        sys.exit(f"summarize.py: {error}")
    write_trial_summary(run, steps, connections, arguments.out_dir)
    print(
        f"{run.task} reward={run.reward} exception={run.exception_type} "
        f"steps={len(steps)} external={sum(run.external_connections_by_origin.values())} "
        f"recorder_failures={len(run.recorder_failures)}"
    )


def run_options_from(
    pairs: list[str], parser: argparse.ArgumentParser
) -> dict[str, str]:
    options: dict[str, str] = {}
    for pair in pairs:
        key, separator, value = pair.partition("=")
        if not separator or not key:
            parser.error(f"--run-option needs KEY=VALUE, got {pair!r}")
        if key in options:
            parser.error(f"--run-option {key} is given twice")
        options[key] = value
    return options


def summarize_trial(
    trial_dir: Path, *, run_options: dict[str, str]
) -> tuple[RunSummary, list[TrajectoryStep], list[ConnectionSummary]]:
    """Read the trial's result, trajectory and network records, and reduce them to the run, its steps and its connections."""
    result = read_json_object(trial_dir / "result.json")
    harness = harness_of(result, read_json_object(trial_dir / "config.json"))
    trajectory = read_json_object(trial_dir / "agent" / "trajectory.json")
    steps = steps_from(trajectory, harness)
    artifacts_dir = trial_dir / "artifacts"
    records = (
        merge_network_records(
            artifacts_dir,
            harness_pattern=harness.process_pattern if harness else NO_PROCESS_PATTERN,
        )
        if (artifacts_dir / "netlog").is_dir()
        else None
    )
    connections = connection_summaries_from(
        records,
        result,
        trajectory,
        steps,
        has_harness=harness is not None,
        agent_allowlist=agent_allowlist_from(run_options),
    )
    run = run_summary_of(
        result,
        trajectory,
        records,
        connections,
        run_options=run_options,
    )
    return run, steps, connections


def write_trial_summary(
    run: RunSummary,
    steps: list[TrajectoryStep],
    connections: list[ConnectionSummary],
    out_dir: Path,
) -> None:
    """Write `run.json`, `steps.jsonl`, `connections.jsonl` and `internet_use.tsv` into `out_dir`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    step_rows = [
        {"step_id": step.step_id, "ts": step.ts, "tools": step.tools} for step in steps
    ]
    (out_dir / "run.json").write_text(
        json.dumps(without_tokens(asdict(run)), indent=1) + "\n"
    )
    (out_dir / "steps.jsonl").write_text(
        "".join(json.dumps(without_tokens(row)) + "\n" for row in step_rows)
    )
    (out_dir / "connections.jsonl").write_text(
        "".join(json.dumps(without_tokens(asdict(c))) + "\n" for c in connections)
    )
    internet_use_rows = internet_use_rows_from(
        connections, steps, has_proxy_record=run.has_records[Recorder.MITMPROXY]
    )
    (out_dir / "internet_use.tsv").write_text(
        internet_use_tsv_of(without_tokens(row) for row in internet_use_rows),
        encoding="utf-8",
    )


def read_json_object(path: Path) -> dict[str, Any] | None:
    """Read a JSON file that holds an object, and give None when it is missing or holds something else."""
    try:
        value = json.loads(path.read_text())
    except OSError, ValueError:
        return None
    return value if isinstance(value, dict) else None


def harness_of(
    result: dict[str, Any] | None, config: dict[str, Any] | None
) -> Harness | None:
    """Give the harness of the trial's agent, None for an agent that starts no harness process, and raise `UnknownAgentError` when no name is found or the name is in neither table of `agent_harnesses.py`.

    The name is `agent_info.name` of `result.json`, else `agent.name` of the trial's `config.json`, which Harbor writes when the trial starts and so is there when `result.json` is not. A value that is not a string counts as missing.
    """
    agent_name = agent_name_from(result, "agent_info") or agent_name_from(
        config, "agent"
    )
    if agent_name is None:
        raise UnknownAgentError("no agent name in result.json or config.json")
    return harness_for(agent_name)


def agent_name_from(document: dict[str, Any] | None, key: str) -> str | None:
    """Give the non-empty string at `<key>.name` of a JSON object, and None when there is none."""
    section = (document or {}).get(key)
    name = section.get("name") if isinstance(section, dict) else None
    return name if isinstance(name, str) and name else None


def steps_from(
    trajectory: dict[str, Any] | None, harness: Harness | None
) -> list[TrajectoryStep]:
    """Read the steps of the ATIF trajectory, keeping of each tool call its name and the command texts and URL hosts in the arguments that the harness names.

    A step or a call that is not an object is skipped, `steps` or `tool_calls` that is not a list counts as empty, and a step id that is not a whole number is left empty, so that an odd trajectory gives fewer steps instead of stopping the summary.
    """
    command_arguments = harness.command_arguments if harness else frozenset()
    url_arguments = harness.url_arguments if harness else frozenset()
    steps: list[TrajectoryStep] = []
    for step in objects_of((trajectory or {}).get("steps")):
        calls = objects_of(step.get("tool_calls"))
        urls = argument_values_of(calls, url_arguments)
        steps.append(
            TrajectoryStep(
                step_id=step_id_of(step.get("step_id")),
                ts=timestamp_of(step.get("timestamp")),
                tools=tuple(call.get("function_name") for call in calls),
                commands=argument_values_of(calls, command_arguments),
                url_hosts=frozenset(
                    host
                    for url in urls
                    if (parts := url_parts_of(url)) and (host := parts.hostname)
                ),
            )
        )
    return steps


def step_id_of(value: Any) -> int | None:
    """Give a step id that is a whole number, and None for any other value, as for a step without an id, so that a list or an object cannot reach the rows that are keyed by it."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def objects_of(value: Any) -> list[dict[str, Any]]:
    """Give the objects of a JSON list, and none for a value that is not a list."""
    return (
        [item for item in value if isinstance(item, dict)]
        if isinstance(value, list)
        else []
    )


def argument_values_of(
    calls: list[dict[str, Any]], tool_arguments: frozenset[HarnessToolArgument]
) -> tuple[str, ...]:
    """Give the non-empty values of the named tool arguments in the calls, in the order of the calls and of the arguments within a call. A call whose `arguments` is not an object, e.g. a JSON text, gives none."""
    return tuple(
        str(value)
        for call in calls
        if isinstance(arguments := call.get("arguments"), dict)
        for name, value in arguments.items()
        if value
        and HarnessToolArgument(str(call.get("function_name")), name) in tool_arguments
    )


def timestamp_of(text: object) -> float | None:
    """Give the seconds since the epoch of an ISO time, reading a time without a zone as UTC, and None for a value that is not such a time.

    Read as local time, such a time would move with the zone of the machine that runs this script, so that one trial would give other numbers on another machine.
    """
    if not text or not isinstance(text, str):
        return None
    try:
        time = datetime.fromisoformat(text)
    except ValueError:
        return None
    return (time if time.tzinfo else time.replace(tzinfo=UTC)).timestamp()


def connection_summaries_from(
    records: NetworkRecords | None,
    result: dict[str, Any] | None,
    trajectory: dict[str, Any] | None,
    steps: list[TrajectoryStep],
    *,
    has_harness: bool,
    agent_allowlist: frozenset[str] | None,
) -> list[ConnectionSummary]:
    if records is None:
        return []
    agent_start = agent_start_of(records, result, trajectory, has_harness=has_harness)
    agent_end = agent_end_of(result, agent_start)
    tool_steps = sorted(
        (step for step in steps if step.ts is not None and step.tools),
        key=lambda step: step.ts or 0.0,
    )
    return [
        connection_summary_of(
            connection,
            agent_start,
            tool_steps,
            agent_end=agent_end,
            agent_allowlist=agent_allowlist,
        )
        for connection in records.connections
    ]


def agent_allowlist_from(run_options: dict[str, str]) -> frozenset[str] | None:
    """Give the lowercased hosts that `run_tb.sh` passed to Harbor for the agent phase, or None when the agent network was not restricted or the run recorded no list.

    Runs made before `run_tb.sh` passed the whole list have only `agent_network_allowed_hosts`, the hosts of the hosts file, to which Harbor added a guess of the model provider's host that it did not record. That key is not the list Harbor applied, so it is not read.
    """
    if run_options.get("agent_network") != "allowlist":
        return None
    allowlist_text = run_options.get("agent_network_allowlist")
    if allowlist_text is None:
        return None
    return frozenset(host.lower() for host in allowlist_text.split(",") if host)


def agent_start_of(
    records: NetworkRecords,
    result: dict[str, Any] | None,
    trajectory: dict[str, Any] | None,
    *,
    has_harness: bool,
) -> float | None:
    """Give when the harness process started, the earliest start in `connlog.jsonl` of a harness process that connected or is an ancestor of a program that connected.

    The ancestors count since `connlog.so` cannot ride in a static harness such as codex, whose start then shows only in the lines of the programs it starts, e.g. `node` for `npm`. Without a harness start on record but with an agent setup in `result.json` and no trajectory, the setup failed, so every connection counts as setup. This holds only for an agent with a harness, since Harbor writes an agent setup for every agent and `oracle` writes no trajectory.
    """
    harness_starts = [
        connection.harness_proc_start
        for connection in records.connections
        if connection.harness_proc_start is not None
    ]
    if harness_starts:
        return min(harness_starts)
    if has_harness and (result or {}).get("agent_setup") and trajectory is None:
        return float("inf")
    return None


def agent_end_of(
    result: dict[str, Any] | None, agent_start: float | None
) -> float | None:
    """Give when the agent phase ended on the clock of the records, or None when `result.json` or the records do not tell.

    Harbor sets the network policy back to the task's own when the agent returns, so a program that is still running then can reach any host. `agent_execution` of `result.json` gives the end on Harbor's clock, which is not the sandbox's. The harness's start in `connlog.jsonl` minus `agent_execution.started_at` holds both the difference of the clocks and the time Harbor takes to start the harness, which cannot be told apart. Only a negative difference is applied, since a positive one would move the end past the time the policy was set back.
    """
    if agent_start is None or agent_start == float("inf"):
        return None
    agent_execution = (result or {}).get("agent_execution") or {}
    started = timestamp_of(agent_execution.get("started_at"))
    finished = timestamp_of(agent_execution.get("finished_at"))
    if started is None or finished is None:
        return None
    return finished + min(agent_start - started, 0.0)


def connection_summary_of(
    connection: Connection,
    agent_start: float | None,
    tool_steps: list[TrajectoryStep],
    *,
    agent_end: float | None,
    agent_allowlist: frozenset[str] | None,
) -> ConnectionSummary:
    origin = summary_origin_of(connection, agent_start)
    step: TrajectoryStep | None = None
    command_match: bool | None = None
    if origin is Origin.HARNESS:
        step = fetch_step_for(connection.ts, connection.host, tool_steps)
    elif origin in (Origin.TOOL, Origin.OTHER):
        step = candidate_step_for(connection.proc_start or connection.ts, tool_steps)
        command_match = step_command_match_of(step, connection) if step else None
    return ConnectionSummary(
        ts=connection.ts,
        proto=connection.proto,
        host=connection.host,
        host_source=connection.host_source,
        dns_name_ambiguous=connection.dns_name_ambiguous,
        dst_ip=connection.dst_ip,
        dst_port=connection.dst_port,
        scope=connection.scope,
        result=connection.result,
        host_allowed=host_allowed_of(connection, origin, agent_end, agent_allowlist),
        bytes_out=connection.bytes_out,
        bytes_in=connection.bytes_in,
        records=connection.records,
        origin=origin,
        program=os.path.basename(connection.exe) if connection.exe else None,
        candidate_step_id=step.step_id if step else None,
        step_command_match=command_match,
        requests=tuple(
            request_summary_of(
                request.method,
                without_tokens(request.url),
                request.status,
                request.resp_bytes,
            )
            for request in connection.requests
        ),
        proxy_error_kinds=connection.proxy_error_kinds,
        proxy_passthrough=connection.proxy_passthrough,
    )


def host_allowed_of(
    connection: Connection,
    origin: Origin,
    agent_end: float | None,
    agent_allowlist: frozenset[str] | None,
) -> bool | None:
    """Tell whether an external connection of the agent phase went to a host of the agent allowlist, comparing names without case.

    The answer is None when the run has no allowlist, see `agent_allowlist_from`, for a loopback or task-internal connection, which the allowlist does not cover, for a connection of `Origin.SETUP` and for one that began after the agent phase, since the allowlist holds only while the agent runs. It is None for every connection when the agent phase is not on record, see `agent_end_of`, e.g. for `oracle`, whose harness start is unknown. A connection without a host name is not on a list of names, so the answer is False.
    """
    if (
        agent_allowlist is None
        or agent_end is None
        or connection.scope != Scope.EXTERNAL
        or origin is Origin.SETUP
        or connection.ts > agent_end
    ):
        return None
    return connection.host is not None and connection.host.lower() in agent_allowlist


def summary_origin_of(connection: Connection, agent_start: float | None) -> Origin:
    """Give `Origin.SETUP` to a connection of a program that started before the harness did, which no step can own.

    Both start times come from `connlog.jsonl`, since the installer of the harness runs within a second of the time Harbor gives for the agent's start, and Harbor's clock is not the sandbox's.
    """
    started = connection.proc_start or connection.ts
    if agent_start is not None and started < agent_start:
        return Origin.SETUP
    return connection.origin


def candidate_step_for(
    time: float, tool_steps: list[TrajectoryStep]
) -> TrajectoryStep | None:
    """Give the last step with a tool call at or before `time`, the step that probably started a program begun then.

    A heuristic. A program that a background job or an earlier step started later gets the wrong step, which `step_command_match_of` can show.
    """
    candidate = None
    for step in tool_steps:
        if step.ts is None or step.ts > time:
            break
        candidate = step
    return candidate


def step_command_match_of(step: TrajectoryStep, connection: Connection) -> bool | None:
    """Tell whether the program or one of its ancestors ran with arguments that are all words of the step's command.

    The harness runs a command through a shell, so the program that connects is the command itself, e.g. `pip download x`, or one that it started, e.g. the `python` that `pip` runs. Words are compared by their last path part, since the shell finds `pip` at `/usr/local/bin/pip`. A command line without arguments shows nothing and is skipped. The `input` of codex's `exec` is code that calls commands, not a shell text, and is split into words the same way.
    """
    if not step.commands or connection.argv is None:
        return None
    command_words = {
        word_name_of(word)
        for command in step.commands
        for word in SHELL_WORD_SEPARATORS.split(command)
        if word
    }
    command_lines = [connection.argv, *(connection.ancestor_argvs or ())]
    for command_line in command_lines:
        arguments = [w for w in SHELL_WORD_SEPARATORS.split(command_line) if w][1:]
        if arguments and all(word_name_of(a) in command_words for a in arguments):
            return True
    return False


def word_name_of(word: str) -> str:
    return PurePosixPath(word).name or word


def fetch_step_for(
    time: float, host: str | None, tool_steps: list[TrajectoryStep]
) -> TrajectoryStep | None:
    """Give the last step at or before `time` with a tool call on a URL of this host.

    The harness itself sends what its fetch tool asks for, e.g. `WebFetch`, so the parent chain cannot tie that connection to a step.
    """
    candidate = None
    for step in tool_steps:
        if step.ts is None or step.ts > time:
            break
        if host and host in step.url_hosts:
            candidate = step
    return candidate


def request_summary_of(
    method: str | None, url: str | None, status: int | None, resp_bytes: int | None
) -> RequestSummary:
    parts = url_parts_of(url) if url else None
    return RequestSummary(
        method=method,
        host=parts.hostname if parts else None,
        path=parts.path[:URL_PATH_LENGTH] if parts else None,
        status=status,
        resp_bytes=resp_bytes,
    )


def url_parts_of(url: str) -> SplitResult | None:
    """Split a URL into its parts, and give None when it cannot be read, e.g. with an unclosed `[` in its host."""
    try:
        return urlsplit(url)
    except ValueError:
        return None


def run_summary_of(
    result: dict[str, Any] | None,
    trajectory: dict[str, Any] | None,
    records: NetworkRecords | None,
    connections: list[ConnectionSummary],
    *,
    run_options: dict[str, str],
) -> RunSummary:
    known = result or {}
    external = [c for c in connections if c.scope == "external"]
    return RunSummary(
        task=known.get("task_name"),
        trial=known.get("trial_name"),
        run_options=run_options,
        reward=((known.get("verifier_result") or {}).get("rewards") or {}).get(
            "reward"
        ),
        exception_type=(known.get("exception_info") or {}).get("exception_type"),
        started_at=known.get("started_at"),
        finished_at=known.get("finished_at"),
        result_readable=result is not None,
        trajectory_readable=trajectory is not None,
        has_records={
            recorder: records is not None and recorder in records.recorders_with_records
            for recorder in Recorder
        },
        recorder_failures=records.recorder_failures if records else (),
        unjoined_proxy_lines=records.unjoined_proxy_lines if records else None,
        unclaimed_proxy_flows=records.unclaimed_proxy_flows if records else None,
        missing_files=records.unread_input.missing_files if records else (),
        unreadable_lines=dict(records.unread_input.unreadable_lines) if records else {},
        external_connections_by_origin={
            origin: sum(1 for c in external if c.origin == origin) for origin in Origin
        },
        external_hosts_by_origin={
            origin: hosts_of([c for c in external if c.origin == origin])
            for origin in Origin
        },
    )


def hosts_of(connections: list[ConnectionSummary]) -> dict[str, int]:
    return dict(
        Counter(f"{c.host or c.dst_ip}:{c.dst_port}" for c in connections).most_common()
    )


def without_tokens(value: Any) -> Any:
    """Replace, in every string of a value made of dataclasses, dicts, lists and tuples, the value of each environment variable that `CREDENTIAL_VARIABLE_PATTERN` names and each key that `PROVIDER_KEY_PATTERNS` finds with `[token]`.

    It runs on the rows as they are written, and also on a request's URL before its path is cut to `URL_PATH_LENGTH` characters, since a key cut in two would no longer equal the value. Any model provider can be used, so the variables are found by name rather than listed. A placeholder value such as `dummy` is then replaced wherever that word occurs in a string, which errs on the safe side. Numbers, booleans and keys stay as they are, so a variable set to `1` cannot break a number such as a reward. A dataclass such as `InternetUseRow` keeps its type, so it is written after its strings are replaced, and its counts stay numbers until then.
    """
    if is_dataclass(value) and not isinstance(value, type):
        return replace(
            value,
            **{
                field.name: without_tokens(getattr(value, field.name))
                for field in fields(value)
            },
        )
    if isinstance(value, dict):
        return {key: without_tokens(item) for key, item in value.items()}
    if isinstance(value, list):
        return [without_tokens(item) for item in value]
    if isinstance(value, tuple):
        return tuple(without_tokens(item) for item in value)
    if not isinstance(value, str):
        return value
    for credential in credential_values_of(os.environ):
        value = value.replace(credential, "[token]")
    for pattern in PROVIDER_KEY_PATTERNS.values():
        value = pattern.sub("[token]", value)
    return value


def credential_values_of(environment: Mapping[str, str]) -> list[str]:
    """Give the non-empty values of the variables that `CREDENTIAL_VARIABLE_PATTERN` names, without surrounding white space and longest first, so that a value inside a longer one does not leave the rest of the longer one."""
    values = {
        value.strip()
        for name, value in environment.items()
        if CREDENTIAL_VARIABLE_PATTERN.search(name) and value.strip()
    }
    return sorted(values, key=len, reverse=True)


def run_problems_of(run: Mapping[str, Any], *, harbor_exit_status: int) -> RunProblems:
    """Give the reasons that a trial must not be read as a whole record, from its `run.json` and Harbor's exit status, for `run_tb.sh` to report the run on.

    The exit status comes from the caller rather than from `run_options` of `run.json`, since `without_tokens` may have replaced the value there, e.g. `0` when a credential variable of the caller is set to `0`. A problem of the trial is an exit status of Harbor other than 0, an exception or an unreadable `result.json`. A problem of the network records is a failed recorder, a recorder of the run's `recording` that left no records, or, for an agent with a harness, no external connection at all on record. Connections of every origin count, since a static harness such as codex shows its own connections as `unknown` rather than `harness`. `zeek/entrypoint.sh` creates the folders and files of Zeek and `connlog.so` when it starts, so they exist even when nothing was recorded, while a harness reaches its model provider in every setting. mitmproxy creates `requests.jsonl` with its first line, so an `oracle` run, which may send no request through it, passes without that file. A missing file of another recorder alone is no reason, since e.g. Zeek writes no `conn.log` for an interface without traffic.
    """
    run_options = run["run_options"]
    trial_problems: list[str] = []
    if harbor_exit_status != 0:
        trial_problems.append(f"harbor exit status {harbor_exit_status}")
    if run["exception_type"]:
        trial_problems.append("exception " + run["exception_type"])
    if not run["result_readable"]:
        trial_problems.append("result.json unreadable")
    network_record_problems: list[str] = []
    if run["recorder_failures"]:
        network_record_problems.append(
            "recorder failures: " + "; ".join(run["recorder_failures"])
        )
    recording = run_options.get("recording")
    expected_recorders = {
        "netlog": [Recorder.ZEEK, Recorder.CONNLOG],
        "proxy": [Recorder.ZEEK, Recorder.CONNLOG, Recorder.MITMPROXY],
    }.get(recording, [])
    is_quiet_oracle_proxy = (
        run_options.get("agent") == "oracle"
        and "mitm/requests.jsonl" in run["missing_files"]
    )
    for recorder in expected_recorders:
        if recorder is Recorder.MITMPROXY and is_quiet_oracle_proxy:
            continue
        if not run["has_records"][recorder]:
            network_record_problems.append(f"no records of {recorder}")
    if (
        expected_recorders
        and run_options.get("agent") != "oracle"
        and not sum(run["external_connections_by_origin"].values())
    ):
        network_record_problems.append("no connection to an external address on record")
    return RunProblems(trial_problems, network_record_problems)


if __name__ == "__main__":
    main()
