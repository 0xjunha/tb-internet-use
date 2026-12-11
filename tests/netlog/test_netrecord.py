"""Test `netlog/netrecord.py` on made-up record files of one trial."""

import json
import re
from pathlib import Path
from typing import Any

import pytest
from netlog_modules import netlog_module

netrecord = netlog_module("netrecord")

HARNESS_PATTERN = re.compile(r"^(\S*/)?claude(\s|$)")
CONTAINER_IP = "172.17.0.2"
SERVER_IP = "93.184.216.34"
OTHER_SERVER_IP = "93.184.216.35"
PROXY_IP, PROXY_PORT = "127.0.0.1", 61080
EGRESS_PORT = 12345
HARNESS_ARGV = "claude --print"
SHELL_ARGV = "bash -c x"


def conn_line(
    uid: str,
    ts: float,
    orig: tuple[str, int],
    resp: tuple[str, int],
    *,
    proto: str = "tcp",
    state: str = "SF",
    duration: float = 1.0,
    orig_bytes: int = 100,
    resp_bytes: int = 200,
    history: str = "ShADadFf",
) -> dict[str, Any]:
    return {
        "ts": ts,
        "uid": uid,
        "id.orig_h": orig[0],
        "id.orig_p": orig[1],
        "id.resp_h": resp[0],
        "id.resp_p": resp[1],
        "proto": proto,
        "conn_state": state,
        "history": history,
        "duration": duration,
        "orig_bytes": orig_bytes,
        "resp_bytes": resp_bytes,
        "resp_pkts": 2 if resp_bytes else 0,
    }


def connect_line(
    ts: float,
    src_port: int,
    dst: tuple[str, int],
    *,
    ev: str = "connect",
    pid: int = 20,
    argv: str = "curl x",
    ancestors: tuple[tuple[int, str], ...] = ((10, HARNESS_ARGV),),
    proto: str = "tcp",
    errno: int = 115,
    sid: int | None = None,
    ts_start: float | None = None,
) -> dict[str, Any]:
    line = {
        "ts": ts,
        "pid": pid,
        "sid": sid,
        "ev": ev,
        "proto": proto,
        "dst_ip": dst[0],
        "dst_port": dst[1],
        "src_port": src_port,
        "host": "",
        "rc": -1 if errno else 0,
        "errno": errno,
        "proc_start": ts - 1,
        "exe": "/usr/bin/" + argv.split()[0],
        "argv": argv,
        "anc": [{"pid": p, "argv": a} for p, a in ancestors],
    }
    if ts_start is not None:
        line["ts_start"] = ts_start
    return line


def proxy_line(ts: float, kind: str, client_port: int, **fields: Any) -> dict[str, Any]:
    return {
        "ts": ts,
        "kind": kind,
        "client_port": client_port,
        "server_ip": SERVER_IP,
        "server_port": 443,
        **fields,
    }


def write_lines(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )


def merged(
    tmp_path: Path,
    *,
    zeek: dict[str, dict[str, list[dict[str, Any]]]],
    connlog: list[dict[str, Any]] | None = None,
    mitm: list[dict[str, Any]] | None = None,
    mitmdump_log: str | None = None,
) -> Any:
    """Write made-up record files under `tmp_path/netlog/` and merge them. `zeek` maps an interface to its logs and their lines. An interface without `conn.log` gets an empty one."""
    netlog_dir = tmp_path / "netlog"
    for interface, logs in zeek.items():
        for log_name, rows in {"conn.log": [], **logs}.items():
            write_lines(netlog_dir / "zeek" / interface / log_name, rows)
    if connlog is not None:
        write_lines(netlog_dir / "connlog.jsonl", connlog)
    if mitm is not None:
        write_lines(netlog_dir / "mitm" / "requests.jsonl", mitm)
    if mitmdump_log is not None:
        (netlog_dir / "mitm" / "mitmdump.log").write_text(mitmdump_log)
    return netrecord.merge_network_records(tmp_path, harness_pattern=HARNESS_PATTERN)


def flow(**fields: Any) -> Any:
    defaults: dict[str, Any] = {
        "interface": "eth0",
        "uid": "C1",
        "ts": 0.0,
        "last_seen_ts": 1.0,
        "proto": "tcp",
        "orig_ip": CONTAINER_IP,
        "orig_port": 40000,
        "resp_ip": SERVER_IP,
        "resp_port": 443,
        "conn_state": None,
        "history": None,
        "progress_state": None,
        "orig_bytes": 0,
        "resp_bytes": 0,
        "resp_pkts": 0,
        "tls_server_name": None,
        "http_host": None,
    }
    return netrecord.ZeekFlow(**(defaults | fields))


# ---- ConnectionResult ----

CONNECTION_RESULT_CASES = [
    ({"conn_state": "SF"}, "connected"),
    ({"conn_state": "RSTO"}, "connected"),
    ({"conn_state": "RSTR", "orig_bytes": 300, "resp_bytes": 900}, "connected"),
    ({"conn_state": "RSTR", "orig_bytes": 300}, "reset_without_reply"),
    ({"conn_state": "REJ"}, "refused"),
    ({"conn_state": "S0"}, "no_answer"),
    ({"conn_state": "SH"}, "no_answer"),
    # Zeek did not see the start of these flows.
    ({"conn_state": "OTH", "resp_bytes": 50}, "unknown"),
    ({"conn_state": "SHR"}, "unknown"),
    # States that would say unanswered or refused, while the history holds no SYN.
    ({"conn_state": "SH", "history": "F"}, "unknown"),
    ({"conn_state": "SH", "history": "SF"}, "no_answer"),
    ({"conn_state": "REJ", "history": "Rr"}, "unknown"),
    # Flows only in `conn_open.log`, decided by their last progress line.
    ({"progress_state": "1/0"}, "no_answer"),
    ({"progress_state": "4/4"}, "connected"),
    ({"progress_state": "3/5"}, "unknown"),
    ({}, "unknown"),
    ({"proto": "udp", "conn_state": "SF", "resp_pkts": 1}, "answered"),
    ({"proto": "udp", "conn_state": "S0"}, "sent"),
    # e.g. an ICMP flow only in `conn_open.log`, without counts
    ({"proto": "icmp", "resp_bytes": None, "resp_pkts": None}, "unknown"),
]


@pytest.mark.parametrize(("fields", "expected"), CONNECTION_RESULT_CASES)
def test_connection_result_of_a_flow_follows_zeek_state_and_is_unknown_where_the_state_does_not_tell(
    fields: dict[str, Any], expected: str
):
    assert netrecord.connection_result_from_flow(flow(**fields)) == expected


def test_a_flow_only_in_conn_open_log_without_a_reply_is_no_answer_and_keeps_its_state(
    tmp_path: Path,
):
    opened = conn_line("C1", 10.0, (CONTAINER_IP, 40000), (SERVER_IP, 443))
    progress = {**opened, "ts": 15.0, "orig_bytes": 0, "resp_bytes": 0, "state": "1/0"}

    records = merged(
        tmp_path,
        zeek={"eth0": {"conn_open.log": [opened], "conn_progress.log": [progress]}},
        connlog=[],
    )

    (connection,) = records.connections
    assert (connection.result, connection.zeek_progress_state) == ("no_answer", "1/0")
    assert (connection.bytes_out, connection.bytes_in) == (0, 0)


def test_a_flow_only_in_conn_open_log_without_progress_has_unknown_bytes(
    tmp_path: Path,
):
    opened = conn_line("C1", 10.0, (CONTAINER_IP, 40000), (SERVER_IP, 443))

    records = merged(tmp_path, zeek={"eth0": {"conn_open.log": [opened]}})

    (connection,) = records.connections
    assert (connection.result, connection.bytes_out, connection.bytes_in) == (
        "unknown",
        None,
        None,
    )


def test_a_flow_in_both_conn_log_and_conn_open_log_is_one_flow(tmp_path: Path):
    """Zeek writes a flow to `conn_open.log` when it begins and to `conn.log` when it ends."""
    flow_line = conn_line("C1", 10.0, (CONTAINER_IP, 40000), (SERVER_IP, 443))

    records = merged(
        tmp_path, zeek={"eth0": {"conn.log": [flow_line], "conn_open.log": [flow_line]}}
    )

    (connection,) = records.connections
    assert connection.result == "connected"


SCOPE_CASES = [
    ("127.0.0.1", "loopback"),
    ("10.0.0.5", "task-internal"),
    ("169.254.1.1", "task-internal"),
    ("fd00::1", "task-internal"),
    (SERVER_IP, "external"),
]


@pytest.mark.parametrize(("ip", "expected"), SCOPE_CASES)
def test_a_private_or_link_local_address_is_task_internal(ip: str, expected: str):
    assert netrecord.scope_of(ip) == expected


# ---- Process events ----


@pytest.mark.parametrize("with_ts_start", [False, True])
def test_a_blocking_connect_that_returns_late_is_one_connection_with_its_program(
    tmp_path: Path, with_ts_start: bool
):
    start = connect_line(10.0, 0, (SERVER_IP, 443), ev="connect_start", errno=0)
    returned = connect_line(
        16.0,
        40000,
        (SERVER_IP, 443),
        errno=0,
        ts_start=10.0 if with_ts_start else None,
    )
    syn = conn_line("C1", 10.001, (CONTAINER_IP, 40000), (SERVER_IP, 443))

    records = merged(
        tmp_path, zeek={"eth0": {"conn.log": [syn]}}, connlog=[start, returned]
    )

    (connection,) = records.connections
    assert (connection.records, connection.origin) == ("both", "tool")


def test_a_blocking_connect_that_never_returned_matches_its_flow_by_destination_and_time(
    tmp_path: Path,
):
    start = connect_line(10.0, 0, (SERVER_IP, 443), ev="connect_start", errno=0)
    syn = conn_line("C1", 10.001, (CONTAINER_IP, 40000), (SERVER_IP, 443), state="S0")

    records = merged(tmp_path, zeek={"eth0": {"conn.log": [syn]}}, connlog=[start])

    (connection,) = records.connections
    assert (connection.records, connection.result) == ("both", "no_answer")


def test_connects_of_one_program_from_one_port_at_two_times_each_match_their_flow(
    tmp_path: Path,
):
    flows = [
        conn_line("C1", 10.0, (CONTAINER_IP, 40000), (SERVER_IP, 443)),
        conn_line("C2", 50.0, (CONTAINER_IP, 40000), (SERVER_IP, 443)),
    ]
    calls = [
        connect_line(10.0, 40000, (SERVER_IP, 443)),
        connect_line(50.0, 40000, (SERVER_IP, 443)),
    ]

    records = merged(tmp_path, zeek={"eth0": {"conn.log": flows}}, connlog=calls)

    assert [c.records for c in records.connections] == ["both", "both"]


def same_process_connect_line(
    ts: float,
    src_port: int,
    *,
    errno: int,
    ev: str = "connect",
    dst: tuple[str, int] = (SERVER_IP, 443),
    proto: str = "tcp",
) -> dict[str, Any]:
    """Give a `connect` line of the program that started at 5.0, so that lines at different times come from one process."""
    return {
        **connect_line(ts, src_port, dst, errno=errno, ev=ev, proto=proto),
        "proc_start": 5.0,
    }


def flow_at(
    ts: float,
    src_port: int = 40000,
    dst: tuple[str, int] = (SERVER_IP, 443),
    *,
    proto: str = "tcp",
) -> dict[str, Any]:
    """Give a flow of the container from `src_port` to `dst`, with a uid made of its time and source port."""
    return conn_line(
        f"C{ts}-{src_port}", ts, (CONTAINER_IP, src_port), dst, proto=proto
    )


REPEATED_CONNECT_CASES = [
    (
        "a second call on a socket in progress, with its flow",
        [
            same_process_connect_line(10.0, 40000, errno=115),
            same_process_connect_line(10.2, 40000, errno=0),
        ],
        [flow_at(10.0)],
        [(10.0, "both", "connected")],
    ),
    (
        "a second call on a socket in progress, without a flow",
        [
            same_process_connect_line(10.0, 40000, errno=115),
            same_process_connect_line(10.2, 40000, errno=0),
        ],
        [],
        [(10.0, "process-only", "no_flow_seen")],
    ),
    (
        "two non-blocking calls from the same port at two times",
        [
            same_process_connect_line(10.0, 40000, errno=115),
            same_process_connect_line(40.0, 40000, errno=115),
        ],
        [flow_at(10.0), flow_at(40.0)],
        [(10.0, "both", "connected"), (40.0, "both", "connected")],
    ),
    (
        "a blocking call that reuses the port later",
        [
            same_process_connect_line(10.0, 40000, errno=115),
            same_process_connect_line(40.0, 0, errno=0, ev="connect_start"),
            same_process_connect_line(40.1, 40000, errno=0),
        ],
        [flow_at(10.0), flow_at(40.0)],
        [(10.0, "both", "connected"), (40.0, "both", "connected")],
    ),
    (
        "a call that returned at once after a blocking call reused the port",
        [
            same_process_connect_line(10.0, 40000, errno=115),
            same_process_connect_line(40.0, 0, errno=0, ev="connect_start"),
            same_process_connect_line(40.1, 40000, errno=0),
            same_process_connect_line(70.0, 40000, errno=0),
        ],
        [flow_at(10.0), flow_at(40.0), flow_at(70.0)],
        [
            (10.0, "both", "connected"),
            (40.0, "both", "connected"),
            (70.0, "both", "connected"),
        ],
    ),
    (
        "a call of another program from the same port",
        [
            same_process_connect_line(10.0, 40000, errno=115),
            {**same_process_connect_line(40.0, 40000, errno=0), "pid": 21},
        ],
        [flow_at(10.0), flow_at(40.0)],
        [(10.0, "both", "connected"), (40.0, "both", "connected")],
    ),
    (
        "a call of a later process with the same pid from the same port",
        [
            same_process_connect_line(10.0, 40000, errno=115),
            {**same_process_connect_line(40.0, 40000, errno=0), "proc_start": 35.0},
        ],
        [flow_at(10.0), flow_at(40.0)],
        [(10.0, "both", "connected"), (40.0, "both", "connected")],
    ),
    (
        "a UDP call from the port of a TCP call in progress",
        [
            same_process_connect_line(10.0, 40000, errno=115),
            same_process_connect_line(40.0, 40000, errno=0, proto="udp"),
        ],
        [flow_at(10.0), flow_at(40.0, proto="udp")],
        [(10.0, "both", "connected"), (40.0, "both", "answered")],
    ),
    (
        "two calls without a source port",
        [
            same_process_connect_line(10.0, 0, errno=115),
            same_process_connect_line(40.0, 0, errno=0),
        ],
        [],
        [
            (10.0, "process-only", "no_flow_seen"),
            (40.0, "process-only", "no_flow_seen"),
        ],
    ),
    (
        "a blocking call on a socket in progress that is already connected",
        [
            same_process_connect_line(10.0, 40000, errno=115),
            same_process_connect_line(10.1, 0, errno=0, ev="connect_start"),
            same_process_connect_line(10.2, 40000, errno=106),
            same_process_connect_line(10.3, 40000, errno=0),
        ],
        [flow_at(10.0)],
        [(10.0, "both", "connected")],
    ),
    (
        "three calls on one socket in progress",
        [
            same_process_connect_line(10.0, 40000, errno=115),
            same_process_connect_line(10.2, 40000, errno=0),
            same_process_connect_line(10.4, 40000, errno=106),
        ],
        [flow_at(10.0)],
        [(10.0, "both", "connected")],
    ),
    (
        "a call from another port",
        [
            same_process_connect_line(10.0, 40000, errno=115),
            same_process_connect_line(10.2, 40001, errno=0),
        ],
        [flow_at(10.0), flow_at(10.2, 40001)],
        [(10.0, "both", "connected"), (10.2, "both", "connected")],
    ),
    (
        "a call from the same port to another address",
        [
            same_process_connect_line(10.0, 40000, errno=115),
            same_process_connect_line(10.2, 40000, errno=0, dst=(OTHER_SERVER_IP, 443)),
        ],
        [flow_at(10.0), flow_at(10.2, dst=(OTHER_SERVER_IP, 443))],
        [(10.0, "both", "connected"), (10.2, "both", "connected")],
    ),
    (
        "a call from the same port to another port of the address",
        [
            same_process_connect_line(10.0, 40000, errno=115),
            same_process_connect_line(10.2, 40000, errno=0, dst=(SERVER_IP, 80)),
        ],
        [flow_at(10.0), flow_at(10.2, dst=(SERVER_IP, 80))],
        [(10.0, "both", "connected"), (10.2, "both", "connected")],
    ),
    (
        "a blocking call from another port between two calls on a socket in progress",
        [
            same_process_connect_line(10.0, 40000, errno=115),
            same_process_connect_line(10.1, 0, errno=0, ev="connect_start"),
            same_process_connect_line(10.2, 40001, errno=0),
            same_process_connect_line(10.3, 40000, errno=0),
        ],
        [flow_at(10.0), flow_at(10.1, 40001)],
        [(10.0, "both", "connected"), (10.1, "both", "connected")],
    ),
    (
        "two calls that failed before sending, without a source port",
        [
            same_process_connect_line(10.0, 0, errno=101),
            same_process_connect_line(10.2, 0, errno=101),
        ],
        [],
        [
            (10.0, "process-only", "rejected_locally"),
            (10.2, "process-only", "rejected_locally"),
        ],
    ),
]


@pytest.mark.parametrize(
    ("calls", "flows", "expected"),
    [case[1:] for case in REPEATED_CONNECT_CASES],
    ids=[case[0] for case in REPEATED_CONNECT_CASES],
)
def test_a_connect_repeated_on_a_socket_in_progress_is_not_a_connection_of_its_own(
    tmp_path: Path,
    calls: list[dict[str, Any]],
    flows: list[dict[str, Any]],
    expected: list[tuple[float, str, str]],
):
    records = merged(tmp_path, zeek={"eth0": {"conn.log": flows}}, connlog=calls)

    assert [(c.ts, c.records, c.result) for c in records.connections] == expected


def test_name_lookups_and_udp_connects_without_a_flow_make_no_connection(
    tmp_path: Path,
):
    lookup_flow = conn_line(
        "C1", 10.0, (CONTAINER_IP, 50000), ("8.8.8.8", 53), proto="udp"
    )
    calls = [
        connect_line(10.0, 50000, ("8.8.8.8", 53), proto="udp", errno=0),
        # e.g. the source address check of `getaddrinfo`, which sends nothing
        connect_line(11.0, 50001, (SERVER_IP, 443), proto="udp", errno=101),
    ]

    records = merged(
        tmp_path, zeek={"eth0": {"conn.log": [lookup_flow]}}, connlog=calls
    )

    assert records.connections == ()


def test_a_tcp_connect_without_a_flow_is_a_process_only_connection(tmp_path: Path):
    call = connect_line(10.0, 0, ("2001:db8::1", 443), errno=101)

    records = merged(tmp_path, zeek={"eth0": {"conn.log": []}}, connlog=[call])

    (connection,) = records.connections
    assert (connection.records, connection.result) == (
        "process-only",
        "rejected_locally",
    )


# ---- Origin ----


ORIGIN_CASES = [
    ("the harness itself", HARNESS_ARGV, ((1, "init"),), None, "harness"),
    ("a child of the harness", "curl x", ((10, HARNESS_ARGV),), None, "tool"),
    ("a program in the harness's session", "curl x", ((99, "init"),), 7, "tool"),
    (
        "a program without tie to the harness",
        "apt-get update",
        ((1, "init"),),
        None,
        "other",
    ),
    # The chain of pid 30 ends at pid 31, whose own chain another line shows.
    (
        "a deep descendant",
        "pip download x",
        ((30, "python"), (31, "pip")),
        None,
        "tool",
    ),
]


@pytest.mark.parametrize(
    ("case", "argv", "ancestors", "sid", "expected"),
    ORIGIN_CASES,
    ids=[case[0] for case in ORIGIN_CASES],
)
def test_origin_follows_the_parent_chain_of_the_program(
    tmp_path: Path,
    case: str,
    argv: str,
    ancestors: tuple[tuple[int, str], ...],
    sid: int | None,
    expected: str,
):
    flows = [conn_line("C1", 10.0, (CONTAINER_IP, 40000), (SERVER_IP, 443))]
    calls = [
        connect_line(
            1.0,
            41000,
            (OTHER_SERVER_IP, 80),
            pid=8,
            argv=HARNESS_ARGV,
            ancestors=(),
            sid=7,
        ),
        connect_line(
            2.0,
            41001,
            (OTHER_SERVER_IP, 80),
            pid=31,
            argv="pip",
            ancestors=((32, "bash"), (10, HARNESS_ARGV)),
        ),
        connect_line(
            10.0, 40000, (SERVER_IP, 443), argv=argv, ancestors=ancestors, sid=sid
        ),
    ]

    records = merged(tmp_path, zeek={"eth0": {"conn.log": flows}}, connlog=calls)

    by_port = {c.dst_ip: c for c in records.connections if c.records == "both"}
    assert by_port[SERVER_IP].origin == expected


def test_a_connection_without_a_program_on_record_has_unknown_origin(tmp_path: Path):
    flows = [conn_line("C1", 10.0, (CONTAINER_IP, 40000), (SERVER_IP, 443))]

    records = merged(tmp_path, zeek={"eth0": {"conn.log": flows}}, connlog=[])

    (connection,) = records.connections
    assert (connection.records, connection.origin) == ("flow-only", "unknown")


def test_an_ancestor_start_is_read_where_the_line_has_one_and_none_in_older_lines():
    line = connect_line(10.0, 40000, (SERVER_IP, 443))
    line["anc"] = [
        {"pid": 10, "proc_start": 3.5, "argv": HARNESS_ARGV},
        {"pid": 1, "argv": "init"},
    ]

    event = netrecord.connlog_record_from(line)

    assert [ancestor.proc_start for ancestor in event.ancestors] == [3.5, None]


# Every chain ends at an `init` that started before any harness process, so a start that is not of a harness fails the cases.
HARNESS_START_CASES = [
    # The chain of pid 30 ends at pid 31, whose own chain another line shows.
    (
        "a harness ancestor found through another line",
        "pip download x",
        [(30, "python", 9.0), (31, "pip", 1.8)],
        0.5,
    ),
    # The program's own start is 9.0, one second before its line.
    (
        "a harness under an earlier harness process",
        HARNESS_ARGV,
        [(5, HARNESS_ARGV, 4.0), (1, "init", 0.1)],
        4.0,
    ),
    (
        "a harness ancestor without a start",
        "curl x",
        [(12, HARNESS_ARGV, None), (1, "init", 0.1)],
        None,
    ),
]


@pytest.mark.parametrize(
    ("case", "argv", "ancestors", "expected"),
    HARNESS_START_CASES,
    ids=[case[0] for case in HARNESS_START_CASES],
)
def test_a_connection_carries_the_earliest_start_of_a_harness_process_in_its_chain(
    tmp_path: Path,
    case: str,
    argv: str,
    ancestors: list[tuple[int, str, float | None]],
    expected: float | None,
):
    flows = [conn_line("C1", 10.0, (CONTAINER_IP, 40000), (SERVER_IP, 443))]
    pip_line = connect_line(2.0, 41001, (OTHER_SERVER_IP, 80), pid=31, argv="pip")
    pip_line["anc"] = [
        {"pid": 32, "proc_start": 1.5, "argv": "bash"},
        {"pid": 10, "proc_start": 0.5, "argv": HARNESS_ARGV},
        {"pid": 1, "proc_start": 0.1, "argv": "init"},
    ]
    program_line = connect_line(10.0, 40000, (SERVER_IP, 443), argv=argv)
    program_line["anc"] = [
        {"pid": pid, "argv": ancestor_argv}
        | ({} if start is None else {"proc_start": start})
        for pid, ancestor_argv, start in ancestors
    ]

    records = merged(
        tmp_path, zeek={"eth0": {"conn.log": flows}}, connlog=[pip_line, program_line]
    )

    by_ip = {c.dst_ip: c for c in records.connections}
    assert by_ip[SERVER_IP].harness_proc_start == expected


# ---- Connections through the recording proxy ----


def proxied_flows(
    client_port: int, to_proxy_port: int, ts: float, *, duration: float = 1.0
) -> list[dict[str, Any]]:
    """Give the two flows on `lo` of one connection that the recording proxy took over."""
    return [
        conn_line(
            "L1",
            ts,
            (CONTAINER_IP, client_port),
            (SERVER_IP, 443),
            state="SHR",
            duration=duration,
        ),
        conn_line(
            "L2",
            ts,
            (CONTAINER_IP, to_proxy_port),
            (PROXY_IP, PROXY_PORT),
            state="SH",
            duration=duration,
        ),
    ]


def test_the_two_loopback_halves_proxy_lines_and_upstream_flow_make_one_connection(
    tmp_path: Path,
):
    upstream = conn_line(
        "E1",
        10.01,
        (CONTAINER_IP, 50000),
        (SERVER_IP, 443),
        orig_bytes=700,
        resp_bytes=9000,
    )
    lines = [
        proxy_line(
            10.5,
            "http",
            40000,
            proxy_src_port=50000,
            method="GET",
            url="https://example.org/a",
            status=200,
            resp_bytes=10,
        ),
    ]

    records = merged(
        tmp_path,
        zeek={
            "lo": {"conn.log": proxied_flows(40000, 40000, 10.0)},
            "eth0": {"conn.log": [upstream]},
        },
        connlog=[connect_line(10.0, 40000, (SERVER_IP, 443))],
        mitm=lines,
    )

    (connection,) = records.connections
    assert connection.result == "connected"
    assert (connection.bytes_out, connection.bytes_in) == (700, 9000)
    assert [r.url for r in connection.requests] == ["https://example.org/a"]
    assert connection.records == "both"
    assert (records.unjoined_proxy_lines, records.unclaimed_proxy_flows) == (0, 0)


def test_proxy_lines_and_a_split_upstream_flow_of_a_long_connection_are_kept(
    tmp_path: Path,
):
    """A harness connection to the model API stays open for longer than 600 s, and Zeek splits its idle upstream flow in two."""
    upstream = [
        conn_line("E1", 10.01, (CONTAINER_IP, 50000), (SERVER_IP, 443), duration=300.0),
        conn_line(
            "E2",
            650.0,
            (CONTAINER_IP, 50000),
            (SERVER_IP, 443),
            duration=1.0,
            history="DadFf",
        ),
    ]
    lines = [
        proxy_line(
            ts,
            "http",
            40000,
            proxy_src_port=50000,
            method="POST",
            url="https://api.example.org/v1",
            status=200,
        )
        # The second line comes 630 s after the connection began, before the second upstream flow.
        for ts in (20.0, 640.0)
    ]

    records = merged(
        tmp_path,
        zeek={
            "lo": {"conn.log": proxied_flows(40000, 40000, 10.0, duration=900.0)},
            "eth0": {"conn.log": upstream},
        },
        mitm=lines,
    )

    (connection,) = records.connections
    assert len(connection.requests) == 2
    assert connection.bytes_out == 200


def test_a_source_port_changed_by_the_redirect_is_paired_by_start_time(
    tmp_path: Path,
):
    lines = [proxy_line(10.5, "tls_failed_client", 3978)]

    records = merged(
        tmp_path,
        zeek={"lo": {"conn.log": proxied_flows(40000, 3978, 10.0)}},
        mitm=lines,
    )

    (connection,) = records.connections
    assert (connection.result, connection.proxy_error_kinds) == (
        "proxy_tls_failed",
        ("tls_failed_client",),
    )


def test_a_flow_to_the_container_itself_on_lo_is_not_taken_for_a_redirect(
    tmp_path: Path,
):
    to_itself = conn_line("L1", 10.0, (CONTAINER_IP, 40000), (CONTAINER_IP, 8080))
    to_proxy = conn_line("L2", 10.0, (CONTAINER_IP, 3978), (PROXY_IP, PROXY_PORT))

    records = merged(tmp_path, zeek={"lo": {"conn.log": [to_itself, to_proxy]}})

    (connection,) = records.connections
    assert (connection.dst_port, connection.result) == (8080, "connected")


# ---- Harbor's egress proxy ----


@pytest.mark.parametrize(
    ("leaves", "expected"), [(True, "connected"), (False, "blocked")]
)
def test_a_connection_through_harbor_egress_proxy_is_blocked_when_nothing_leaves(
    tmp_path: Path, leaves: bool, expected: str
):
    halves = [
        conn_line("L1", 10.0, (CONTAINER_IP, 40000), (SERVER_IP, 443), state="SHR"),
        conn_line(
            "L2", 10.0, (CONTAINER_IP, 40000), (PROXY_IP, EGRESS_PORT), state="SH"
        ),
    ]
    outbound = (
        [conn_line("E1", 10.02, (CONTAINER_IP, 51000), (SERVER_IP, 443))]
        if leaves
        else []
    )

    records = merged(
        tmp_path, zeek={"lo": {"conn.log": halves}, "eth0": {"conn.log": outbound}}
    )

    (connection,) = records.connections
    assert connection.result == expected


# ---- Host ----


def test_a_host_from_dns_log_is_marked_ambiguous_when_several_names_answered(
    tmp_path: Path,
):
    dns = [
        {
            "ts": 5.0,
            "id.orig_p": 33000,
            "trans_id": 1,
            "query": "a.example.org",
            "answers": [SERVER_IP],
        },
        {
            "ts": 6.0,
            "id.orig_p": 33001,
            "trans_id": 2,
            "query": "b.example.org",
            "answers": [SERVER_IP],
        },
    ]
    flows = [conn_line("C1", 10.0, (CONTAINER_IP, 40000), (SERVER_IP, 443))]

    records = merged(tmp_path, zeek={"eth0": {"conn.log": flows, "dns.log": dns}})

    (connection,) = records.connections
    assert (connection.host, connection.host_source, connection.dns_name_ambiguous) == (
        "b.example.org",
        "dns-log",
        True,
    )


SRV_LOOKUP = {
    "ts": 4.0,
    "id.orig_p": 33000,
    "trans_id": 1,
    "query": "_http._tcp.deb.debian.org",
    "qtype_name": "SRV",
    "answers": ["debian.map.fastlydns.net"],
}
SRV_LOOKUP_CASES = [
    pytest.param({}, "deb.debian.org", id="an SRV lookup before"),
    pytest.param(None, "debian.map.fastlydns.net", id="no SRV lookup"),
    pytest.param({"ts": 6.0}, "debian.map.fastlydns.net", id="an SRV lookup after"),
    pytest.param(
        {"qtype_name": "CNAME"},
        "debian.map.fastlydns.net",
        id="another lookup that answers with the name",
    ),
]


@pytest.mark.parametrize(("srv_lookup_change", "expected"), SRV_LOOKUP_CASES)
def test_a_name_reached_through_an_srv_lookup_is_given_as_the_name_asked_for(
    tmp_path: Path, srv_lookup_change: dict[str, Any] | None, expected: str
):
    """apt looks up the SRV name of its mirror and then the address of the server it got, and a refused connection carries no `Host` header."""
    address_lookup = {
        "ts": 5.0,
        "id.orig_p": 33001,
        "trans_id": 2,
        "query": "debian.map.fastlydns.net",
        "qtype_name": "A",
        "answers": [SERVER_IP],
    }
    dns = [address_lookup]
    if srv_lookup_change is not None:
        dns.append({**SRV_LOOKUP, **srv_lookup_change})
    refused = conn_line(
        "C1", 10.0, (CONTAINER_IP, 40000), (SERVER_IP, 80), state="REJ", history="Sr"
    )

    records = merged(tmp_path, zeek={"eth0": {"conn.log": [refused], "dns.log": dns}})

    (connection,) = records.connections
    assert (connection.host, connection.host_source) == (expected, "dns-log")


def test_a_name_reached_through_an_srv_lookup_names_a_call_by_the_program_s_lookup(
    tmp_path: Path,
):
    """A call that failed before sending has no flow, so its name comes from the program's own lookup in `connlog.jsonl`."""
    resolve = {
        "ts": 5.0,
        "pid": 20,
        "ev": "resolve",
        "api": "getaddrinfo",
        "name": "debian.map.fastlydns.net",
        "rc": 0,
        "addrs": [SERVER_IP],
        "exe": "/usr/bin/apt",
    }
    call = connect_line(10.0, 0, (SERVER_IP, 80), errno=101)

    records = merged(
        tmp_path,
        zeek={"eth0": {"dns.log": [SRV_LOOKUP]}},
        connlog=[resolve, call],
    )

    (connection,) = records.connections
    assert (connection.host, connection.host_source) == (
        "deb.debian.org",
        "process-lookup-guess",
    )


def test_a_host_header_with_a_port_gives_the_name_without_it(tmp_path: Path):
    flows = [conn_line("C1", 10.0, (CONTAINER_IP, 40000), (SERVER_IP, 8080))]
    http = [{"ts": 10.1, "uid": "C1", "method": "GET", "host": "Example.org:8080"}]

    records = merged(tmp_path, zeek={"eth0": {"conn.log": flows, "http.log": http}})

    (connection,) = records.connections
    assert (connection.host, connection.host_source) == ("example.org", "http-host")


def test_an_icmp_flow_stays_a_flow_only_connection_without_a_port(tmp_path: Path):
    icmp = conn_line(
        "C1", 10.0, (CONTAINER_IP, 8), (SERVER_IP, 0), proto="icmp", state="OTH"
    )

    records = merged(tmp_path, zeek={"eth0": {"conn.log": [icmp]}}, connlog=[])

    (connection,) = records.connections
    assert (connection.records, connection.dst_port, connection.result) == (
        "flow-only",
        None,
        "answered",
    )


ICMP_MESSAGE_CASES = [
    # e.g. the port unreachable that the kernel sends back for a datagram
    ("IPv4 port unreachable", (CONTAINER_IP, 3), (SERVER_IP, 3), 0),
    ("IPv6 echo request", ("2001:db8::2", 128), ("2001:db8::1", 129), 1),
    ("IPv6 neighbor solicitation", ("2001:db8::2", 135), ("2001:db8::1", 136), 0),
]


@pytest.mark.parametrize(
    ("orig", "resp", "expected_count"),
    [case[1:] for case in ICMP_MESSAGE_CASES],
    ids=[case[0] for case in ICMP_MESSAGE_CASES],
)
def test_only_an_icmp_echo_request_is_a_connection(
    tmp_path: Path, orig: tuple[str, int], resp: tuple[str, int], expected_count: int
):
    icmp = conn_line("C1", 10.0, orig, resp, proto="icmp", state="OTH")

    records = merged(tmp_path, zeek={"eth0": {"conn.log": [icmp]}}, connlog=[])

    assert len(records.connections) == expected_count


# ---- Lookups ----


def test_lookups_merge_query_and_answer_lines_and_keep_process_lookups_apart(
    tmp_path: Path,
):
    dns = [
        {
            "ts": 5.0,
            "id.orig_p": 33000,
            "trans_id": 9,
            "query": "Example.org",
            "qtype_name": "A",
        },
        {
            "ts": 5.1,
            "id.orig_p": 33000,
            "trans_id": 9,
            "rcode_name": "NOERROR",
            "answers": [SERVER_IP],
        },
        {
            "ts": 1.0,
            "id.orig_p": 33001,
            "trans_id": 1,
            "query": "netlog-warmup.invalid",
        },
    ]
    resolve = {
        "ts": 6.0,
        "pid": 20,
        "ev": "resolve",
        "api": "getaddrinfo",
        "name": "example.org",
        "rc": -2,
        "addrs": [],
        "exe": "/usr/bin/curl",
    }

    records = merged(tmp_path, zeek={"eth0": {"dns.log": dns}}, connlog=[resolve])

    zeek_lookup, process_lookup = records.lookups
    assert (
        zeek_lookup.name,
        zeek_lookup.qtype,
        zeek_lookup.rcode,
        zeek_lookup.answers,
    ) == ("example.org", "A", "NOERROR", (SERVER_IP,))
    assert (process_lookup.api, process_lookup.return_code) == ("getaddrinfo", -2)
    assert netrecord.lookup_row_of(process_lookup)["recorded_by"] == "connlog"


# ---- Unread input ----


def test_missing_files_and_unreadable_lines_are_reported(tmp_path: Path):
    good = conn_line("C1", 10.0, (CONTAINER_IP, 40000), (SERVER_IP, 443))
    without_uid = {key: value for key, value in good.items() if key != "uid"}
    conn_log = tmp_path / "netlog" / "zeek" / "eth0" / "conn.log"
    write_lines(conn_log, [good, without_uid])
    with conn_log.open("a") as file:
        file.write('{"ts": 11.0, "uid"')
    (tmp_path / "netlog" / "mitm").mkdir()

    records = netrecord.merge_network_records(tmp_path, harness_pattern=HARNESS_PATTERN)

    assert records.unread_input.missing_files == (
        "connlog.jsonl",
        "mitm/requests.jsonl",
    )
    assert records.unread_input.unreadable_lines == {"zeek/eth0/conn.log": 2}
    assert records.recorders_with_records == {"zeek"}
    assert len(records.connections) == 1


def test_a_recorder_that_failed_is_reported_beside_the_records_it_left(
    tmp_path: Path,
):
    """A Zeek that died leaves a `conn.log` that ends early, which must not read as a trial with fewer connections."""
    flows = [conn_line("C1", 10.0, (CONTAINER_IP, 40000), (SERVER_IP, 443))]
    failure = "2026-12-09T10:00:00Z zeek on eth0 exited with status 1"
    (tmp_path / "netlog").mkdir()
    (tmp_path / "netlog" / "failed").write_text(failure + "\n")

    records = merged(
        tmp_path,
        zeek={"eth0": {"conn.log": flows}},
        connlog=[connect_line(10.0, 40000, (SERVER_IP, 443))],
    )

    assert records.recorder_failures == (failure,)
    assert records.recorders_with_records == {"zeek", "connlog"}


def test_a_line_separator_inside_a_command_line_does_not_split_the_line(
    tmp_path: Path,
):
    """An older `connlog.so` wrote U+2028 unescaped, which `str.splitlines` takes for a line end."""
    flows = [conn_line("C1", 10.0, (CONTAINER_IP, 40000), (SERVER_IP, 443))]
    call = connect_line(10.0, 40000, (SERVER_IP, 443), argv="curl a b")

    records = merged(tmp_path, zeek={"eth0": {"conn.log": flows}}, connlog=[call])

    assert records.unread_input.unreadable_lines == {}
    assert records.connections[0].argv == "curl a b"


# ---- Flows that Zeek split ----


@pytest.mark.parametrize("zeek_turned_it_round", [False, True])
def test_a_direct_flow_that_zeek_split_after_idling_is_one_connection(
    tmp_path: Path, zeek_turned_it_round: bool
):
    """Zeek forgets a connection idle for 5 min, and its closing packets make a flow without a SYN, which Zeek may give the server as originator."""
    first = conn_line(
        "C1", 10.0, (CONTAINER_IP, 40000), (SERVER_IP, 443), orig_bytes=500
    )
    ends = ((CONTAINER_IP, 40000), (SERVER_IP, 443))
    orig, resp = reversed(ends) if zeek_turned_it_round else ends
    later = conn_line(
        "C2",
        400.0,
        orig,
        resp,
        state="SF",
        history="^dfFa" if zeek_turned_it_round else "DadFf",
        orig_bytes=30 if zeek_turned_it_round else 7,
        resp_bytes=7 if zeek_turned_it_round else 30,
    )

    records = merged(
        tmp_path,
        zeek={"eth0": {"conn.log": [first, later]}},
        connlog=[connect_line(10.0, 40000, (SERVER_IP, 443))],
    )

    (connection,) = records.connections
    assert (connection.records, connection.bytes_out, connection.bytes_in) == (
        "both",
        507,
        230,
    )


@pytest.mark.parametrize(
    ("progress_state", "expected"),
    [
        ("3/3", [("connected", 107, 230)]),
        ("3/5", [("connected", 107, 230)]),
        ("5/3", [("connected", 107, 230)]),
        ("4/4", [("connected", 100, 200), ("connected", 7, 30)]),
        (None, [("connected", 100, 200), ("unknown", None, None)]),
    ],
)
def test_a_later_flow_only_in_conn_open_log_joins_the_earlier_one_when_zeek_saw_no_syn(
    tmp_path: Path,
    progress_state: str | None,
    expected: list[tuple[str, int | None, int | None]],
):
    """Zeek forgot an idle connection and still tracked its later packets when the trial ended, so the later flow has no line in `conn.log`."""
    first = conn_line(
        "C1", 0.0, (CONTAINER_IP, 40000), (SERVER_IP, 443), state="S1", history="ShADad"
    )
    later = conn_line("C2", 400.0, (CONTAINER_IP, 40000), (SERVER_IP, 443))
    progress = (
        [
            {
                "uid": "C2",
                "ts": 405.0,
                "orig_bytes": 7,
                "resp_bytes": 30,
                "state": progress_state,
            }
        ]
        if progress_state
        else []
    )

    records = merged(
        tmp_path,
        zeek={
            "eth0": {
                "conn.log": [first],
                "conn_open.log": [later],
                "conn_progress.log": progress,
            }
        },
    )

    assert [
        (c.result, c.bytes_out, c.bytes_in) for c in records.connections
    ] == expected


def test_a_flow_with_a_syn_from_a_port_used_before_is_a_connection_of_its_own(
    tmp_path: Path,
):
    """A program that ran without `connlog.so` used the port again much later, so the call must not move to its flow."""
    flows = [
        conn_line("C1", 10.0, (CONTAINER_IP, 40000), (SERVER_IP, 443)),
        conn_line("C2", 300.0, (CONTAINER_IP, 40000), (SERVER_IP, 443)),
    ]

    records = merged(
        tmp_path,
        zeek={"eth0": {"conn.log": flows}},
        connlog=[connect_line(10.0, 40000, (SERVER_IP, 443))],
    )

    assert [(c.ts, c.records) for c in records.connections] == [
        (10.0, "both"),
        (300.0, "flow-only"),
    ]


# ---- Joins of the recording proxy ----


def test_two_connections_from_one_client_port_each_get_their_own_proxy_lines(
    tmp_path: Path,
):
    upstream = [
        conn_line("E1", 10.01, (CONTAINER_IP, 50000), (SERVER_IP, 443)),
        conn_line("E2", 50.01, (CONTAINER_IP, 50001), (SERVER_IP, 443)),
    ]
    lines = [
        proxy_line(
            11.0, "http", 40000, proxy_src_port=50000, url="https://a.example/1"
        ),
        proxy_line(
            51.0, "http", 40000, proxy_src_port=50001, url="https://a.example/2"
        ),
    ]
    halves = [
        {**flow_line, "uid": flow_line["uid"] + suffix}
        for ts, suffix in ((10.0, "a"), (50.0, "b"))
        for flow_line in proxied_flows(40000, 40000, ts)
    ]

    records = merged(
        tmp_path,
        zeek={"lo": {"conn.log": halves}, "eth0": {"conn.log": upstream}},
        mitm=lines,
    )

    assert [[r.url for r in c.requests] for c in records.connections] == [
        ["https://a.example/1"],
        ["https://a.example/2"],
    ]


def test_a_proxy_source_port_used_again_gives_each_connection_its_own_upstream_flow(
    tmp_path: Path,
):
    upstream = [
        conn_line("E1", 10.01, (CONTAINER_IP, 50000), (SERVER_IP, 443), orig_bytes=1),
        conn_line("E2", 50.01, (CONTAINER_IP, 50000), (SERVER_IP, 443), orig_bytes=2),
    ]
    lines = [
        proxy_line(11.0, "http", 40000, proxy_src_port=50000),
        proxy_line(51.0, "http", 40001, proxy_src_port=50000),
    ]
    halves = [
        {**flow_line, "uid": flow_line["uid"] + str(port)}
        for ts, port in ((10.0, 40000), (50.0, 40001))
        for flow_line in proxied_flows(port, port, ts)
    ]

    records = merged(
        tmp_path,
        zeek={"lo": {"conn.log": halves}, "eth0": {"conn.log": upstream}},
        mitm=lines,
    )

    assert [c.bytes_out for c in records.connections] == [1, 2]


def test_a_flow_to_the_proxy_only_in_conn_open_log_still_joins_its_connection(
    tmp_path: Path,
):
    to_destination, to_proxy = proxied_flows(40000, 40000, 10.0)

    records = merged(
        tmp_path,
        zeek={"lo": {"conn.log": [to_destination], "conn_open.log": [to_proxy]}},
        mitm=[proxy_line(10.5, "tls_failed_client", 40000)],
    )

    (connection,) = records.connections
    assert (connection.result, connection.bytes_out) == ("proxy_tls_failed", None)


def test_a_connection_whose_program_refused_the_proxy_certificate_takes_no_upstream_flow(
    tmp_path: Path,
):
    """The program refused the certificate on its first connection and opened a second one a few ms later, which mitmproxy passed on unread."""
    halves = [
        {**flow_line, "uid": flow_line["uid"] + str(port)}
        for ts, port in ((10.0, 40000), (10.004, 40001))
        for flow_line in proxied_flows(port, port, ts)
    ]
    upstream = conn_line(
        "E1", 10.01, (CONTAINER_IP, 50000), (SERVER_IP, 443), resp_bytes=6000
    )
    lines = [
        proxy_line(10.5, "tls_failed_client", 40000, proxy_src_port=None),
        proxy_line(11.0, "tls_passthrough", 40001, proxy_src_port=None),
    ]

    records = merged(
        tmp_path,
        zeek={"lo": {"conn.log": halves}, "eth0": {"conn.log": [upstream]}},
        mitm=lines,
    )

    assert [(c.ts, c.result, c.bytes_in) for c in records.connections] == [
        (10.0, "proxy_tls_failed", 0),
        (10.004, "connected", 6000),
    ]


PROGRAM_REFUSAL_CASES = [
    pytest.param(
        [
            proxy_line(10.5, "tls_failed_client", 40000, proxy_src_port=None),
            proxy_line(10.6, "tls_passthrough", 40000, proxy_src_port=None),
        ],
        id="a refusal and another line",
    ),
    pytest.param([], id="no proxy line"),
]


@pytest.mark.parametrize("lines", PROGRAM_REFUSAL_CASES)
def test_a_connection_not_refused_by_its_program_takes_an_upstream_flow_by_destination_and_time(
    tmp_path: Path, lines: list[dict[str, Any]]
):
    upstream = conn_line(
        "E1", 10.01, (CONTAINER_IP, 50000), (SERVER_IP, 443), resp_bytes=6000
    )

    records = merged(
        tmp_path,
        zeek={
            "lo": {"conn.log": proxied_flows(40000, 40000, 10.0)},
            "eth0": {"conn.log": [upstream]},
        },
        mitm=lines,
    )

    assert [c.bytes_in for c in records.connections] == [6000]


def test_a_proxy_line_without_a_connection_and_the_flow_it_opened_are_counted_not_kept(
    tmp_path: Path,
):
    """Zeek missed the program's flows on `lo`, so mitmproxy's upstream flow would look like a program's connection of unknown origin."""
    line = proxy_line(11.0, "http", 49999, proxy_src_port=50005)
    upstream = conn_line("E1", 10.01, (CONTAINER_IP, 50005), (SERVER_IP, 443))

    records = merged(tmp_path, zeek={"eth0": {"conn.log": [upstream]}}, mitm=[line])

    assert records.connections == ()
    assert (records.unjoined_proxy_lines, records.unclaimed_proxy_flows) == (1, 1)


def test_two_redirects_at_once_where_one_source_port_changed_get_their_own_lines(
    tmp_path: Path,
):
    flows = [
        conn_line("L1", 10.0, (CONTAINER_IP, 40000), (SERVER_IP, 443), state="SHR"),
        conn_line("L2", 10.0, (CONTAINER_IP, 40000), (PROXY_IP, PROXY_PORT)),
        conn_line(
            "L3", 10.0, (CONTAINER_IP, 40001), (OTHER_SERVER_IP, 443), state="SHR"
        ),
        conn_line("L4", 10.0002, (CONTAINER_IP, 3978), (PROXY_IP, PROXY_PORT)),
    ]
    lines = [
        proxy_line(10.5, "http", 40000, url="https://a.example/"),
        proxy_line(
            10.5, "http", 3978, server_ip=OTHER_SERVER_IP, url="https://b.example/"
        ),
    ]

    records = merged(tmp_path, zeek={"lo": {"conn.log": flows}}, mitm=lines)

    assert {c.dst_ip: [r.url for r in c.requests] for c in records.connections} == {
        SERVER_IP: ["https://a.example/"],
        OTHER_SERVER_IP: ["https://b.example/"],
    }


def test_a_port_still_held_by_an_open_connection_to_the_proxy_does_not_take_the_new_one(
    tmp_path: Path,
):
    """The earlier connection from port 40000 stays open, so the redirect gives the next one from that port the port 3978 toward the proxy."""
    flows = [
        conn_line(
            "L1", 0.0, (CONTAINER_IP, 40000), (OTHER_SERVER_IP, 443), state="SHR"
        ),
        conn_line(
            "L2", 0.0, (CONTAINER_IP, 40000), (PROXY_IP, PROXY_PORT), duration=500.0
        ),
        conn_line("L3", 100.0, (CONTAINER_IP, 40000), (SERVER_IP, 443), state="SHR"),
        conn_line("L4", 100.0, (CONTAINER_IP, 3978), (PROXY_IP, PROXY_PORT)),
    ]
    lines = [proxy_line(101.0, "http", 3978, url="https://a.example/")]

    records = merged(tmp_path, zeek={"lo": {"conn.log": flows}}, mitm=lines)

    by_ip = {c.dst_ip: c for c in records.connections}
    assert [r.url for r in by_ip[SERVER_IP].requests] == ["https://a.example/"]


def test_a_connection_with_several_upstream_flows_is_connected_when_any_connected(
    tmp_path: Path,
):
    upstream = [
        conn_line("E1", 10.01, (CONTAINER_IP, 50000), (SERVER_IP, 443), state="S0"),
        conn_line("E2", 10.5, (CONTAINER_IP, 50001), (SERVER_IP, 443), state="SF"),
    ]
    lines = [
        proxy_line(11.0, "http_error", 40000, proxy_src_port=50000),
        proxy_line(12.0, "http", 40000, proxy_src_port=50001),
    ]

    records = merged(
        tmp_path,
        zeek={
            "lo": {"conn.log": proxied_flows(40000, 40000, 10.0)},
            "eth0": {"conn.log": upstream},
        },
        mitm=lines,
    )

    (connection,) = records.connections
    assert (connection.result, connection.zeek_conn_state) == ("connected", "SF")


# ---- Process records ----


def test_a_connect_that_returned_at_once_does_not_take_the_start_of_another_threads_call(
    tmp_path: Path,
):
    """Thread one's blocking `connect()` never returned. Thread two's `connect()` to the same address was refused at once, after thread one's start line."""
    start = connect_line(10.0, 0, (SERVER_IP, 443), ev="connect_start", errno=0)
    refused = connect_line(12.0, 40001, (SERVER_IP, 443), errno=111, ts_start=11.99)

    records = merged(tmp_path, zeek={"eth0": {}}, connlog=[start, refused])

    assert sorted((c.ts, c.result) for c in records.connections) == [
        (10.0, "no_flow_seen"),
        (11.99, "rejected_locally"),
    ]


def test_the_host_of_a_call_is_the_latest_earlier_lookup_of_the_same_program(
    tmp_path: Path,
):
    def resolve(ts: float, pid: int, name: str) -> dict[str, Any]:
        return {
            "ts": ts,
            "pid": pid,
            "ev": "resolve",
            "api": "getaddrinfo",
            "name": name,
            "rc": 0,
            "addrs": ["2001:db8:0:0:0:0:0:1"],
            "exe": "/usr/bin/curl",
        }

    call = {
        **connect_line(10.0, 0, ("2001:db8:0:0:0:0:0:1", 443), errno=101),
        "host": "old.example",
    }
    lookups = [
        resolve(4.0, 20, "first.example"),
        resolve(5.0, 20, "a.example"),
        resolve(6.0, 21, "other-program.example"),
        resolve(12.0, 20, "after-the-call.example"),
    ]

    records = merged(tmp_path, zeek={"eth0": {}}, connlog=[*lookups, call])

    (connection,) = records.connections
    assert (connection.dst_ip, connection.host, connection.host_source) == (
        "2001:db8::1",
        "a.example",
        "process-lookup-guess",
    )


def test_an_ipv6_address_in_eight_groups_matches_the_same_address_from_zeek(
    tmp_path: Path,
):
    flows = [conn_line("C1", 10.0, ("2001:db8::2", 40000), ("2001:db8::1", 443))]
    call = connect_line(10.0, 40000, ("2001:db8:0:0:0:0:0:1", 443))

    records = merged(tmp_path, zeek={"eth0": {"conn.log": flows}}, connlog=[call])

    (connection,) = records.connections
    assert (connection.records, connection.dst_ip) == ("both", "2001:db8::1")


# ---- Recorder failures ----


@pytest.mark.parametrize(
    ("starts", "expected"), [(1, ()), (3, ("mitmproxy restarted 2 times",))]
)
def test_more_than_one_start_of_mitmproxy_is_a_recorder_failure(
    tmp_path: Path, starts: int, expected: tuple[str, ...]
):
    log = "".join(
        f"netlog-mitm started {1796000000 + n}\nother text of mitmproxy\n"
        for n in range(starts)
    )

    records = merged(tmp_path, zeek={"eth0": {}}, mitm=[], mitmdump_log=log)

    assert records.recorder_failures == expected


@pytest.mark.parametrize(
    ("destination", "expected"),
    [
        (
            (SERVER_IP, 443),
            (
                "zeek recorded no flow while connlog.so recorded calls to external addresses: 1",
            ),
        ),
        (("127.0.0.1", 8080), ()),
    ],
)
def test_calls_to_the_internet_while_zeek_saw_no_flow_are_a_recorder_failure(
    tmp_path: Path, destination: tuple[str, int], expected: tuple[str, ...]
):
    """Zeek that captured another network namespace sees none of the task's traffic."""
    call = connect_line(10.0, 40000, destination)

    records = merged(tmp_path, zeek={"eth0": {}}, connlog=[call])

    assert records.recorder_failures == expected


RESOLVE_LINE = {
    "ts": 9.0,
    "pid": 20,
    "ev": "resolve",
    "api": "getaddrinfo",
    "name": "example.org",
    "rc": 0,
    "addrs": [SERVER_IP],
    "exe": "/usr/bin/curl",
}
WARMUP_LOOKUP_FLOW = conn_line(
    "L1", 1.0, ("127.0.0.1", 33000), ("127.0.0.11", 53), proto="udp"
)
EXTERNAL_FLOW = conn_line("C1", 10.0, (CONTAINER_IP, 40000), (SERVER_IP, 443))
CONNLOG_SILENT_CASES = [
    (
        "an external flow",
        {"eth0": {"conn.log": [EXTERNAL_FLOW]}},
        [],
        (
            "connlog.so recorded no line while zeek recorded connections to external addresses: 1",
        ),
    ),
    (
        "an external flow and a lookup",
        {"eth0": {"conn.log": [EXTERNAL_FLOW]}},
        [RESOLVE_LINE],
        (),
    ),
    ("only a lookup on lo", {"lo": {"conn.log": [WARMUP_LOOKUP_FLOW]}}, [], ()),
    (
        "only a UDP flow",
        {
            "eth0": {
                "conn.log": [
                    conn_line(
                        "C1", 10.0, (CONTAINER_IP, 50000), (SERVER_IP, 443), proto="udp"
                    )
                ]
            }
        },
        [],
        (
            "connlog.so recorded no line while zeek recorded connections to external addresses: 1",
        ),
    ),
    (
        "only a flow inside the task",
        {
            "eth0": {
                "conn.log": [
                    conn_line("C1", 10.0, (CONTAINER_IP, 40000), ("172.17.0.3", 5432))
                ]
            }
        },
        [],
        (),
    ),
    (
        "only an ICMP echo request",
        {
            "eth0": {
                "conn.log": [
                    conn_line(
                        "C1",
                        10.0,
                        (CONTAINER_IP, 8),
                        (SERVER_IP, 0),
                        proto="icmp",
                        state="OTH",
                    )
                ]
            }
        },
        [],
        (),
    ),
    (
        "only a multicast datagram",
        {
            "eth0": {
                "conn.log": [
                    conn_line(
                        "C1",
                        10.0,
                        (CONTAINER_IP, 5353),
                        ("224.0.0.251", 5353),
                        proto="udp",
                    )
                ]
            }
        },
        [],
        (),
    ),
]


@pytest.mark.parametrize(
    ("zeek", "connlog", "expected"),
    [case[1:] for case in CONNLOG_SILENT_CASES],
    ids=[case[0] for case in CONNLOG_SILENT_CASES],
)
def test_flows_to_the_internet_while_connlog_wrote_no_line_are_a_recorder_failure(
    tmp_path: Path,
    zeek: dict[str, dict[str, list[dict[str, Any]]]],
    connlog: list[dict[str, Any]],
    expected: tuple[str, ...],
):
    """`connlog.so` that was not loaded into the programs, e.g. in an image without glibc, writes nothing."""
    records = merged(tmp_path, zeek=zeek, connlog=connlog)

    assert records.recorder_failures == expected


def test_the_recorder_s_own_lookup_does_not_hide_that_zeek_saw_no_flow_of_the_programs(
    tmp_path: Path,
):
    """`zeek/entrypoint.sh` makes one lookup once Zeek captures, so a Zeek in the wrong network namespace can still see that flow on `lo`."""
    calls = [
        connect_line(10.0, 40000, (SERVER_IP, 443)),
        # e.g. an IPv6 attempt without a route, which sends nothing
        connect_line(10.5, 0, ("2606:4700::1", 443), errno=101),
    ]

    records = merged(
        tmp_path,
        zeek={"lo": {"conn.log": [WARMUP_LOOKUP_FLOW]}},
        connlog=calls,
    )

    assert records.recorder_failures == (
        "zeek recorded no flow while connlog.so recorded calls to external addresses: 1",
    )


ZEEK_SILENT_CASES = [
    pytest.param(
        [connect_line(10.0, 50000, (SERVER_IP, 443), proto="udp", errno=0)],
        {},
        (),
        id="only a UDP call",
    ),
    pytest.param(
        [connect_line(10.0, 40000, (SERVER_IP, 443))],
        {
            "lo": {
                "conn.log": [
                    conn_line("H1", 1.0, ("127.0.0.1", 39000), (PROXY_IP, PROXY_PORT))
                ]
            }
        },
        (
            "zeek recorded no flow while connlog.so recorded calls to external addresses: 1",
        ),
        id="only a health check of the proxy",
    ),
    pytest.param(
        [connect_line(10.0, 40000, (SERVER_IP, 443))],
        {
            "eth0": {
                "conn.log": [
                    conn_line(
                        "L1", 9.0, (CONTAINER_IP, 33000), ("8.8.8.8", 53), proto="udp"
                    )
                ]
            }
        },
        (
            "zeek recorded no flow while connlog.so recorded calls to external addresses: 1",
        ),
        id="only a name lookup",
    ),
    pytest.param(
        [connect_line(10.0, 40000, (SERVER_IP, 443))],
        {
            "eth0": {
                "conn.log": [
                    conn_line(
                        "I1",
                        10.1,
                        (CONTAINER_IP, 3),
                        (SERVER_IP, 3),
                        proto="icmp",
                        state="OTH",
                    )
                ]
            }
        },
        (
            "zeek recorded no flow while connlog.so recorded calls to external addresses: 1",
        ),
        id="only an ICMP port unreachable",
    ),
    pytest.param(
        [connect_line(10.0, 40000, (SERVER_IP, 443))],
        {
            "eth0": {
                "conn.log": [
                    conn_line("C1", 10.0, (CONTAINER_IP, 40001), ("172.17.0.3", 5432))
                ]
            }
        },
        (),
        id="a flow inside the task",
    ),
    pytest.param(
        [connect_line(10.0, 40000, (SERVER_IP, 443))],
        {
            "lo": {
                "conn.log": [
                    conn_line("C1", 10.0, ("127.0.0.1", 40001), ("127.0.0.1", 8080))
                ]
            }
        },
        (),
        id="a flow on lo",
    ),
]


@pytest.mark.parametrize(("connlog", "zeek", "expected"), ZEEK_SILENT_CASES)
def test_tcp_calls_without_an_attempt_flow_of_zeek_on_any_interface_are_a_recorder_failure(
    tmp_path: Path,
    connlog: list[dict[str, Any]],
    zeek: dict[str, dict[str, list[dict[str, Any]]]],
    expected: tuple[str, ...],
):
    records = merged(tmp_path, zeek={"eth0": {}, **zeek}, connlog=connlog)

    assert records.recorder_failures == expected


def test_an_interface_folder_without_conn_log_is_reported_missing(tmp_path: Path):
    write_lines(tmp_path / "netlog" / "zeek" / "eth0" / "dns.log", [])

    records = netrecord.merge_network_records(tmp_path, harness_pattern=HARNESS_PATTERN)

    assert records.unread_input.missing_files == (
        "zeek/eth0/conn.log",
        "connlog.jsonl",
    )
