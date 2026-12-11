"""Test `netlog/summarize.py` on made-up trial folders, most of them of Claude Code."""

import json
import time
from pathlib import Path
from typing import Any

import pytest
from netlog_modules import netlog_module

summarize = netlog_module("summarize")
UnknownAgentError = netlog_module("agent_harnesses").UnknownAgentError

CONTAINER_IP = "172.17.0.2"
HARNESS_ARGV = "claude --print"
HARNESS_START = 100.0
# Made-up external destinations, one per sender in `write_trial`.
SETUP_IP, HARNESS_IP, TOOL_IP, OTHER_IP, UNKNOWN_IP = (
    f"93.184.216.{n}" for n in range(1, 6)
)


def conn_line(uid: str, ts: float, src_port: int, dst_ip: str) -> dict[str, Any]:
    return {
        "ts": ts,
        "uid": uid,
        "id.orig_h": CONTAINER_IP,
        "id.orig_p": src_port,
        "id.resp_h": dst_ip,
        "id.resp_p": 443,
        "proto": "tcp",
        "conn_state": "SF",
        "duration": 1.0,
    }


def connect_line(
    ts: float,
    src_port: int,
    dst_ip: str,
    *,
    pid: int,
    argv: str,
    ancestors: list[tuple[int, str]],
    proc_start: float,
) -> dict[str, Any]:
    return {
        "ts": ts,
        "pid": pid,
        "sid": None,
        "ev": "connect",
        "proto": "tcp",
        "dst_ip": dst_ip,
        "dst_port": 443,
        "src_port": src_port,
        "host": "",
        "rc": -1,
        "errno": 115,
        "proc_start": proc_start,
        "exe": "/usr/bin/" + argv.split()[0],
        "argv": argv,
        "anc": [{"pid": p, "argv": a} for p, a in ancestors],
    }


def write_json_lines(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


def tool_call(function_name: str, **arguments: str) -> dict[str, Any]:
    return {"function_name": function_name, "arguments": arguments}


def write_trial(trial_dir: Path) -> Path:
    """Write a made-up trial with one external connection from each sender, i.e. setup, harness, tool, other and one without a program on record."""
    result = {
        "agent_info": {"name": "claude-code"},
        "task_name": "task-a",
        "trial_name": "task-a__1",
        "verifier_result": {"rewards": {"reward": 1.0}},
        "exception_info": {
            "exception_type": "AgentTimeoutError",
            "exception_message": "secret words of the task",
        },
        "started_at": "2026-12-08T10:00:00",
    }
    (trial_dir / "agent").mkdir(parents=True)
    (trial_dir / "result.json").write_text(json.dumps(result))
    steps = [
        {
            "step_id": 1,
            "timestamp": "2026-12-08T10:00:00+00:00",
            "message": "task text",
        },
        {
            "step_id": 2,
            "timestamp": "2026-12-08T10:00:01+00:00",
            "tool_calls": [
                {
                    "function_name": "Bash",
                    "arguments": {"command": "curl -s https://example.org/x"},
                }
            ],
        },
    ]
    (trial_dir / "agent" / "trajectory.json").write_text(json.dumps({"steps": steps}))
    after_step = summarize.timestamp_of("2026-12-08T10:00:02+00:00")
    harness = (10, HARNESS_ARGV)
    senders = [
        (SETUP_IP, 41000, 5, "apt-get update", [(1, "init")], HARNESS_START - 50),
        (HARNESS_IP, 41001, 10, HARNESS_ARGV, [(1, "init")], HARNESS_START),
        (TOOL_IP, 41002, 20, "curl -s https://example.org/x", [harness], after_step),
        (OTHER_IP, 41003, 30, "cron", [(1, "init")], after_step),
    ]
    flows = [
        conn_line(f"C{n}", after_step + n, port, ip)
        for n, (ip, port, *_) in enumerate(senders)
    ]
    flows.append(conn_line("C9", after_step + 9, 41009, UNKNOWN_IP))
    calls = [
        connect_line(
            after_step + n,
            port,
            ip,
            pid=pid,
            argv=argv,
            ancestors=ancestors,
            proc_start=start,
        )
        for n, (ip, port, pid, argv, ancestors, start) in enumerate(senders)
    ]
    netlog_dir = trial_dir / "artifacts" / "netlog"
    write_json_lines(netlog_dir / "zeek" / "eth0" / "conn.log", flows)
    write_json_lines(netlog_dir / "connlog.jsonl", calls)
    return trial_dir


def connection_of(connections: list[Any], dst_ip: str) -> Any:
    return next(c for c in connections if c.dst_ip == dst_ip)


def tool_step(step_id: int, ts: float, url_hosts: frozenset[str]) -> Any:
    return summarize.TrajectoryStep(
        step_id=step_id, ts=ts, tools=("WebFetch",), commands=(), url_hosts=url_hosts
    )


def test_each_origin_has_its_own_host_list_with_tool_other_and_unknown_apart(
    tmp_path: Path,
):
    run, _, _ = summarize.summarize_trial(write_trial(tmp_path), run_options={})

    hosts = run.external_hosts_by_origin
    assert hosts == {
        "setup": {f"{SETUP_IP}:443": 1},
        "harness": {f"{HARNESS_IP}:443": 1},
        "tool": {f"{TOOL_IP}:443": 1},
        "other": {f"{OTHER_IP}:443": 1},
        "unknown": {f"{UNKNOWN_IP}:443": 1},
    }


def test_external_counts_leave_out_other_scopes_and_hosts_carry_the_host_name(
    tmp_path: Path,
):
    """A private address, e.g. another container of the task, is not the internet, and a host found in `dns.log` names the external host list."""
    trial_dir = write_trial(tmp_path)
    zeek_dir = trial_dir / "artifacts" / "netlog" / "zeek" / "eth0"
    flows = [
        json.loads(line) for line in (zeek_dir / "conn.log").read_text().splitlines()
    ]
    flows.append(conn_line("C8", flows[-1]["ts"], 41008, "10.0.0.5"))
    write_json_lines(zeek_dir / "conn.log", flows)
    lookup = {
        "ts": 1.0,
        "id.orig_p": 33000,
        "trans_id": 1,
        "query": "tool.example",
        "answers": [TOOL_IP],
    }
    write_json_lines(zeek_dir / "dns.log", [lookup])

    run, _, connections = summarize.summarize_trial(trial_dir, run_options={})

    assert connection_of(connections, "10.0.0.5").scope == "task-internal"
    assert run.external_connections_by_origin["unknown"] == 1
    assert run.external_hosts_by_origin["tool"] == {"tool.example:443": 1}


def test_a_connection_summary_keeps_bytes_out_and_bytes_in_apart(tmp_path: Path):
    trial_dir = write_trial(tmp_path)
    conn_log = trial_dir / "artifacts" / "netlog" / "zeek" / "eth0" / "conn.log"
    flows = [json.loads(line) for line in conn_log.read_text().splitlines()]
    write_json_lines(
        conn_log, [flow | {"orig_bytes": 100, "resp_bytes": 900} for flow in flows]
    )

    _, _, connections = summarize.summarize_trial(trial_dir, run_options={})

    tool = connection_of(connections, TOOL_IP)
    assert (tool.bytes_out, tool.bytes_in) == (100, 900)


def test_a_tool_connection_gets_the_step_before_its_program_started_as_a_candidate(
    tmp_path: Path,
):
    _, _, connections = summarize.summarize_trial(write_trial(tmp_path), run_options={})

    tool = connection_of(connections, TOOL_IP)
    assert (tool.candidate_step_id, tool.step_command_match) == (2, True)
    assert connection_of(connections, SETUP_IP).candidate_step_id is None


def test_the_candidate_step_is_the_last_step_with_a_tool_call_before_the_program_started(
    tmp_path: Path,
):
    """The tool's program starts at 10:00:02 and connects at 10:00:04, see `write_trial`."""
    trial_dir = write_trial(tmp_path)
    bash_call = tool_call("Bash", command="curl -s https://example.org/x")
    steps = [
        {
            "step_id": 1,
            "timestamp": "2026-12-08T10:00:00.500+00:00",
            "tool_calls": [bash_call],
        },
        {
            "step_id": 2,
            "timestamp": "2026-12-08T10:00:01+00:00",
            "tool_calls": [bash_call],
        },
        {"step_id": 3, "timestamp": "2026-12-08T10:00:01.500+00:00", "message": "text"},
        {
            "step_id": 4,
            "timestamp": "2026-12-08T10:00:03+00:00",
            "tool_calls": [bash_call],
        },
    ]
    (trial_dir / "agent" / "trajectory.json").write_text(json.dumps({"steps": steps}))

    _, _, connections = summarize.summarize_trial(trial_dir, run_options={})

    assert connection_of(connections, TOOL_IP).candidate_step_id == 2


def test_a_connection_without_a_program_on_record_gets_no_candidate_step(
    tmp_path: Path,
):
    """Without a program there is no start to compare, and the time of the connection alone would give it the last step of any tool call."""
    _, _, connections = summarize.summarize_trial(write_trial(tmp_path), run_options={})

    unknown = connection_of(connections, UNKNOWN_IP)
    assert (unknown.origin, unknown.candidate_step_id, unknown.step_command_match) == (
        "unknown",
        None,
        None,
    )


def test_a_harness_connection_gets_the_last_earlier_step_that_fetched_its_host():
    """The harness itself sends what `WebFetch` asks for, so the step is found by the host of its URL, not by the last step before."""
    steps = [
        tool_step(1, 10.0, frozenset({"example.org"})),
        tool_step(2, 20.0, frozenset({"other.example"})),
        tool_step(3, 40.0, frozenset({"example.org"})),
    ]

    assert summarize.fetch_step_for(30.0, "example.org", steps) is steps[0]
    assert summarize.fetch_step_for(30.0, None, steps) is None


def test_every_connection_counts_as_setup_when_the_agent_setup_failed(tmp_path: Path):
    """Without a harness connection and without a trajectory, but with an agent setup in `result.json`, the harness never started."""
    trial_dir = write_trial(tmp_path)
    (trial_dir / "agent" / "trajectory.json").unlink()
    result = json.loads((trial_dir / "result.json").read_text())
    (trial_dir / "result.json").write_text(
        json.dumps(result | {"agent_setup": {"started_at": "2026-12-08T10:00:00"}})
    )
    calls = [
        json.loads(line)
        for line in (trial_dir / "artifacts" / "netlog" / "connlog.jsonl")
        .read_text()
        .splitlines()
    ]
    write_json_lines(
        trial_dir / "artifacts" / "netlog" / "connlog.jsonl",
        [call for call in calls if call["argv"] != HARNESS_ARGV],
    )

    run, _, _ = summarize.summarize_trial(trial_dir, run_options={})

    assert run.external_connections_by_origin == {
        "setup": 5,
        "harness": 0,
        "tool": 0,
        "other": 0,
        "unknown": 0,
    }


STATIC_HARNESS_CASES = [
    (
        "an ancestor start on record",
        HARNESS_START,
        {"setup": 1, "harness": 0, "tool": 1, "other": 1, "unknown": 2},
    ),
    (
        "a line of older connlog.so without ancestor starts",
        None,
        {"setup": 0, "harness": 0, "tool": 1, "other": 2, "unknown": 2},
    ),
]


@pytest.mark.parametrize(
    ("case", "harness_ancestor_start", "expected"),
    STATIC_HARNESS_CASES,
    ids=[case[0] for case in STATIC_HARNESS_CASES],
)
def test_a_harness_without_its_own_lines_starts_the_agent_at_its_start_as_an_ancestor(
    tmp_path: Path,
    case: str,
    harness_ancestor_start: float | None,
    expected: dict[str, int],
):
    """`connlog.so` cannot ride in a static harness such as codex, so its own connection has no program and its start shows only in the chain of a tool."""
    trial_dir = write_trial(tmp_path)
    connlog_path = trial_dir / "artifacts" / "netlog" / "connlog.jsonl"
    calls = [json.loads(line) for line in connlog_path.read_text().splitlines()]
    calls = [call for call in calls if call["argv"] != HARNESS_ARGV]
    if harness_ancestor_start is not None:
        for call in calls:
            for ancestor in call["anc"]:
                if ancestor["argv"] == HARNESS_ARGV:
                    ancestor["proc_start"] = harness_ancestor_start
    write_json_lines(connlog_path, calls)

    run, _, _ = summarize.summarize_trial(trial_dir, run_options={})

    assert run.external_connections_by_origin == expected


def test_an_oracle_trial_without_a_trajectory_keeps_its_connections_out_of_setup(
    tmp_path: Path,
):
    """Harbor writes an agent setup for every agent and `oracle` writes no trajectory, which for an agent with a harness would mean that its setup failed."""
    trial_dir = write_trial(tmp_path)
    (trial_dir / "agent" / "trajectory.json").unlink()
    result = json.loads((trial_dir / "result.json").read_text())
    (trial_dir / "result.json").write_text(
        json.dumps(
            result
            | {
                "agent_info": {"name": "oracle"},
                "agent_setup": {"started_at": "2026-12-08T10:00:00"},
            }
        )
    )

    run, _, _ = summarize.summarize_trial(trial_dir, run_options={})

    assert run.external_connections_by_origin == {
        "setup": 0,
        "harness": 0,
        "tool": 0,
        "other": 4,
        "unknown": 1,
    }


def test_a_request_keeps_its_host_and_the_first_80_characters_of_its_path_only():
    url = "https://example.org/" + "a" * 100 + "?q=words"

    request = summarize.request_summary_of("GET", url, 200, 10)

    assert (request.host, request.path) == ("example.org", "/" + "a" * 79)


def test_a_request_with_a_short_path_leaves_out_its_query_string():
    request = summarize.request_summary_of(
        "GET", "https://example.org/a?q=words", 200, 10
    )

    assert request.path == "/a"


STEP_COMMAND_MATCH_CASES = [
    (
        "own arguments are words of the command",
        "curl -s https://example.org/x",
        "curl -s https://example.org/x",
        (),
        True,
    ),
    (
        "an ancestor's arguments are words of the command",
        "pip download pkg",
        "python3 -m x",
        ("/usr/local/bin/pip download pkg",),
        True,
    ),
    (
        "the shell found the program by its path",
        "curl -s https://example.org/x",
        "/usr/bin/python3 /usr/local/bin/curl -s https://example.org/x",
        (),
        True,
    ),
    (
        "a program from another command",
        "pip download pkg",
        "curl -s https://example.org/x",
        ("bash",),
        False,
    ),
    (
        "only some arguments are words of the command",
        "pip download pkg",
        "pip download other-pkg",
        (),
        False,
    ),
    # `-s` is a part of `-silent`, which a match by substring took for a match.
    (
        "a short argument inside a longer word",
        "curl -silent https://example.org/x",
        "curl -s",
        (),
        False,
    ),
]


@pytest.mark.parametrize(
    ("case", "command", "argv", "ancestor_argvs", "expected"),
    STEP_COMMAND_MATCH_CASES,
    ids=[case[0] for case in STEP_COMMAND_MATCH_CASES],
)
def test_step_command_match_compares_whole_words_of_the_command(
    case: str, command: str, argv: str, ancestor_argvs: tuple[str, ...], expected: bool
):
    step = summarize.TrajectoryStep(
        step_id=2, ts=0.0, tools=("Bash",), commands=(command,), url_hosts=frozenset()
    )
    connection = type(
        "Connection", (), {"argv": argv, "ancestor_argvs": ancestor_argvs}
    )()

    assert summarize.step_command_match_of(step, connection) is expected


def test_step_command_match_is_unknown_for_a_step_without_a_command():
    step = summarize.TrajectoryStep(
        step_id=2, ts=0.0, tools=("WebFetch",), commands=(), url_hosts=frozenset()
    )
    connection = type("Connection", (), {"argv": "curl x", "ancestor_argvs": ()})()

    assert summarize.step_command_match_of(step, connection) is None


def test_run_json_records_options_and_recorders_and_leaves_out_free_text(
    tmp_path: Path,
):
    trial_dir = write_trial(tmp_path / "trial")
    out_dir = tmp_path / "netlog-summary"

    summary = summarize.summarize_trial(
        trial_dir, run_options={"recording": "netlog", "run_id": "r1"}
    )
    summarize.write_trial_summary(*summary, out_dir)

    run = json.loads((out_dir / "run.json").read_text())
    assert run["run_options"] == {"recording": "netlog", "run_id": "r1"}
    assert (run["exception_type"], run["reward"]) == ("AgentTimeoutError", 1.0)
    assert run["has_records"] == {"zeek": True, "connlog": True, "mitmproxy": False}
    assert (run["missing_files"], run["unreadable_lines"]) == ([], {})
    assert run["recorder_failures"] == []
    assert (run["unjoined_proxy_lines"], run["unclaimed_proxy_flows"]) == (0, 0)
    written = "".join(path.read_text() for path in out_dir.iterdir())
    assert "secret words of the task" not in written
    assert "task text" not in written and "curl -s" not in written


def test_run_json_names_a_recorder_that_failed(tmp_path: Path):
    trial_dir = write_trial(tmp_path / "trial")
    failure = "2026-12-09T10:00:00Z copy of connlog.jsonl exited with status 1"
    (trial_dir / "artifacts" / "netlog" / "failed").write_text(failure + "\n")
    out_dir = tmp_path / "netlog-summary"

    summarize.write_trial_summary(
        *summarize.summarize_trial(trial_dir, run_options={}), out_dir
    )

    run = json.loads((out_dir / "run.json").read_text())
    assert run["recorder_failures"] == [failure]


def run_json_of(
    recording: str,
    has_records: dict[str, bool],
    *,
    agent: str = "claude-code",
    missing_files: list[str] | None = None,
    harness_connections: int = 1,
    connections_of_other_origins: dict[str, int] | None = None,
    exception_type: str | None = None,
    result_readable: bool = True,
    recorder_failures: list[str] | None = None,
) -> dict[str, Any]:
    """Give the parts of a `run.json` that `run_problems_of` reads, of a run without an exception unless one is given."""
    return {
        "run_options": {
            "recording": recording,
            "agent": agent,
            # As `without_tokens` writes it when a credential variable of the caller is set to `0`.
            "harbor_exit_status": "[token]",
        },
        "exception_type": exception_type,
        "result_readable": result_readable,
        "recorder_failures": recorder_failures or [],
        "has_records": has_records,
        "missing_files": missing_files or [],
        "external_connections_by_origin": {
            "setup": 0,
            "harness": harness_connections,
            "tool": 0,
            "other": 0,
            "unknown": 0,
            **(connections_of_other_origins or {}),
        },
    }


NO_RECORDS = {"zeek": False, "connlog": False, "mitmproxy": False}
ZEEK_AND_CONNLOG_RECORDS = {"zeek": True, "connlog": True, "mitmproxy": False}
RUN_PROBLEM_CASES = [
    (
        "netlog without records",
        run_json_of("netlog", NO_RECORDS),
        ["no records of zeek", "no records of connlog"],
    ),
    ("plain without records", run_json_of("plain", NO_RECORDS), []),
    (
        "netlog with an interface without traffic",
        run_json_of(
            "netlog",
            ZEEK_AND_CONNLOG_RECORDS,
            missing_files=["zeek/eth0/conn.log"],
        ),
        [],
    ),
    (
        "proxy without mitmproxy records",
        run_json_of("proxy", ZEEK_AND_CONNLOG_RECORDS),
        ["no records of mitmproxy"],
    ),
    (
        "proxy of oracle without a request",
        run_json_of(
            "proxy",
            ZEEK_AND_CONNLOG_RECORDS,
            agent="oracle",
            missing_files=["mitm/requests.jsonl"],
        ),
        [],
    ),
    (
        "proxy of oracle without mitmproxy records or a missing requests file",
        run_json_of("proxy", ZEEK_AND_CONNLOG_RECORDS, agent="oracle"),
        ["no records of mitmproxy"],
    ),
    (
        "proxy of a harness without mitmproxy records and a missing requests file",
        run_json_of(
            "proxy", ZEEK_AND_CONNLOG_RECORDS, missing_files=["mitm/requests.jsonl"]
        ),
        ["no records of mitmproxy"],
    ),
    (
        "netlog of a harness without an external connection",
        run_json_of("netlog", ZEEK_AND_CONNLOG_RECORDS, harness_connections=0),
        ["no connection to an external address on record"],
    ),
    (
        "netlog of oracle without an external connection",
        run_json_of(
            "netlog", ZEEK_AND_CONNLOG_RECORDS, agent="oracle", harness_connections=0
        ),
        [],
    ),
    (
        "netlog of codex with only connections of other programs",
        run_json_of(
            "netlog",
            ZEEK_AND_CONNLOG_RECORDS,
            agent="codex",
            harness_connections=0,
            connections_of_other_origins={"other": 2},
        ),
        [],
    ),
    (
        "netlog of codex with only connections of setup",
        run_json_of(
            "netlog",
            ZEEK_AND_CONNLOG_RECORDS,
            agent="codex",
            harness_connections=0,
            connections_of_other_origins={"setup": 1},
        ),
        [],
    ),
    (
        "netlog of codex without an external connection",
        run_json_of(
            "netlog", ZEEK_AND_CONNLOG_RECORDS, agent="codex", harness_connections=0
        ),
        ["no connection to an external address on record"],
    ),
    (
        "netlog of mini-swe-agent without an external connection",
        run_json_of(
            "netlog",
            ZEEK_AND_CONNLOG_RECORDS,
            agent="mini-swe-agent",
            harness_connections=0,
        ),
        ["no connection to an external address on record"],
    ),
    (
        "proxy with records of mitmproxy alone",
        run_json_of("proxy", {"zeek": False, "connlog": False, "mitmproxy": True}),
        ["no records of zeek", "no records of connlog"],
    ),
    (
        "plain of a harness without an external connection",
        run_json_of("plain", NO_RECORDS, harness_connections=0),
        [],
    ),
]


TRIAL_PROBLEM_CASES = [
    pytest.param(
        run_json_of("netlog", ZEEK_AND_CONNLOG_RECORDS),
        0,
        summarize.RunProblems([], []),
        id="harbor exit status 0 stored as a replaced credential",
    ),
    pytest.param(
        run_json_of("netlog", ZEEK_AND_CONNLOG_RECORDS),
        1,
        summarize.RunProblems(["harbor exit status 1"], []),
        id="harbor exit status 1 with records",
    ),
    pytest.param(
        run_json_of("netlog", ZEEK_AND_CONNLOG_RECORDS),
        2,
        summarize.RunProblems(["harbor exit status 2"], []),
        id="harbor exit status 2",
    ),
    pytest.param(
        run_json_of("netlog", ZEEK_AND_CONNLOG_RECORDS),
        130,
        summarize.RunProblems(["harbor exit status 130"], []),
        id="harbor exit status 130",
    ),
    pytest.param(
        run_json_of("netlog", ZEEK_AND_CONNLOG_RECORDS, result_readable=False),
        0,
        summarize.RunProblems(["result.json unreadable"], []),
        id="an unreadable result.json",
    ),
    pytest.param(
        run_json_of(
            "netlog", ZEEK_AND_CONNLOG_RECORDS, exception_type="AgentTimeoutError"
        ),
        0,
        summarize.RunProblems(["exception AgentTimeoutError"], []),
        id="an exception with records",
    ),
    pytest.param(
        run_json_of(
            "netlog",
            {"zeek": True, "connlog": False, "mitmproxy": False},
            exception_type="AgentTimeoutError",
            recorder_failures=["connlog.so stopped"],
        ),
        0,
        summarize.RunProblems(
            ["exception AgentTimeoutError"],
            ["recorder failures: connlog.so stopped", "no records of connlog"],
        ),
        id="an exception and incomplete records",
    ),
]


@pytest.mark.parametrize(
    ("run", "expected"),
    [case[1:] for case in RUN_PROBLEM_CASES],
    ids=[case[0] for case in RUN_PROBLEM_CASES],
)
def test_network_records_are_incomplete_without_records_of_a_recorder_or_any_external_connection(
    run: dict[str, Any], expected: list[str]
):
    assert summarize.run_problems_of(
        run, harbor_exit_status=0
    ) == summarize.RunProblems([], expected)


@pytest.mark.parametrize(("run", "harbor_exit_status", "expected"), TRIAL_PROBLEM_CASES)
def test_problems_of_the_trial_are_kept_apart_from_those_of_its_network_records(
    run: dict[str, Any], harbor_exit_status: int, expected: Any
):
    assert (
        summarize.run_problems_of(run, harbor_exit_status=harbor_exit_status)
        == expected
    )


def test_an_unreadable_result_and_trajectory_are_marked_instead_of_left_as_nulls(
    tmp_path: Path,
):
    (tmp_path / "agent").mkdir()
    (tmp_path / "result.json").write_text("{broken")
    (tmp_path / "config.json").write_text(json.dumps({"agent": {"name": "codex"}}))

    run, _, _ = summarize.summarize_trial(tmp_path, run_options={})

    assert (run.result_readable, run.trajectory_readable) == (False, False)
    assert run.has_records == {"zeek": False, "connlog": False, "mitmproxy": False}


def test_run_options_must_be_key_value_pairs_given_once():
    parser = summarize.argparse.ArgumentParser()

    assert summarize.run_options_from(["a=1", "b=x=y"], parser) == {
        "a": "1",
        "b": "x=y",
    }
    with pytest.raises(SystemExit):
        summarize.run_options_from(["a"], parser)
    with pytest.raises(SystemExit):
        summarize.run_options_from(["a=1", "a=2"], parser)


def test_a_trial_of_an_agent_without_a_harness_entry_stops_the_summary(
    tmp_path: Path,
):
    (tmp_path / "result.json").write_text(json.dumps({"agent_info": {"name": "aider"}}))

    with pytest.raises(UnknownAgentError, match="aider"):
        summarize.summarize_trial(tmp_path, run_options={})


def test_a_trial_without_an_agent_name_as_a_string_stops_the_summary(
    tmp_path: Path,
):
    (tmp_path / "result.json").write_text(
        json.dumps({"agent_info": {"name": ["codex"]}})
    )

    with pytest.raises(UnknownAgentError, match="no agent name"):
        summarize.summarize_trial(tmp_path, run_options={})


def test_the_harness_comes_from_config_json_when_result_json_has_no_agent_name(
    tmp_path: Path,
):
    (tmp_path / "agent").mkdir()
    (tmp_path / "result.json").write_text(json.dumps({"agent_info": "codex"}))
    (tmp_path / "config.json").write_text(json.dumps({"agent": {"name": "codex"}}))
    steps = [{"step_id": 1, "tool_calls": [tool_call("exec_command", cmd="ls")]}]
    (tmp_path / "agent" / "trajectory.json").write_text(json.dumps({"steps": steps}))

    _, (step,), _ = summarize.summarize_trial(tmp_path, run_options={})

    assert step.commands == ("ls",)


# One step of each harness with a call whose argument the harness does not run or fetch, e.g. Claude Code's reply to a `bash` call is `No such tool available`.
STEPS_FROM_CASES = [
    pytest.param(
        "claude-code",
        [
            tool_call("Bash", command="pip download pkg"),
            tool_call("bash", command="curl https://a.example"),
            tool_call("WebFetch", url="https://docs.example/page", prompt="read"),
        ],
        ("pip download pkg",),
        frozenset({"docs.example"}),
        id="claude-code",
    ),
    pytest.param(
        "codex",
        [
            tool_call("exec_command", cmd="pip download pkg"),
            tool_call("exec", input="await tools.exec_command({cmd: 'git clone x'})"),
            tool_call("apply_patch", input="*** Begin Patch"),
        ],
        ("pip download pkg", "await tools.exec_command({cmd: 'git clone x'})"),
        frozenset(),
        id="codex",
    ),
    pytest.param(
        "mini-swe-agent",
        [tool_call("bash", command="pip download pkg", url="https://a.example")],
        ("pip download pkg",),
        frozenset(),
        id="mini-swe-agent",
    ),
]


@pytest.mark.parametrize(
    ("agent_name", "calls", "commands", "url_hosts"), STEPS_FROM_CASES
)
def test_steps_from_reads_only_the_arguments_that_the_harness_runs_or_fetches(
    agent_name: str,
    calls: list[dict[str, Any]],
    commands: tuple[str, ...],
    url_hosts: frozenset[str],
):
    harness = summarize.harness_for(agent_name)
    trajectory = {"steps": [{"step_id": 1, "tool_calls": calls}]}

    (step,) = summarize.steps_from(trajectory, harness)

    assert (step.commands, step.url_hosts) == (commands, url_hosts)


def test_steps_from_skips_a_url_time_or_arguments_it_cannot_read():
    trajectory = {
        "steps": [
            {
                "step_id": 1,
                "timestamp": 1796000000,
                "tool_calls": [
                    tool_call("WebFetch", url="https://[docs.example/page"),
                    {"function_name": "Bash", "arguments": '{"command": "ls"}'},
                ],
            }
        ]
    }

    (step,) = summarize.steps_from(trajectory, summarize.harness_for("claude-code"))

    assert (step.tools, step.url_hosts, step.ts, step.commands) == (
        ("WebFetch", "Bash"),
        frozenset(),
        None,
        (),
    )


ODD_TRAJECTORY_CASES = [
    pytest.param({"steps": {"step_id": 1}}, [], id="steps as an object"),
    pytest.param({"steps": ["text", 7]}, [], id="steps that are not objects"),
    pytest.param({"steps": 7}, [], id="steps as a number"),
    pytest.param(
        {"steps": [{"step_id": [1], "tool_calls": [tool_call("Read")]}]},
        [(None, ("Read",))],
        id="a step id that is a list",
    ),
    pytest.param(
        {"steps": [{"step_id": 1, "tool_calls": {"function_name": "Bash"}}]},
        [(1, ())],
        id="tool calls as an object",
    ),
    pytest.param(
        {"steps": [{"step_id": 1, "tool_calls": ["Bash", tool_call("Read")]}]},
        [(1, ("Read",))],
        id="a tool call that is not an object",
    ),
]


@pytest.mark.parametrize(("trajectory", "expected"), ODD_TRAJECTORY_CASES)
def test_steps_from_skips_steps_and_calls_that_are_not_objects(
    trajectory: dict[str, Any], expected: list[tuple[int, tuple[str, ...]]]
):
    steps = summarize.steps_from(trajectory, summarize.harness_for("claude-code"))

    assert [(step.step_id, step.tools) for step in steps] == expected


def test_a_time_without_a_zone_is_read_as_utc_whatever_the_local_zone(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("TZ", "Asia/Seoul")
    time.tzset()
    try:
        assert summarize.timestamp_of("2026-12-08T10:00:00") == summarize.timestamp_of(
            "2026-12-08T10:00:00+00:00"
        )
    finally:
        monkeypatch.undo()
        time.tzset()


def test_a_request_whose_url_cannot_be_read_has_no_host_or_path():
    request = summarize.request_summary_of("GET", "https://[docs.example/a", 200, 10)

    assert (request.host, request.path) == (None, None)


def test_without_tokens_replaces_the_values_of_variables_named_as_keys_or_tokens(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("GEMINI_API_KEY", "gm-abc123")
    monkeypatch.setenv("HF_TOKEN", " hf_xyz789\n")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    text = "a gm-abc123 b hf_xyz789 c"

    assert summarize.without_tokens(text) == "a [token] b [token] c"


CREDENTIAL_NAME_CASES = [
    ("AWS_BEARER_TOKEN_BEDROCK", True),
    ("MODAL_TOKEN_SECRET", True),
    ("AWS_SECRET_ACCESS_KEY", True),
    ("TOKEN_COUNT", True),
    # A bare `KEY` would turn every `1` into the marker for `FOO_KEY=1`.
    ("FOO_KEY", False),
    ("TOKENIZER", False),
    ("MAX_TOKENS", False),
]


@pytest.mark.parametrize(("name", "is_credential"), CREDENTIAL_NAME_CASES)
def test_a_variable_is_a_credential_when_api_key_token_or_secret_is_a_part_of_its_name(
    name: str, is_credential: bool
):
    assert summarize.credential_values_of({name: "1"}) == (
        ["1"] if is_credential else []
    )


def test_without_tokens_replaces_a_longer_value_before_a_value_inside_it(
    monkeypatch: pytest.MonkeyPatch,
):
    """The shorter value is set first, so it comes first in the environment."""
    monkeypatch.setenv("SHORT_TOKEN", "abc")
    monkeypatch.setenv("LONG_TOKEN", "abcdef")

    assert summarize.without_tokens("x abcdef y abc") == "x [token] y [token]"


def test_without_tokens_replaces_provider_keys_that_no_variable_holds():
    value = ("a sk-ant-api03-x1 b", ["sk-proj-Ab_9-z", "c sk-or-v1-0f9e d"])

    assert summarize.without_tokens(value) == (
        "a [token] b",
        ["[token]", "c [token] d"],
    )


def test_the_written_files_hold_no_part_of_a_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A request path is cut to 80 characters, so a credential that crosses character 80 must be replaced before the cut."""
    credential = "zqxw-fake-credential"
    monkeypatch.setenv("NETLOG_TEST_TOKEN", credential)
    trial_dir = write_trial(tmp_path / "trial")
    result = json.loads((trial_dir / "result.json").read_text())
    result["task_name"] = f"task-{credential}"
    (trial_dir / "result.json").write_text(json.dumps(result))
    trajectory_path = trial_dir / "agent" / "trajectory.json"
    trajectory = json.loads(trajectory_path.read_text())
    trajectory["steps"][1]["tool_calls"][0]["function_name"] = f"Tool{credential}"
    trajectory_path.write_text(json.dumps(trajectory))
    run, steps, _ = summarize.summarize_trial(trial_dir, run_options={})
    netrecord = netlog_module("netrecord")
    requests = tuple(
        netrecord.ProxyLine(
            ts=1.0,
            kind=netrecord.ProxyLineKind.HTTP,
            client_port=41000,
            server_ip=TOOL_IP,
            server_port=443,
            proxy_src_port=50000,
            method="GET",
            url=f"https://example.org{path}",
            status=200,
            resp_bytes=10,
        )
        for path in ("/" + "a" * 70 + credential, f"/{credential}")
    )
    connection = netrecord.Connection(
        ts=1.0,
        proto="tcp",
        dst_ip=TOOL_IP,
        dst_port=443,
        scope=netrecord.Scope.EXTERNAL,
        result=netrecord.ConnectionResult.CONNECTED,
        records=netrecord.ConnectionRecords.BOTH,
        origin=netrecord.Origin.TOOL,
        requests=requests,
    )
    connections = [
        summarize.connection_summary_of(
            connection, None, [], agent_end=None, agent_allowlist=None
        )
    ]

    summarize.write_trial_summary(run, steps, connections, tmp_path / "out")

    written = {
        name: (tmp_path / "out" / name).read_text()
        for name in ("run.json", "steps.jsonl", "connections.jsonl")
    }
    assert [name for name, text in written.items() if credential[:8] in text] == []
    assert all("[token]" in text for text in written.values())


def test_without_tokens_leaves_numbers_alone_and_replaces_inside_strings(
    monkeypatch: pytest.MonkeyPatch,
):
    """A variable set to `1` once turned `"reward": 1.0` into `"reward": [token].0` when the replacement ran on the written JSON."""
    monkeypatch.setenv("DEBUG_TOKEN", "1")

    assert summarize.without_tokens({"reward": 1.0, "path": ["/v1/x"]}) == {
        "reward": 1.0,
        "path": ["/v[token]/x"],
    }


AGENT_ALLOWLIST_CASES = [
    pytest.param({"agent_network": ""}, None, id="agent network not restricted"),
    pytest.param(
        {"agent_network": "allowlist", "agent_network_allowed_hosts": "pypi.org"},
        None,
        id="run before the whole list was recorded",
    ),
    pytest.param(
        {
            "agent_network": "allowlist",
            "agent_network_allowlist": "API.anthropic.com,pypi.org",
        },
        frozenset({"api.anthropic.com", "pypi.org"}),
        id="recorded list",
    ),
    pytest.param(
        {"agent_network": "allowlist", "agent_network_allowlist": ""},
        frozenset(),
        id="oracle without a hosts file, nothing allowed",
    ),
]


@pytest.mark.parametrize(("run_options", "expected"), AGENT_ALLOWLIST_CASES)
def test_the_agent_allowlist_is_read_only_from_the_recorded_whole_list(
    run_options: dict[str, str], expected: frozenset[str] | None
):
    """The older `agent_network_allowed_hosts` lacks the provider's host that Harbor added by a guess, so reading it would call that host not allowed."""
    assert summarize.agent_allowlist_from(run_options) == expected


ALLOWLIST = frozenset({"pypi.org"})
AGENT_END = 50.0
HOST_ALLOWED_CASES = [
    pytest.param({"host": "PyPI.org"}, "tool", ALLOWLIST, True, id="mixed case"),
    pytest.param({"host": "example.org"}, "harness", ALLOWLIST, False, id="off it"),
    pytest.param({}, "unknown", ALLOWLIST, False, id="no host name"),
    pytest.param({"host": "pypi.org"}, "tool", None, None, id="no allowlist"),
    pytest.param({"host": "pypi.org"}, "setup", ALLOWLIST, None, id="setup"),
    # The allowlist covers only the internet, so a refused loopback connection says nothing about it.
    pytest.param(
        {"host": "localhost", "scope": "loopback"},
        "tool",
        ALLOWLIST,
        None,
        id="loopback",
    ),
    pytest.param(
        {"scope": "task-internal"}, "tool", ALLOWLIST, None, id="task-internal"
    ),
    # Harbor sets the task's own policy back when the agent returns.
    pytest.param(
        {"host": "example.org", "ts": AGENT_END + 1},
        "tool",
        ALLOWLIST,
        None,
        id="after the agent phase",
    ),
]


@pytest.mark.parametrize(
    ("changes", "origin", "agent_allowlist", "expected"), HOST_ALLOWED_CASES
)
def test_host_allowed_applies_only_to_external_connections_of_the_agent_phase(
    changes: dict[str, Any],
    origin: str,
    agent_allowlist: frozenset[str] | None,
    expected: bool | None,
):
    netrecord = netlog_module("netrecord")
    fields: dict[str, Any] = {
        "ts": AGENT_END - 1,
        "proto": "tcp",
        "dst_ip": TOOL_IP,
        "dst_port": 443,
        "scope": netrecord.Scope.EXTERNAL,
        "result": netrecord.ConnectionResult.CONNECTED,
        "records": netrecord.ConnectionRecords.BOTH,
        "origin": netrecord.Origin.TOOL,
    }
    connection = netrecord.Connection(**(fields | changes))

    host_allowed = summarize.host_allowed_of(
        connection, summarize.Origin(origin), AGENT_END, agent_allowlist
    )

    assert host_allowed is expected


# The harness started at 100 on the sandbox's clock, i.e. `1970-01-01T00:01:40`.
AGENT_END_CASES = [
    pytest.param(
        {
            "started_at": "1970-01-01T00:01:30+00:00",
            "finished_at": "1970-01-01T00:03:20+00:00",
        },
        200.0,
        id="harness started later than Harbor says, end not moved",
    ),
    pytest.param(
        {
            "started_at": "1970-01-01T00:01:50+00:00",
            "finished_at": "1970-01-01T00:03:20+00:00",
        },
        190.0,
        id="sandbox clock behind, end moved earlier",
    ),
    pytest.param({"started_at": "1970-01-01T00:01:30+00:00"}, None, id="no end"),
]


@pytest.mark.parametrize(("agent_execution", "expected"), AGENT_END_CASES)
def test_the_end_of_the_agent_phase_never_moves_later_than_harbor_gives_it(
    agent_execution: dict[str, str], expected: float | None
):
    """Moving the end later would count connections made after Harbor set the policy back."""
    result = {"agent_execution": agent_execution}

    assert summarize.agent_end_of(result, 100.0) == expected


def test_the_run_options_of_a_restricted_run_reach_every_connection(tmp_path: Path):
    run_options = {"agent_network": "allowlist", "agent_network_allowlist": "pypi.org"}
    trial_dir = write_trial(tmp_path)
    result = json.loads((trial_dir / "result.json").read_text())
    agent_execution = {
        "started_at": "1970-01-01T00:01:40+00:00",
        "finished_at": "2100-01-01T00:00:00+00:00",
    }
    (trial_dir / "result.json").write_text(
        json.dumps(result | {"agent_execution": agent_execution})
    )

    _, _, connections = summarize.summarize_trial(trial_dir, run_options=run_options)

    assert {c.origin: c.host_allowed for c in connections} == {
        "setup": None,
        "harness": False,
        "tool": False,
        "other": False,
        "unknown": False,
    }
