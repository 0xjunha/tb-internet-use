"""Merge the network records of one trial into one row per connection attempt and one row per name lookup.

The recorders write their files under `<artifacts>/netlog/`.

| File | Recorder | One line is |
|---|---|---|
| `zeek/<interface>/conn.log` | Zeek | A flow that ended |
| `zeek/<interface>/conn_open.log`, `conn_progress.log` | Zeek | The start of a flow, and its state every 5 s while Zeek tracks it |
| `zeek/<interface>/dns.log`, `ssl.log`, `http.log` | Zeek | A DNS message, a TLS handshake, an HTTP request |
| `connlog.jsonl` | `connlog.so` | A `connect()` call or the start of a blocking one, a `sendto()` to a new destination, a libc name lookup |
| `mitm/requests.jsonl` | mitmproxy, optional | A request, a passed-on connection or a failure of one connection through the proxy |
| `mitm/mitmdump.log` | `proxy/entrypoint.sh` and mitmproxy, optional | A start of mitmproxy, `netlog-mitm started <epoch seconds>`, among mitmproxy's own messages |
| `failed` | `zeek/entrypoint.sh`, only on failure | A recorder that did not start or that stopped |

A missing file of a recorder and lines that cannot be read are counted in `UnreadInput`, so that a trial without `connlog.jsonl` does not look like one where no program was identified.

    python3 netlog/netrecord.py <trial>/artifacts <out-dir> --harness-pattern '^(\\S*/)?claude(\\s|$)'
"""

import argparse
import ipaddress
import json
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from enum import Enum, StrEnum
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

LOOPBACK_INTERFACE = "lo"
# Docker's embedded resolver, which a container reaches on a rewritten port.
DOCKER_RESOLVER_IP = "127.0.0.11"
NAME_LOOKUP_PORT = 53
# The ICMP type of an echo request, as `ping` sends, for IPv4 and IPv6. Zeek writes the type of an ICMP flow as the originator's port.
ICMP_ECHO_REQUEST_TYPE = 8
ICMPV6_ECHO_REQUEST_TYPE = 128
# The name that `zeek/entrypoint.sh` looks up once to check that Zeek captures.
RECORDER_WARMUP_NAME = "netlog-warmup.invalid"
# The `errno` of a non-blocking `connect()` on Linux, whose handshake goes on after the call returns.
LINUX_EINPROGRESS = 115
# The `errno` values on Linux of a `connect()` on a socket that is already connected and one whose handshake is still going on.
LINUX_EISCONN = 106
LINUX_EALREADY = 114
# Linux resends an unanswered SYN 6 times by default (`net.ipv4.tcp_syn_retries`) and gives up 127 s after the first. Zeek reports each resend after the first has timed out, so the reports of one attempt fall within this many seconds of the first.
SYN_RESEND_SPAN_SECONDS = 130.0
# Two records of one moment differ by up to this many seconds, e.g. the two halves of a connection that a local proxy took over, a `connect()` and the SYN it sent, or a proxy's connection and the upstream one it opened. On the 30 recorded trials of 2026-12-08 the largest difference was 82 ms.
SAME_MOMENT_TOLERANCE_SECONDS = 1.0
# Letters of a SYN in Zeek's `history`, sent by the originator in upper case and by the responder in lower case, `S` without and `H` with ACK.
ZEEK_HISTORY_SYN_LETTERS = frozenset("SsHh")
# Written by `zeek/entrypoint.sh` under `netlog/` when a recorder did not start or stopped.
RECORDER_FAILURES_FILE_NAME = "failed"
# The start of the line that `proxy/entrypoint.sh` writes to `mitm/mitmdump.log` each time it starts mitmproxy.
MITMPROXY_START_LINE_PREFIX = "netlog-mitm started "
CONNECTIONS_FILE_NAME = "connections.jsonl"
LOOKUPS_FILE_NAME = "lookups.jsonl"


class Recorder(StrEnum):
    """Recorders whose files `merge_network_records` reads, as named in `NetworkRecords.recorders_with_records`."""

    ZEEK = "zeek"
    CONNLOG = "connlog"
    MITMPROXY = "mitmproxy"


class LocalProxy(Enum):
    """Local proxies that take over outbound connections of the task container, by the address each listens on.

    The task container's rules redirect a connection to the proxy, so on `lo` Zeek sees it as two flows with one source port, one toward the destination the program asked for and one to the proxy.
    """

    # mitmproxy of `proxy/`.
    RECORDING = ("127.0.0.1", 61080)
    # Harbor's egress proxy `gost`, which Harbor adds on local Docker for a task with a restricted network. The port is `GOST_PORT` in Harbor 0.28.0, `harbor/environments/docker/harbor-docker-egress-control-sidecar/bin/network-policy`.
    HARBOR_EGRESS = ("127.0.0.1", 12345)


class ConnectionResult(StrEnum):
    """Results of a connection attempt as far as the records show, written to `connections.jsonl`."""

    # The handshake completed.
    CONNECTED = "connected"
    # Accepted, then reset after the program's first bytes with nothing sent back. Modal's egress policy refuses a TLS connection to a host off its allowlist this way, after reading the name.
    RESET_WITHOUT_REPLY = "reset_without_reply"
    REFUSED = "refused"
    # A SYN that got no reply.
    NO_ANSWER = "no_answer"
    # A flow other than TCP to which the destination sent something back.
    ANSWERED = "answered"
    # A flow other than TCP to which nothing came back.
    SENT = "sent"
    # Harbor's egress proxy took the connection and no flow to the destination left the container.
    BLOCKED = "blocked"
    # The program refused mitmproxy's certificate and mitmproxy opened no upstream flow.
    PROXY_TLS_FAILED = "proxy_tls_failed"
    # mitmproxy took the connection and no upstream flow of it was found.
    NO_UPSTREAM = "no_upstream"
    # `connect()` failed without a packet, e.g. with `ENETUNREACH`.
    REJECTED_LOCALLY = "rejected_locally"
    # `connlog.so` has the call and Zeek has no flow of it.
    NO_FLOW_SEEN = "no_flow_seen"
    # Zeek's state does not tell, e.g. `OTH` for traffic whose start Zeek did not see. The state is kept beside it.
    UNKNOWN = "unknown"


# Results of the `conn_state` values of a TCP flow in Zeek's `conn.log`. A state not here, e.g. `OTH` or `SHR`, means that Zeek did not see the start of the flow, so the result is unknown.
CONNECTION_RESULT_OF_TCP_CONN_STATE = {
    "SF": ConnectionResult.CONNECTED,
    "S1": ConnectionResult.CONNECTED,
    "S2": ConnectionResult.CONNECTED,
    "S3": ConnectionResult.CONNECTED,
    "RSTO": ConnectionResult.CONNECTED,
    "RSTR": ConnectionResult.CONNECTED,
    "REJ": ConnectionResult.REFUSED,
    "S0": ConnectionResult.NO_ANSWER,
    "SH": ConnectionResult.NO_ANSWER,
    "RSTOS0": ConnectionResult.NO_ANSWER,
}
# Zeek's TCP endpoint states in `conn_progress.log`, see `TCP_SYN_SENT` and the others in Zeek's `init-bare.zeek`.
TCP_INACTIVE, TCP_SYN_SENT, TCP_ESTABLISHED, TCP_CLOSED = "0", "1", "4", "5"
# The state of an endpoint whose traffic began without a SYN that Zeek saw.
TCP_PARTIAL = "3"


class Origin(StrEnum):
    """Senders of a connection, told apart by the parent chain of the program in `connlog.jsonl` and, for `SETUP`, by start times in `summarize.py`."""

    # A program that started before the harness did, e.g. `apt-get` or the installer of the harness.
    SETUP = "setup"
    # The harness process itself, e.g. `claude`.
    HARNESS = "harness"
    # A program that the harness started, directly or in its session.
    TOOL = "tool"
    # A program with no tie to the harness.
    OTHER = "other"
    # No program on record for the connection.
    UNKNOWN = "unknown"


class HostSource(StrEnum):
    """Records that a host name of a connection comes from, in the order `host_of` tries them."""

    # The server name of the TLS handshake in `ssl.log`.
    TLS_SERVER_NAME = "tls-sni"
    # The `Host` header of a request in `http.log`.
    HTTP_HOST = "http-host"
    # The latest lookup in `dns.log` that answered with the address before the connection began. A guess, since several names can share an address. A name reached through an SRV lookup is given as the name that was asked for, see `name_asked_for`.
    ZEEK_NAME_LOOKUP = "dns-log"
    # The latest libc lookup of the same program in `connlog.jsonl` that answered with the address before the call. A guess, since the program may have looked up several names with that address. A name reached through an SRV lookup is given as the name that was asked for, see `name_asked_for`.
    PROCESS_NAME_LOOKUP = "process-lookup-guess"


class ConnectionRecords(StrEnum):
    """Recorders whose records hold a connection, written as `records`."""

    BOTH = "both"
    FLOW_ONLY = "flow-only"
    PROCESS_ONLY = "process-only"


class Scope(StrEnum):
    """Kinds of destination address, written as `scope`."""

    LOOPBACK = "loopback"
    # A private or link-local address, e.g. another container of the task.
    TASK_INTERNAL = "task-internal"
    EXTERNAL = "external"


class ProcessCall(StrEnum):
    """Calls that `connlog.so` writes a line for, as named in its `ev` field."""

    # The start of a blocking `connect()`, written before the call. Without a `connect` line after it, the program ended before the call returned.
    CONNECT_START = "connect_start"
    CONNECT = "connect"
    # The first `sendto()` of a socket to a destination.
    SENDTO = "sendto"


class ProxyLineKind(StrEnum):
    """Kinds of mitmproxy lines in `requests.jsonl`, see `proxy/mitm_log.py`."""

    # A request with a response.
    HTTP = "http"
    # A request without a response.
    HTTP_ERROR = "http_error"
    TLS_FAILED_CLIENT = "tls_failed_client"
    TLS_FAILED_SERVER = "tls_failed_server"
    SERVER_CONNECT_ERROR = "server_connect_error"
    # A connection passed on unread, since the program had refused the proxy's certificate before.
    TLS_PASSTHROUGH = "tls_passthrough"
    # A connection that was not HTTP, passed on unread.
    TCP = "tcp"
    # A failure of the proxy's own code to close a connection, written only by the addon of the trials of 2026-12-08.
    DROP_FAILED = "drop_failed"


# Kinds of mitmproxy lines that report a failure, written as `proxy_error_kinds`.
PROXY_ERROR_KINDS = frozenset(
    {
        ProxyLineKind.HTTP_ERROR,
        ProxyLineKind.TLS_FAILED_CLIENT,
        ProxyLineKind.TLS_FAILED_SERVER,
        ProxyLineKind.SERVER_CONNECT_ERROR,
        ProxyLineKind.DROP_FAILED,
    }
)


class UnreadableLineError(Exception):
    """Raised by the field readers for a line that is no JSON object or lacks a field, and caught only by `records_from_lines`, so that a mistake in a converter is not counted as bad input."""


@dataclass(frozen=True)
class UnreadInput:
    """Input of a trial that `merge_network_records` could not read, so that a gap in the records is reported instead of hidden."""

    # Paths under `netlog/` of files that a recorder should have left, e.g. `connlog.jsonl`.
    missing_files: tuple[str, ...] = ()
    # Lines that are no JSON object or lack a field, by path under `netlog/`.
    unreadable_lines: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class ZeekFlow:
    """A flow as Zeek saw it on one interface, read from `conn.log` or, for a flow without a line there, from `conn_open.log` and `conn_progress.log`."""

    interface: str
    uid: str
    ts: float
    # The end in `conn.log`. None for a flow without a line there, which was still open when the trial ended.
    last_seen_ts: float | None
    proto: str
    orig_ip: str
    orig_port: int
    resp_ip: str
    resp_port: int
    # The `conn_state` of `conn.log`, None for a flow without a line there.
    conn_state: str | None
    # The `history` of `conn.log`, e.g. `ShADadFf`, None for a flow without a line there.
    history: str | None
    # The endpoint states of the last `conn_progress.log` line as `<originator>/<responder>`, e.g. `1/0` for a SYN without reply, for a flow without a `conn.log` line.
    progress_state: str | None
    # None where Zeek gave no count.
    orig_bytes: int | None
    resp_bytes: int | None
    resp_pkts: int | None
    tls_server_name: str | None
    # The `Host` header of the first request other than `CONNECT` in `http.log`.
    http_host: str | None

    @property
    def key(self) -> tuple[str, str]:
        return (self.interface, self.uid)


@dataclass(frozen=True)
class ZeekDnsLine:
    """A line of Zeek's `dns.log`, which holds a query, an answer or both."""

    ts: float
    client_port: int
    trans_id: int | None
    query: str | None
    qtype: str | None
    rcode: str | None
    answers: tuple[str, ...]


@dataclass(frozen=True)
class ZeekNameLookup:
    """A DNS exchange in `dns.log`, merged from its query and answer lines, written to `lookups.jsonl`."""

    ts: float
    name: str
    qtype: str | None
    rcode: str | None
    answers: tuple[str, ...]


@dataclass(frozen=True)
class ProcessNameLookup:
    """A libc name lookup of a program in `connlog.jsonl`, written to `lookups.jsonl`."""

    ts: float
    name: str
    # The libc function, e.g. `getaddrinfo`.
    api: str
    # What the function returned, e.g. an `EAI_` code of `getaddrinfo`.
    return_code: int
    answers: tuple[str, ...]
    exe: str
    pid: int


@dataclass(frozen=True)
class ProcessAncestor:
    """A parent, grandparent and so on of a program in `connlog.jsonl`, nearest first."""

    pid: int
    argv: str
    # When the process was created, in the clock of `ProcessEvent.proc_start`. None in lines of older `connlog.so`, which did not write it.
    proc_start: float | None


@dataclass(frozen=True)
class ProcessEvent:
    """A line of `connlog.jsonl` about a `connect()` or a first `sendto()` of a program, with the start of a blocking `connect()` taken from its start line."""

    call: ProcessCall
    # When the line was written, i.e. when the call returned, or for `CONNECT_START` when it began.
    ts: float
    # When a `connect()` began, from its `connect` line or from its `connect_start` line.
    ts_start: float | None
    proto: str
    dst_ip: str
    dst_port: int
    # None for a call that never returned. Its `connect_start` line holds the source port before the call, which is 0 unless the program bound the socket, and is not read.
    src_port: int | None
    # None for a call that never returned.
    return_code: int | None
    errno: int | None
    pid: int
    sid: int | None
    proc_start: float | None
    exe: str
    argv: str
    ancestors: tuple[ProcessAncestor, ...]

    @property
    def start_ts(self) -> float:
        return self.ts if self.ts_start is None else self.ts_start


# The pid, process start, protocol, source port, destination address and destination port of a call, see `socket_key_of`.
SocketKey = tuple[int, float | None, str, int, str, int]


@dataclass(frozen=True)
class ProxyLine:
    """A line of mitmproxy's `requests.jsonl` about one connection through the proxy."""

    # Written when the response ended, the connection failed or the connection ended.
    ts: float
    kind: ProxyLineKind
    # The program's source port, which the flows of the connection on `lo` have too.
    client_port: int | None
    server_ip: str | None
    server_port: int | None
    # The source port of mitmproxy's upstream connection.
    proxy_src_port: int | None
    method: str | None
    url: str | None
    status: int | None
    resp_bytes: int | None


@dataclass(frozen=True)
class RecorderRecords[T]:
    """Records that one recorder left, as read by `read_zeek_records`, `read_process_records` or `read_proxy_lines`."""

    # Whether the recorder's folder or file exists.
    found: bool
    records: tuple[T, ...]
    unread_input: UnreadInput


@dataclass(frozen=True)
class Attempt:
    """A connection attempt as the flows show it, with what the proxies add, before the process record is joined."""

    # The flow the program opened, toward the destination it asked for.
    flow: ZeekFlow
    # The local proxy that took the connection over.
    proxy: LocalProxy | None = None
    # The half of a redirected connection that goes to the proxy and carries the program's bytes. None when Zeek counted it in an earlier flow of the same source port.
    to_proxy: ZeekFlow | None = None
    # The flows that left the container toward the destination for this connection.
    upstream_flows: tuple[ZeekFlow, ...] = ()
    # mitmproxy's upstream flows that Harbor's egress proxy took over on `lo`, for a connection through both proxies.
    egress_legs: tuple[ZeekFlow, ...] = ()
    proxy_lines: tuple[ProxyLine, ...] = ()


@dataclass(frozen=True)
class ProcessTree:
    """Parent chains and harness sessions of the programs in `connlog.jsonl`, used by `origin_of` to tell the harness's tools from other programs."""

    harness_pattern: re.Pattern[str]
    # The longest chain of ancestors that any line shows above a pid.
    ancestors_by_pid: Mapping[int, tuple[ProcessAncestor, ...]]
    # Sessions of the harness process. A background job whose parent has exited no longer shows the harness in its chain, but keeps the session.
    harness_session_ids: frozenset[int]


@dataclass(frozen=True)
class Connection:
    """A connection attempt with its destination, result and sender, one line of `connections.jsonl`."""

    ts: float
    proto: str
    dst_ip: str
    # None for ICMP, whose type and code Zeek writes in the port fields.
    dst_port: int | None
    scope: Scope
    result: ConnectionResult
    records: ConnectionRecords
    origin: Origin
    host: str | None = None
    host_source: HostSource | None = None
    # Several names answered with the address in `dns.log`, so the name may be the wrong one.
    dns_name_ambiguous: bool = False
    # The Zeek state behind the result, from the flow that decided it.
    zeek_conn_state: str | None = None
    zeek_progress_state: str | None = None
    # None where Zeek gave no count or saw no flow.
    bytes_out: int | None = None
    bytes_in: int | None = None
    # mitmproxy's lines of kind `http` on the connection.
    requests: tuple[ProxyLine, ...] = ()
    # Kinds of mitmproxy lines that report a failure, e.g. `tls_failed_client`.
    proxy_error_kinds: tuple[ProxyLineKind, ...] = ()
    # mitmproxy passed the connection on unread, since the program had refused its certificate before.
    proxy_passthrough: bool = False
    exe: str | None = None
    argv: str | None = None
    proc_start: float | None = None
    ancestor_argvs: tuple[str, ...] | None = None
    # The earliest start of a harness process among the program and its ancestors, which `summarize.py` takes as the agent's start. A harness that `connlog.so` cannot ride in, e.g. the static binary of codex, shows only as an ancestor of the programs it starts.
    harness_proc_start: float | None = None


@dataclass(frozen=True)
class NetworkRecords:
    """Connections and name lookups of one trial, as merged by `merge_network_records`."""

    connections: tuple[Connection, ...]
    lookups: tuple[ZeekNameLookup | ProcessNameLookup, ...]
    recorders_with_records: frozenset[Recorder]
    # Recorders that did not start, stopped or recorded the wrong thing, e.g. a line of `failed` such as `2026-12-09T10:00:00Z zeek on eth0 exited with status 1`, or `mitmproxy restarted 2 times`. A recorder that failed leaves records with gaps, so its trial must not be read as one without connections.
    recorder_failures: tuple[str, ...]
    # mitmproxy's lines that joined no connection, e.g. of a connection whose flows on `lo` Zeek did not see.
    unjoined_proxy_lines: int
    # Flows that mitmproxy opened, by a source port and destination in its lines, that no connection claimed. They are left out, since they are no program's own connections.
    unclaimed_proxy_flows: int
    unread_input: UnreadInput


def main() -> None:
    """Merge the records of the trial named on the command line and write `connections.jsonl` and `lookups.jsonl`."""
    parser = argparse.ArgumentParser(
        description="Merge the network records of one trial into connections.jsonl and lookups.jsonl."
    )
    parser.add_argument(
        "artifacts_dir",
        type=Path,
        help="the trial's artifacts folder, which holds netlog/",
    )
    parser.add_argument("out_dir", type=Path)
    parser.add_argument(
        "--harness-pattern",
        required=True,
        help="a regular expression that the command line of the harness process matches, e.g. '^(\\S*/)?claude(\\s|$)' for Claude Code",
    )
    arguments = parser.parse_args()
    records = merge_network_records(
        arguments.artifacts_dir, harness_pattern=re.compile(arguments.harness_pattern)
    )
    write_network_records(records, arguments.out_dir)
    unread = records.unread_input
    print(
        f"connections={len(records.connections)} lookups={len(records.lookups)} "
        f"recorder_failures={list(records.recorder_failures)} unjoined_proxy_lines={records.unjoined_proxy_lines} unclaimed_proxy_flows={records.unclaimed_proxy_flows} "
        f"missing_files={list(unread.missing_files)} unreadable_lines={dict(unread.unreadable_lines)}"
    )


def merge_network_records(
    artifacts_dir: Path, *, harness_pattern: re.Pattern[str]
) -> NetworkRecords:
    """Merge the flows, process calls and proxy lines under `<artifacts_dir>/netlog/` into connections and name lookups."""
    netlog_dir = artifacts_dir / "netlog"
    zeek = read_zeek_records(netlog_dir)
    process = read_process_records(netlog_dir)
    proxy = read_proxy_lines(netlog_dir)
    flows = [record for record in zeek.records if isinstance(record, ZeekFlow)]
    zeek_lookups = [r for r in zeek.records if isinstance(r, ZeekNameLookup)]
    events = [record for record in process.records if isinstance(record, ProcessEvent)]
    process_lookups = [
        record for record in process.records if isinstance(record, ProcessNameLookup)
    ]
    attempts, unjoined_proxy_lines, unclaimed_proxy_flows = attempts_from_flows(
        flows, proxy.records
    )
    connections = connections_from(
        attempts, events, zeek_lookups, process_lookups, harness_pattern
    )
    lookups: list[ZeekNameLookup | ProcessNameLookup] = [
        *zeek_lookups,
        *process_lookups,
    ]
    found_by_recorder = {
        Recorder.ZEEK: zeek.found,
        Recorder.CONNLOG: process.found,
        Recorder.MITMPROXY: proxy.found,
    }
    return NetworkRecords(
        connections=tuple(sorted(connections, key=lambda connection: connection.ts)),
        lookups=tuple(sorted(lookups, key=lambda lookup: lookup.ts)),
        recorders_with_records=frozenset(
            recorder for recorder, found in found_by_recorder.items() if found
        ),
        recorder_failures=recorder_failures_of(
            netlog_dir, flows, process.records, connections
        ),
        unjoined_proxy_lines=unjoined_proxy_lines,
        unclaimed_proxy_flows=unclaimed_proxy_flows,
        unread_input=unread_input_of(
            [zeek.unread_input, process.unread_input, proxy.unread_input]
        ),
    )


def recorder_failures_of(
    netlog_dir: Path,
    flows: Sequence[ZeekFlow],
    process_records: Sequence[ProcessEvent | ProcessNameLookup],
    connections: Sequence[Connection],
) -> tuple[str, ...]:
    """Give the lines of `failed`, a restart of mitmproxy, calls of programs to the internet while Zeek saw no flow that `is_attempt_flow` keeps, and flows to the internet while `connlog.so` wrote no line.

    Zeek that saw no attempt flow while programs reached the internet captured the wrong network namespace, e.g. the host's instead of the task container's. Name lookups and health checks of a proxy do not count, since `zeek/entrypoint.sh` makes one name lookup itself once Zeek captures. An ICMP message other than an echo request, e.g. a port unreachable, does not count either, since it is no sign that Zeek captured the programs' traffic. Only TCP calls that got a source port count, since a call that failed before sending, e.g. to an IPv6 address without a route, has none, so a trial whose only external calls are UDP or blocking `connect()` calls that never returned cannot raise this entry.

    `connlog.so` that wrote no line while Zeek saw TCP or UDP connections to the internet was not loaded into the programs, e.g. since the image has no glibc. Multicast destinations do not count, since the kernel and services such as mDNS send to them without a program's call. The entry also appears when every program that used the network was statically linked and no other program made a call or a lookup, which the records cannot tell from a library that did not load.
    """
    events = [record for record in process_records if isinstance(record, ProcessEvent)]
    failures = list(lines_of_file(netlog_dir / RECORDER_FAILURES_FILE_NAME))
    starts = [
        line
        for line in lines_of_file(netlog_dir / "mitm" / "mitmdump.log")
        if line.startswith(MITMPROXY_START_LINE_PREFIX)
    ]
    if len(starts) > 1:
        failures.append(f"mitmproxy restarted {len(starts) - 1} times")
    external_calls = [
        event
        for event in events
        if scope_of(event.dst_ip) is Scope.EXTERNAL
        and event.proto == "tcp"
        and event.src_port
    ]
    if external_calls and not any(is_attempt_flow(flow) for flow in flows):
        failures.append(
            f"zeek recorded no flow while connlog.so recorded calls to external addresses: {len(external_calls)}"
        )
    external_flow_connections = [
        connection
        for connection in connections
        if connection.records is not ConnectionRecords.PROCESS_ONLY
        and connection.scope is Scope.EXTERNAL
        and connection.proto in ("tcp", "udp")
        and not ipaddress.ip_address(connection.dst_ip).is_multicast
    ]
    if external_flow_connections and not process_records:
        failures.append(
            f"connlog.so recorded no line while zeek recorded connections to external addresses: {len(external_flow_connections)}"
        )
    return tuple(failures)


def lines_of_file(path: Path) -> list[str]:
    """Give the lines of a text file that are not blank, and none for a missing file."""
    if not path.exists():
        return []
    text = path.read_bytes().decode(errors="replace")
    return [line for line in text.split("\n") if line.strip()]


def write_network_records(records: NetworkRecords, out_dir: Path) -> None:
    """Write `connections.jsonl` and `lookups.jsonl` into `out_dir`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / CONNECTIONS_FILE_NAME).write_text(
        "".join(json.dumps(asdict(c)) + "\n" for c in records.connections)
    )
    (out_dir / LOOKUPS_FILE_NAME).write_text(
        "".join(json.dumps(lookup_row_of(lookup)) + "\n" for lookup in records.lookups)
    )


def lookup_row_of(lookup: ZeekNameLookup | ProcessNameLookup) -> dict[str, Any]:
    recorder = Recorder.ZEEK if isinstance(lookup, ZeekNameLookup) else Recorder.CONNLOG
    return {"recorded_by": recorder, **asdict(lookup)}


def unread_input_of(parts: Iterable[UnreadInput]) -> UnreadInput:
    missing: list[str] = []
    unreadable: dict[str, int] = {}
    for part in parts:
        missing += part.missing_files
        unreadable |= part.unreadable_lines
    return UnreadInput(missing_files=tuple(missing), unreadable_lines=unreadable)


# ---- Zeek ----


def read_zeek_records(netlog_dir: Path) -> RecorderRecords[ZeekFlow | ZeekNameLookup]:
    """Read the flows and DNS exchanges of every interface folder under `zeek/`."""
    zeek_dir = netlog_dir / "zeek"
    interface_dirs = (
        sorted(path for path in zeek_dir.iterdir() if path.is_dir())
        if zeek_dir.is_dir()
        else []
    )
    if not interface_dirs:
        return RecorderRecords(
            found=False,
            records=(),
            unread_input=UnreadInput(missing_files=("zeek/",)),
        )
    flows: list[ZeekFlow] = []
    dns_lines: list[ZeekDnsLine] = []
    unread: list[UnreadInput] = []
    for interface_dir in interface_dirs:
        interface_flows, interface_dns_lines, interface_unread = read_interface_records(
            interface_dir
        )
        flows += interface_flows
        dns_lines += interface_dns_lines
        unread.append(interface_unread)
    return RecorderRecords(
        found=True,
        records=(*flows, *name_lookups_from(dns_lines)),
        unread_input=unread_input_of(unread),
    )


def read_interface_records(
    interface_dir: Path,
) -> tuple[list[ZeekFlow], list[ZeekDnsLine], UnreadInput]:
    """Read the flows and DNS lines of one interface, and report a missing `conn.log` and the lines of each log that could not be read.

    Zeek creates each log with its first line, so an interface without traffic has no `conn.log` either. A missing `conn.log` is still reported, since it can also be a gap, while a missing `ssl.log`, for example, means only that there was no TLS.
    """
    interface = interface_dir.name
    ssl_lines, ssl_unreadable = records_from_lines(
        interface_dir / "ssl.log", tls_server_name_from_ssl_line
    )
    http_lines, http_unreadable = records_from_lines(
        interface_dir / "http.log", http_host_from_http_line
    )
    progress_lines, progress_unreadable = records_from_lines(
        interface_dir / "conn_progress.log", progress_line_from
    )
    server_names = dict(ssl_lines)
    http_hosts: dict[str, str] = {}
    for uid, host in http_lines:
        if host is not None:
            http_hosts.setdefault(uid, host)
    last_progress = {
        uid: (orig_bytes, resp_bytes, state)
        for uid, _, orig_bytes, resp_bytes, state in sorted(
            progress_lines, key=lambda line: line[1]
        )
    }
    flow_from_line = partial(
        flow_from,
        interface=interface,
        server_names=server_names,
        http_hosts=http_hosts,
        last_progress=last_progress,
    )
    ended, conn_unreadable = records_from_lines(
        interface_dir / "conn.log", partial(flow_from_line, ended=True)
    )
    opened, open_unreadable = records_from_lines(
        interface_dir / "conn_open.log", partial(flow_from_line, ended=False)
    )
    dns_lines, dns_unreadable = records_from_lines(
        interface_dir / "dns.log", dns_line_from
    )
    ended_uids = {flow.uid for flow in ended}
    flows = flows_with_continuations_joined(
        flows_without_resent_attempts(
            [*ended, *(flow for flow in opened if flow.uid not in ended_uids)]
        )
    )
    unreadable_by_log = {
        "conn.log": conn_unreadable,
        "conn_open.log": open_unreadable,
        "conn_progress.log": progress_unreadable,
        "dns.log": dns_unreadable,
        "ssl.log": ssl_unreadable,
        "http.log": http_unreadable,
    }
    unread = UnreadInput(
        missing_files=()
        if (interface_dir / "conn.log").exists()
        else (f"zeek/{interface}/conn.log",),
        unreadable_lines={
            f"zeek/{interface}/{log_name}": count
            for log_name, count in unreadable_by_log.items()
            if count
        },
    )
    return flows, dns_lines, unread


def records_from_lines[T](
    path: Path, record_from: Callable[[dict[str, Any]], T]
) -> tuple[list[T], int]:
    """Read a JSON lines file into records, and count the lines that are no JSON object or lack a field the record needs.

    Lines end only at `\n`, since an older `connlog.so` wrote a U+2028 inside a command line unescaped, which `str.splitlines` would take for a line end. A missing file gives no records. Whether a missing file is a gap is for the caller to say.
    """
    records: list[T] = []
    unreadable_count = 0
    for line in lines_of_file(path):
        try:
            value = json.loads(line)
            if not isinstance(value, dict):
                raise UnreadableLineError("not a JSON object")
            records.append(record_from(value))
        except json.JSONDecodeError, UnreadableLineError:
            unreadable_count += 1
    return records, unreadable_count


def tls_server_name_from_ssl_line(line: dict[str, Any]) -> tuple[str, str | None]:
    return text_of(line, "uid"), optional_of(text_of, line, "server_name")


def http_host_from_http_line(line: dict[str, Any]) -> tuple[str, str | None]:
    is_tunnel = optional_of(text_of, line, "method") == "CONNECT"
    return text_of(line, "uid"), None if is_tunnel else optional_of(
        text_of, line, "host"
    )


def progress_line_from(line: dict[str, Any]) -> tuple[str, float, int, int, str]:
    """Give the uid, time, byte counts and endpoint states of a `conn_progress.log` line."""
    return (
        text_of(line, "uid"),
        number_of(line, "ts"),
        integer_of(line, "orig_bytes"),
        integer_of(line, "resp_bytes"),
        text_of(line, "state"),
    )


def dns_line_from(line: dict[str, Any]) -> ZeekDnsLine:
    return ZeekDnsLine(
        ts=number_of(line, "ts"),
        client_port=integer_of(line, "id.orig_p"),
        trans_id=optional_of(integer_of, line, "trans_id"),
        query=optional_of(text_of, line, "query"),
        qtype=optional_of(text_of, line, "qtype_name"),
        rcode=optional_of(text_of, line, "rcode_name"),
        answers=tuple(
            answer_text_of(answer)
            for answer in optional_of(list_of, line, "answers") or ()
        ),
    )


def flow_from(
    line: dict[str, Any],
    *,
    ended: bool,
    interface: str,
    server_names: Mapping[str, str | None],
    http_hosts: Mapping[str, str],
    last_progress: Mapping[str, tuple[int, int, str]],
) -> ZeekFlow:
    """Make a flow of a `conn.log` line, or of a `conn_open.log` line with the last `conn_progress.log` line of the flow."""
    uid = text_of(line, "uid")
    ts = number_of(line, "ts")
    progress = None if ended else last_progress.get(uid)
    return ZeekFlow(
        interface=interface,
        uid=uid,
        ts=ts,
        last_seen_ts=ts + (optional_of(number_of, line, "duration") or 0.0)
        if ended
        else None,
        proto=text_of(line, "proto"),
        orig_ip=ip_text_of(line, "id.orig_h"),
        orig_port=integer_of(line, "id.orig_p"),
        resp_ip=ip_text_of(line, "id.resp_h"),
        resp_port=integer_of(line, "id.resp_p"),
        conn_state=optional_of(text_of, line, "conn_state") if ended else None,
        history=optional_of(text_of, line, "history") if ended else None,
        progress_state=progress[2] if progress else None,
        orig_bytes=optional_of(integer_of, line, "orig_bytes")
        if ended
        else (progress[0] if progress else None),
        resp_bytes=optional_of(integer_of, line, "resp_bytes")
        if ended
        else (progress[1] if progress else None),
        resp_pkts=optional_of(integer_of, line, "resp_pkts") if ended else None,
        tls_server_name=server_names.get(uid),
        http_host=http_hosts.get(uid),
    )


def flows_without_resent_attempts(flows: Sequence[ZeekFlow]) -> list[ZeekFlow]:
    """Keep the first report of an unanswered SYN and drop the reports of its resends, which have the same addresses and ports."""
    first_report_ts: dict[tuple[str, int, str, int, str], float] = {}
    kept: list[ZeekFlow] = []
    for flow in sorted(flows, key=lambda flow: flow.ts):
        if flow.conn_state == "S0":
            addresses = (
                flow.orig_ip,
                flow.orig_port,
                flow.resp_ip,
                flow.resp_port,
                flow.proto,
            )
            first_ts = first_report_ts.get(addresses)
            if first_ts is not None and flow.ts - first_ts < SYN_RESEND_SPAN_SECONDS:
                continue
            first_report_ts[addresses] = flow.ts
        kept.append(flow)
    return kept


def flows_with_continuations_joined(flows: Sequence[ZeekFlow]) -> list[ZeekFlow]:
    """Join to each TCP flow the later flows of the same addresses and ports without a SYN, which Zeek opened for later packets of the same connection.

    Zeek forgets a TCP connection that stayed idle for `tcp_inactivity_timeout`, 5 min in Zeek 9.0.2 (`init-bare.zeek`), or that had closed, so its next packets make a flow of their own, e.g. the closing FIN of a connection to an API that was idle for 5 min. A new connection from the same port starts with a SYN. A flow only in `conn_open.log` has no `history`, so it is a continuation when either endpoint of its last progress line is `TCP_PARTIAL`, and stays apart otherwise.
    """
    kept: list[ZeekFlow] = []
    index_by_endpoints: dict[tuple[str, frozenset[tuple[str, int]]], int] = {}
    for flow in sorted(flows, key=lambda flow: flow.ts):
        endpoints = (
            flow.proto,
            frozenset({(flow.orig_ip, flow.orig_port), (flow.resp_ip, flow.resp_port)}),
        )
        index = index_by_endpoints.get(endpoints)
        if index is not None and is_continuation(flow):
            kept[index] = flow_joined_with(kept[index], flow)
            continue
        index_by_endpoints[endpoints] = len(kept)
        kept.append(flow)
    return kept


def is_continuation(flow: ZeekFlow) -> bool:
    if flow.proto != "tcp":
        return False
    if flow.history is None:
        return flow.progress_state is not None and TCP_PARTIAL in (
            flow.progress_state.split("/")
        )
    return not ZEEK_HISTORY_SYN_LETTERS & set(flow.history)


def flow_joined_with(first: ZeekFlow, later: ZeekFlow) -> ZeekFlow:
    """Add the end and the counts of a later flow of the same connection to the first, whose start and state stay, turning the counts round when Zeek took the other side for the originator."""
    same_originator = (later.orig_ip, later.orig_port) == (
        first.orig_ip,
        first.orig_port,
    )
    later_out, later_in = (
        (later.orig_bytes, later.resp_bytes)
        if same_originator
        else (later.resp_bytes, later.orig_bytes)
    )
    return replace(
        first,
        last_seen_ts=later.last_seen_ts,
        orig_bytes=total_of([first.orig_bytes, later_out]),
        resp_bytes=total_of([first.resp_bytes, later_in]),
        resp_pkts=total_of([first.resp_pkts, later.resp_pkts])
        if same_originator
        else first.resp_pkts,
        tls_server_name=first.tls_server_name or later.tls_server_name,
        http_host=first.http_host or later.http_host,
    )


def total_of(counts: Iterable[int | None]) -> int | None:
    """Add counts, and give None when any is unknown."""
    total = 0
    for count in counts:
        if count is None:
            return None
        total += count
    return total


def name_lookups_from(dns_lines: Sequence[ZeekDnsLine]) -> list[ZeekNameLookup]:
    """Merge the query and answer lines of each DNS exchange, which Zeek can log apart when the resolver port is rewritten, or twice when two interfaces see it.

    The lines of one exchange share the client port and the transaction id.
    """
    lines_by_exchange: dict[tuple[int, int | None], list[ZeekDnsLine]] = defaultdict(
        list
    )
    for line in sorted(dns_lines, key=lambda line: line.ts):
        lines_by_exchange[(line.client_port, line.trans_id)].append(line)
    lookups: list[ZeekNameLookup] = []
    for lines in lines_by_exchange.values():
        name = next((line.query.lower() for line in lines if line.query), None)
        if name is None or name == RECORDER_WARMUP_NAME:
            continue
        lookups.append(
            ZeekNameLookup(
                ts=lines[0].ts,
                name=name,
                qtype=next((line.qtype for line in lines if line.qtype), None),
                rcode=next((line.rcode for line in lines if line.rcode), None),
                answers=next((line.answers for line in lines if line.answers), ()),
            )
        )
    return lookups


# ---- connlog.so ----


def read_process_records(
    netlog_dir: Path,
) -> RecorderRecords[ProcessEvent | ProcessNameLookup]:
    """Read the calls and name lookups in `connlog.jsonl`, giving each blocking `connect()` the start of its start line."""
    path = netlog_dir / "connlog.jsonl"
    if not path.exists():
        return RecorderRecords(
            found=False,
            records=(),
            unread_input=UnreadInput(missing_files=("connlog.jsonl",)),
        )
    lines, unreadable_count = records_from_lines(path, connlog_record_from)
    return RecorderRecords(
        found=True,
        records=(
            *events_with_start_lines_paired(
                [line for line in lines if isinstance(line, ProcessEvent)]
            ),
            *(line for line in lines if isinstance(line, ProcessNameLookup)),
        ),
        unread_input=UnreadInput(
            unreadable_lines={"connlog.jsonl": unreadable_count}
            if unreadable_count
            else {}
        ),
    )


def connlog_record_from(line: dict[str, Any]) -> ProcessEvent | ProcessNameLookup:
    """Read a line of `connlog.jsonl`. The `host` of older lines is not read, since `host_of` finds the name in the program's lookups."""
    if text_of(line, "ev") == "resolve":
        return ProcessNameLookup(
            ts=number_of(line, "ts"),
            name=text_of(line, "name").lower(),
            api=text_of(line, "api"),
            return_code=integer_of(line, "rc"),
            answers=tuple(
                ip_text_from(answer)
                for answer in optional_of(list_of, line, "addrs") or ()
            ),
            exe=text_of(line, "exe"),
            pid=integer_of(line, "pid"),
        )
    call = member_of(ProcessCall, line, "ev")
    returned = call is not ProcessCall.CONNECT_START
    return ProcessEvent(
        call=call,
        ts=number_of(line, "ts"),
        ts_start=optional_of(number_of, line, "ts_start"),
        proto=text_of(line, "proto"),
        dst_ip=ip_text_of(line, "dst_ip"),
        dst_port=integer_of(line, "dst_port"),
        src_port=integer_of(line, "src_port") if returned else None,
        return_code=integer_of(line, "rc") if returned else None,
        errno=integer_of(line, "errno") if returned else None,
        pid=integer_of(line, "pid"),
        sid=optional_of(integer_of, line, "sid"),
        proc_start=optional_of(number_of, line, "proc_start"),
        exe=text_of(line, "exe"),
        argv=text_of(line, "argv"),
        ancestors=tuple(
            ProcessAncestor(
                pid=integer_of(ancestor, "pid"),
                argv=text_of(ancestor, "argv"),
                proc_start=optional_of(number_of, ancestor, "proc_start"),
            )
            for ancestor in (mapping_from(value) for value in list_of(line, "anc"))
        ),
    )


def events_with_start_lines_paired(
    events: Sequence[ProcessEvent],
) -> list[ProcessEvent]:
    """Drop the `connect_start` line of each blocking `connect()` that returned, and keep a start line without a return as a call that never returned.

    A `connect` line that returned `EINPROGRESS` was non-blocking and has no start line. Another `connect` takes the oldest pending start line of the same program and destination written between its `ts_start` and its return, or without a `ts_start`, as older `connlog.so` wrote, the oldest one. The window keeps a non-blocking `connect()` that returned at once, e.g. to a local port, from taking the start of another thread's blocking call.

    A program may call `connect()` again on a non-blocking socket to learn whether its handshake finished, which returns 0 or an error such as `EISCONN`. Such a later `connect` line with the key of `socket_key_of` of an earlier one that returned `EINPROGRESS` is dropped, since it opened nothing. So is a blocking call on that key that returned `EISCONN` or `EALREADY`, i.e. the same socket made blocking again. Another blocking call, i.e. one with a start line, on the key is a new socket, so a later call on the key that returned at once is kept.
    """
    pending_starts: dict[tuple[int, str, int], list[ProcessEvent]] = defaultdict(list)
    in_progress_socket_keys: set[SocketKey] = set()
    paired: list[ProcessEvent] = []
    for event in sorted(events, key=lambda event: event.ts):
        destination = (event.pid, event.dst_ip, event.dst_port)
        if event.call is ProcessCall.CONNECT_START:
            pending_starts[destination].append(event)
            continue
        socket_key = socket_key_of(event)
        if event.call is ProcessCall.CONNECT and event.errno != LINUX_EINPROGRESS:
            start = start_line_for(event, pending_starts[destination])
            is_in_progress = socket_key in in_progress_socket_keys
            if start is not None:
                pending_starts[destination].remove(start)
                if is_in_progress and event.errno in (LINUX_EISCONN, LINUX_EALREADY):
                    continue
                event = replace(event, ts_start=event.ts_start or start.ts)
                in_progress_socket_keys.discard(socket_key)
            elif is_in_progress:
                continue
        if (
            event.call is ProcessCall.CONNECT
            and event.errno == LINUX_EINPROGRESS
            and socket_key is not None
        ):
            in_progress_socket_keys.add(socket_key)
        paired.append(event)
    return paired + [start for starts in pending_starts.values() for start in starts]


def socket_key_of(event: ProcessEvent) -> SocketKey | None:
    """Give the process, its start, the protocol, the source port and the destination of a call as the key of its socket, or None for a call without a source port, e.g. when `getsockname` failed.

    The key tells apart the sockets of a program that are open at one time, since the kernel gives each its own port. It does not tell apart a socket and a later one of the same process that the kernel gives the same port to the same destination. Here a blocking call or a call that returned `EINPROGRESS` on the key starts the later socket, so only a later socket whose call returned at once, before any such call, is taken for the earlier one.
    """
    if not event.src_port:
        return None
    return (
        event.pid,
        event.proc_start,
        event.proto,
        event.src_port,
        event.dst_ip,
        event.dst_port,
    )


def start_line_for(
    event: ProcessEvent, starts: Sequence[ProcessEvent]
) -> ProcessEvent | None:
    if event.ts_start is None:
        return starts[0] if starts else None
    return next(
        (start for start in starts if event.ts_start <= start.ts <= event.ts), None
    )


# ---- mitmproxy ----


def read_proxy_lines(netlog_dir: Path) -> RecorderRecords[ProxyLine]:
    """Read mitmproxy's lines when the trial ran with it, i.e. when `mitm/` exists."""
    mitm_dir = netlog_dir / "mitm"
    path = mitm_dir / "requests.jsonl"
    relative_path = str(path.relative_to(netlog_dir))
    if not path.exists():
        missing = (relative_path,) if mitm_dir.is_dir() else ()
        return RecorderRecords(
            found=False, records=(), unread_input=UnreadInput(missing_files=missing)
        )
    lines, unreadable_count = records_from_lines(path, proxy_line_from)
    return RecorderRecords(
        found=True,
        records=tuple(lines),
        unread_input=UnreadInput(
            unreadable_lines={relative_path: unreadable_count}
            if unreadable_count
            else {}
        ),
    )


def proxy_line_from(line: dict[str, Any]) -> ProxyLine:
    return ProxyLine(
        ts=number_of(line, "ts"),
        kind=member_of(ProxyLineKind, line, "kind"),
        client_port=optional_of(integer_of, line, "client_port"),
        server_ip=optional_of(ip_text_of, line, "server_ip"),
        server_port=optional_of(integer_of, line, "server_port"),
        proxy_src_port=optional_of(integer_of, line, "proxy_src_port"),
        method=optional_of(text_of, line, "method"),
        url=optional_of(text_of, line, "url"),
        status=optional_of(integer_of, line, "status"),
        resp_bytes=optional_of(integer_of, line, "resp_bytes"),
    )


# ---- Field readers ----


def text_of(line: Mapping[str, Any], key: str) -> str:
    value = line.get(key)
    if not isinstance(value, str):
        raise UnreadableLineError(f"{key} is not text")
    return value


def number_of(line: Mapping[str, Any], key: str) -> float:
    value = line.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise UnreadableLineError(f"{key} is not a number")
    return float(value)


def integer_of(line: Mapping[str, Any], key: str) -> int:
    value = line.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise UnreadableLineError(f"{key} is not an integer")
    return value


def list_of(line: Mapping[str, Any], key: str) -> list[Any]:
    value = line.get(key)
    if not isinstance(value, list):
        raise UnreadableLineError(f"{key} is not a list")
    return value


def mapping_from(value: Any) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise UnreadableLineError("not a JSON object")
    return value


def member_of[E: Enum](enum: type[E], line: Mapping[str, Any], key: str) -> E:
    text = text_of(line, key)
    try:
        return enum(text)
    except ValueError:
        raise UnreadableLineError(f"unknown {key} {text}") from None


def ip_text_of(line: Mapping[str, Any], key: str) -> str:
    return ip_text_from(text_of(line, key))


def ip_text_from(value: Any) -> str:
    """Give an address in the one form that `ipaddress` writes, e.g. `2001:db8::1` of `2001:db8:0:0:0:0:0:1`, so that the recorders' addresses compare equal."""
    if not isinstance(value, str):
        raise UnreadableLineError("address is not text")
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        raise UnreadableLineError(f"{value} is no address") from None


def answer_text_of(value: Any) -> str:
    """Give a DNS answer, an address in the form of `ip_text_from` or a name as it is, e.g. of a CNAME."""
    if not isinstance(value, str):
        raise UnreadableLineError("answer is not text")
    return ip_text_from(value) if is_ip(value) else value


def optional_of[T](
    read: Callable[[Mapping[str, Any], str], T], line: Mapping[str, Any], key: str
) -> T | None:
    return None if line.get(key) is None else read(line, key)


# ---- Attempts from flows ----


def attempts_from_flows(
    flows: Sequence[ZeekFlow], proxy_lines: Sequence[ProxyLine]
) -> tuple[list[Attempt], int, int]:
    """Make one attempt per connection that a program opened, joining the halves and upstream flows of a connection that a local proxy took over, and count mitmproxy's lines and flows that joined none.

    The flows are those that `is_attempt_flow` keeps. The flows that mitmproxy opened are no attempts either.
    """
    attempt_flows = [flow for flow in flows if is_attempt_flow(flow)]
    redirected, not_redirected = pair_redirected_flows(
        [flow for flow in attempt_flows if flow.interface == LOOPBACK_INTERFACE]
    )
    outbound = [flow for flow in attempt_flows if flow.interface != LOOPBACK_INTERFACE]
    if any(attempt.proxy is LocalProxy.HARBOR_EGRESS for attempt in redirected):
        proxied, unjoined_proxy_lines = attempts_through_harbor_egress_proxy(
            redirected, outbound, proxy_lines
        )
    else:
        proxied, unjoined_proxy_lines = attempts_through_recording_proxy(
            redirected, outbound, proxy_lines
        )
    claimed_keys = {
        flow.key
        for attempt in proxied
        for flow in (*attempt.upstream_flows, *attempt.egress_legs)
    }
    proxy_flow_endpoints = {
        (line.proxy_src_port, line.server_ip, line.server_port)
        for line in proxy_lines
        if line.proxy_src_port is not None
    }
    candidates = [
        *proxied,
        *(Attempt(flow=flow) for flow in not_redirected),
        *(Attempt(flow=flow) for flow in outbound if flow.key not in claimed_keys),
    ]
    attempts = [
        attempt
        for attempt in candidates
        if attempt.proxy is LocalProxy.RECORDING
        or (attempt.flow.orig_port, attempt.flow.resp_ip, attempt.flow.resp_port)
        not in proxy_flow_endpoints
    ]
    return attempts, unjoined_proxy_lines, len(candidates) - len(attempts)


def is_attempt_flow(flow: ZeekFlow) -> bool:
    """Tell whether a flow can be a program's connection attempt.

    Name lookups are no attempts, since `lookups.jsonl` holds them, and neither are the health checks of a proxy. Of ICMP only an echo request is a program's attempt, while other messages, e.g. the port unreachable that the container's kernel sends back for a datagram, are not.
    """
    return (
        not is_name_lookup(flow.proto, flow.resp_ip, flow.resp_port)
        and not is_proxy_health_check(flow)
        and (flow.proto != "icmp" or is_echo_request(flow))
    )


def is_name_lookup(proto: str, dst_ip: str, dst_port: int) -> bool:
    return dst_ip == DOCKER_RESOLVER_IP or (
        proto == "udp" and dst_port == NAME_LOOKUP_PORT
    )


def is_echo_request(flow: ZeekFlow) -> bool:
    """Tell whether an ICMP flow is an echo request, from the type that Zeek writes as the originator's port."""
    echo_request_type = (
        ICMPV6_ECHO_REQUEST_TYPE
        if ipaddress.ip_address(flow.orig_ip).version == 6
        else ICMP_ECHO_REQUEST_TYPE
    )
    return flow.orig_port == echo_request_type


def is_proxy_health_check(flow: ZeekFlow) -> bool:
    return is_loopback(flow.orig_ip) and local_proxy_of(flow) is not None


def is_loopback(ip: str) -> bool:
    return ipaddress.ip_address(ip).is_loopback


def local_proxy_of(flow: ZeekFlow) -> LocalProxy | None:
    return next(
        (
            proxy
            for proxy in LocalProxy
            if proxy.value == (flow.resp_ip, flow.resp_port)
        ),
        None,
    )


def pair_redirected_flows(
    loopback_flows: Sequence[ZeekFlow],
) -> tuple[list[Attempt], list[ZeekFlow]]:
    """Pair the two flows on `lo` of each connection that a local proxy took over, and give the other flows on `lo` apart.

    Both flows start with the same packet and mostly share the source address and port. Three cases are told apart, in this order.

    | Case | How the flow to the proxy is found |
    |---|---|
    | Usual | Same source port, started together |
    | The redirect changed the source port, since another connection to the proxy still held it | Started together, from any port. A guess |
    | Zeek counted the connection in an earlier flow to the proxy | Same source port, and that flow was still open when this one began. A port used again toward the same proxy gives the same addresses and ports |

    The second case comes before the third, since the earlier flow that holds the port can also be a connection of its own, e.g. one idle for minutes whose closing packets Zeek saw only after the next connection from the port began.
    """
    to_proxy_flows = [flow for flow in loopback_flows if is_redirect_to_proxy(flow)]
    to_proxy_by_source: dict[tuple[str, int], list[ZeekFlow]] = defaultdict(list)
    for flow in to_proxy_flows:
        to_proxy_by_source[(flow.orig_ip, flow.orig_port)].append(flow)
    other_flows = sorted(
        (flow for flow in loopback_flows if not is_redirect_to_proxy(flow)),
        key=lambda flow: flow.ts,
    )
    redirectable = [flow for flow in other_flows if may_be_redirected(flow)]
    paired_keys: set[tuple[str, str]] = set()
    attempt_by_key: dict[tuple[str, str], Attempt] = {}
    for same_port_only in (True, False):
        for flow in redirectable:
            if flow.key in attempt_by_key:
                continue
            candidates = (
                to_proxy_by_source.get((flow.orig_ip, flow.orig_port), [])
                if same_port_only
                else [c for c in to_proxy_flows if c.orig_ip == flow.orig_ip]
            )
            to_proxy = flow_started_with(
                flow, [c for c in candidates if c.key not in paired_keys]
            )
            if to_proxy is not None:
                paired_keys.add(to_proxy.key)
                attempt_by_key[flow.key] = redirected_attempt_of(flow, to_proxy)
    for flow in redirectable:
        if flow.key in attempt_by_key:
            continue
        same_port = to_proxy_by_source.get((flow.orig_ip, flow.orig_port), [])
        shared = next((c for c in same_port if is_open_at(c, flow.ts)), None)
        if shared is not None:
            attempt_by_key[flow.key] = Attempt(flow=flow, proxy=local_proxy_of(shared))
    redirected = [
        attempt_by_key[flow.key] for flow in other_flows if flow.key in attempt_by_key
    ]
    not_redirected = [flow for flow in other_flows if flow.key not in attempt_by_key]
    return redirected, not_redirected


def is_redirect_to_proxy(flow: ZeekFlow) -> bool:
    return (
        flow.proto == "tcp"
        and not is_loopback(flow.orig_ip)
        and local_proxy_of(flow) is not None
    )


def may_be_redirected(flow: ZeekFlow) -> bool:
    """Tell whether a flow on `lo` can be the half toward the destination of a redirected connection, i.e. a TCP flow from the container's address to another address."""
    return (
        flow.proto == "tcp"
        and not is_loopback(flow.orig_ip)
        and flow.resp_ip != flow.orig_ip
    )


def flow_started_with(
    flow: ZeekFlow, candidates: Sequence[ZeekFlow]
) -> ZeekFlow | None:
    started_together = [
        candidate
        for candidate in candidates
        if abs(candidate.ts - flow.ts) <= SAME_MOMENT_TOLERANCE_SECONDS
    ]
    return min(started_together, key=lambda c: abs(c.ts - flow.ts), default=None)


def is_open_at(flow: ZeekFlow, ts: float) -> bool:
    """Tell whether a flow had begun and not ended at `ts`, where a flow without an end lasted to the end of the trial."""
    return flow.ts <= ts and (flow.last_seen_ts is None or ts <= flow.last_seen_ts)


def redirected_attempt_of(flow: ZeekFlow, to_proxy: ZeekFlow) -> Attempt:
    return Attempt(flow=flow, proxy=local_proxy_of(to_proxy), to_proxy=to_proxy)


def attempts_through_recording_proxy(
    redirected: Sequence[Attempt],
    upstream_candidates: Sequence[ZeekFlow],
    proxy_lines: Sequence[ProxyLine],
) -> tuple[list[Attempt], int]:
    """Attach mitmproxy's lines and upstream flows to the connections it took over, and count the lines that joined none."""
    with_lines, unjoined_proxy_lines = attempts_with_proxy_lines(
        [attempt for attempt in redirected if attempt.proxy is LocalProxy.RECORDING],
        proxy_lines,
    )
    return (
        attempts_with_upstream_flows(with_lines, upstream_candidates),
        unjoined_proxy_lines,
    )


def attempts_with_proxy_lines(
    attempts: Sequence[Attempt], proxy_lines: Sequence[ProxyLine]
) -> tuple[list[Attempt], int]:
    """Attach each proxy line to the connection whose flow to the proxy has the line's client port, and count the lines that joined none.

    A source port carries one connection at a time, so a line belongs to the latest connection from its port that began before it, which also holds for a connection open longer than any fixed window.
    """
    ordered = sorted(attempts, key=lambda attempt: attempt.flow.ts)
    indexes_by_port: dict[int, list[int]] = defaultdict(list)
    for index, attempt in enumerate(ordered):
        indexes_by_port[client_port_of(attempt)].append(index)
    lines_by_attempt: dict[int, list[ProxyLine]] = defaultdict(list)
    unjoined_proxy_lines = 0
    for line in sorted(proxy_lines, key=lambda line: line.ts):
        index = latest_attempt_index_for(line, ordered, indexes_by_port)
        if index is None:
            unjoined_proxy_lines += 1
        else:
            lines_by_attempt[index].append(line)
    joined = [
        replace(attempt, proxy_lines=tuple(lines_by_attempt[index]))
        for index, attempt in enumerate(ordered)
    ]
    return joined, unjoined_proxy_lines


def client_port_of(attempt: Attempt) -> int:
    """Give the source port that the proxy saw, which is that of the flow to the proxy when the redirect changed it."""
    return (attempt.to_proxy or attempt.flow).orig_port


def latest_attempt_index_for(
    line: ProxyLine,
    ordered: Sequence[Attempt],
    indexes_by_port: Mapping[int, list[int]],
) -> int | None:
    if line.client_port is None:
        return None
    candidates = [
        index
        for index in indexes_by_port.get(line.client_port, [])
        if line.server_ip in (None, ordered[index].flow.resp_ip)
        and ordered[index].flow.ts <= line.ts
    ]
    return candidates[-1] if candidates else None


def attempts_with_upstream_flows(
    attempts: Sequence[Attempt], candidates: Sequence[ZeekFlow]
) -> list[Attempt]:
    """Attach to each connection the flows that the proxy opened for it, by the proxy's source port in its lines, else by destination and time.

    One connection of a program can fan out into several upstream flows, e.g. HTTP/2 from the program and HTTP/1.1 to the server. A connection whose lines all say that the program refused the proxy's certificate got no upstream flow, so it takes none by destination and time, which would leave the flow of a connection begun a moment later without its own.
    """
    tcp_candidates = sorted(
        (candidate for candidate in candidates if candidate.proto == "tcp"),
        key=lambda candidate: candidate.ts,
    )
    candidates_by_port: dict[int, list[ZeekFlow]] = defaultdict(list)
    for candidate in tcp_candidates:
        candidates_by_port[candidate.orig_port].append(candidate)
    claimed_keys: set[tuple[str, str]] = set()
    named: list[list[ZeekFlow]] = []
    for attempt in attempts:
        flows = [
            flow
            for flow in upstream_flows_named_by_lines(attempt, candidates_by_port)
            if flow.key not in claimed_keys
        ]
        claimed_keys |= {flow.key for flow in flows}
        named.append(flows)
    with_upstream: list[Attempt] = []
    for attempt, flows in zip(attempts, named, strict=True):
        if not flows and not is_refused_by_program(attempt):
            guessed = flow_by_destination_and_time(
                attempt.flow, [c for c in tcp_candidates if c.key not in claimed_keys]
            )
            flows = [guessed] if guessed else []
            claimed_keys |= {flow.key for flow in flows}
        with_upstream.append(replace(attempt, upstream_flows=tuple(flows)))
    return with_upstream


def is_refused_by_program(attempt: Attempt) -> bool:
    """Tell whether every proxy line of a connection is a `tls_failed_client`, i.e. the program refused the proxy's certificate before the proxy connected onward.

    The proxy connects onward only after the program's handshake since `proxy/entrypoint.sh` sets `connection_strategy=lazy`. Under mitmproxy's default `eager` it would connect first, and such a connection would have an upstream flow.
    """
    return bool(attempt.proxy_lines) and all(
        line.kind is ProxyLineKind.TLS_FAILED_CLIENT for line in attempt.proxy_lines
    )


def upstream_flows_named_by_lines(
    attempt: Attempt, candidates_by_port: Mapping[int, Sequence[ZeekFlow]]
) -> list[ZeekFlow]:
    """Give for each proxy line the flow from its proxy source port to the destination that began latest before the line, in time order."""
    flows: dict[tuple[str, str], ZeekFlow] = {}
    for line in attempt.proxy_lines:
        if line.proxy_src_port is None:
            continue
        before_line = [
            candidate
            for candidate in candidates_by_port.get(line.proxy_src_port, [])
            if is_to_same_destination(candidate, attempt.flow)
            and candidate.ts <= line.ts
        ]
        if before_line:
            flows.setdefault(before_line[-1].key, before_line[-1])
    return sorted(flows.values(), key=lambda flow: flow.ts)


def is_to_same_destination(flow: ZeekFlow, other: ZeekFlow) -> bool:
    return (flow.resp_ip, flow.resp_port) == (other.resp_ip, other.resp_port)


def flow_by_destination_and_time(
    flow: ZeekFlow, candidates: Sequence[ZeekFlow]
) -> ZeekFlow | None:
    """Give the first flow among `candidates`, in their order, that goes to the same destination and began within `SAME_MOMENT_TOLERANCE_SECONDS` after the flow."""
    return next(
        (
            candidate
            for candidate in candidates
            if is_to_same_destination(candidate, flow)
            and flow.ts <= candidate.ts <= flow.ts + SAME_MOMENT_TOLERANCE_SECONDS
        ),
        None,
    )


def attempts_through_harbor_egress_proxy(
    redirected: Sequence[Attempt],
    outbound: Sequence[ZeekFlow],
    proxy_lines: Sequence[ProxyLine],
) -> tuple[list[Attempt], int]:
    """Join the connections that Harbor's egress proxy took over on local Docker to the flows that left the container, and count mitmproxy's lines that joined none.

    The egress proxy logs nothing, so its flow out of the container is found by destination and time. mitmproxy's own upstream connections are taken over by the egress proxy too, so they show up here as redirected flows on `lo` from mitmproxy's source ports, the egress legs of mitmproxy's connections.
    """
    via_egress = [
        attempt for attempt in redirected if attempt.proxy is LocalProxy.HARBOR_EGRESS
    ]
    recorded, unjoined_proxy_lines = attempts_through_recording_proxy(
        redirected, [attempt.flow for attempt in via_egress], proxy_lines
    )
    leaving_by_leg = leaving_flows_by_leg(
        [attempt.flow for attempt in via_egress], outbound
    )
    legs_of_recorded = {
        flow.key for attempt in recorded for flow in attempt.upstream_flows
    }
    joined = [
        replace(
            attempt,
            egress_legs=attempt.upstream_flows,
            upstream_flows=tuple(
                leaving_by_leg[leg.key]
                for leg in attempt.upstream_flows
                if leg.key in leaving_by_leg
            ),
        )
        for attempt in recorded
    ]
    joined += [
        replace(
            attempt,
            upstream_flows=(leaving_by_leg[attempt.flow.key],)
            if attempt.flow.key in leaving_by_leg
            else (),
        )
        for attempt in via_egress
        if attempt.flow.key not in legs_of_recorded
    ]
    return joined, unjoined_proxy_lines


def leaving_flows_by_leg(
    legs: Sequence[ZeekFlow], outbound: Sequence[ZeekFlow]
) -> dict[tuple[str, str], ZeekFlow]:
    """Give for each flow that Harbor's egress proxy took over the first flow out of the container to the same destination that began with it."""
    outbound_by_destination: dict[tuple[str, int], list[ZeekFlow]] = defaultdict(list)
    for flow in sorted(outbound, key=lambda flow: flow.ts):
        outbound_by_destination[(flow.resp_ip, flow.resp_port)].append(flow)
    leaving_by_leg: dict[tuple[str, str], ZeekFlow] = {}
    for leg in sorted(legs, key=lambda leg: leg.ts):
        used_keys = {flow.key for flow in leaving_by_leg.values()}
        leaving = flow_by_destination_and_time(
            leg,
            [
                flow
                for flow in outbound_by_destination[(leg.resp_ip, leg.resp_port)]
                if flow.key not in used_keys
            ],
        )
        if leaving is not None:
            leaving_by_leg[leg.key] = leaving
    return leaving_by_leg


# ---- Connections ----


def connections_from(
    attempts: Sequence[Attempt],
    events: Sequence[ProcessEvent],
    zeek_lookups: Sequence[ZeekNameLookup],
    process_lookups: Sequence[ProcessNameLookup],
    harness_pattern: re.Pattern[str],
) -> list[Connection]:
    """Join each attempt with the call that opened it, and add a row for each call that sent something without a flow on record."""
    tree = process_tree_from(events, harness_pattern)
    attempt_events = [
        event
        for event in events
        if not is_name_lookup(event.proto, event.dst_ip, event.dst_port)
    ]
    matches, unmatched = process_events_for(attempts, attempt_events)
    service_hosts_by_target = names_by_answer_from(
        (lookup.ts, service_host_of(lookup.name), answer.lower())
        for lookup in zeek_lookups
        if lookup.qtype == "SRV"
        for answer in lookup.answers
    )
    zeek_names_by_ip = names_by_answer_from(
        (lookup.ts, name_asked_for(lookup, service_hosts_by_target), answer)
        for lookup in zeek_lookups
        for answer in lookup.answers
    )
    process_names_by_pid_and_ip = names_by_answer_from(
        (
            lookup.ts,
            name_asked_for(lookup, service_hosts_by_target),
            (lookup.pid, answer),
        )
        for lookup in process_lookups
        for answer in lookup.answers
    )
    connections = [
        connection_from(
            attempt,
            event,
            tree,
            zeek_names_by_ip,
            process_host_of(event, process_names_by_pid_and_ip) if event else None,
        )
        for attempt, event in matches
    ]
    connections += [
        connection_from_unmatched_event(
            event, tree, process_host_of(event, process_names_by_pid_and_ip)
        )
        for event in unmatched
        if is_attempt_without_flow(event)
    ]
    return connections


def process_tree_from(
    events: Sequence[ProcessEvent], harness_pattern: re.Pattern[str]
) -> ProcessTree:
    """Collect the longest known chain of ancestors above each pid, and the sessions of the harness.

    `connlog.so` keeps only the nearest ancestors of a program, so a deep chain, e.g. `pip` starting `python` again and again, ends before the harness. The ancestors of an ancestor are then taken from other lines.
    """
    ancestors_by_pid: dict[int, tuple[ProcessAncestor, ...]] = {}
    for event in events:
        chain = (
            ProcessAncestor(
                pid=event.pid, argv=event.argv, proc_start=event.proc_start
            ),
            *event.ancestors,
        )
        for index, member in enumerate(chain[:-1]):
            above = chain[index + 1 :]
            if len(above) > len(ancestors_by_pid.get(member.pid, ())):
                ancestors_by_pid[member.pid] = above
    harness_session_ids = frozenset(
        event.sid
        for event in events
        if event.sid is not None and harness_pattern.search(event.argv)
    )
    return ProcessTree(
        harness_pattern=harness_pattern,
        ancestors_by_pid=ancestors_by_pid,
        harness_session_ids=harness_session_ids,
    )


def process_events_for(
    attempts: Sequence[Attempt], events: Sequence[ProcessEvent]
) -> tuple[list[tuple[Attempt, ProcessEvent | None]], list[ProcessEvent]]:
    """Give each attempt the call that opened it, and the calls left over.

    A call matches the flow with its source port and destination whose start is nearest to the start of the call. A TCP flow starts with the SYN that the call sends, so before the call returns. A UDP flow starts with the first datagram, which can come later. A `connect()` that never returned has no source port on record, so it matches a TCP flow to its destination that began at its start, which is a guess.
    """
    by_port: dict[tuple[int, str, int], list[int]] = defaultdict(list)
    unreturned: list[int] = []
    for index, event in enumerate(events):
        if event.src_port is not None:
            by_port[(event.src_port, event.dst_ip, event.dst_port)].append(index)
        elif event.proto == "tcp":
            unreturned.append(index)
    used: set[int] = set()
    matches: list[tuple[Attempt, ProcessEvent | None]] = []
    for attempt in sorted(attempts, key=lambda attempt: attempt.flow.ts):
        flow = attempt.flow
        candidates = [
            index
            for index in by_port.get((flow.orig_port, flow.resp_ip, flow.resp_port), [])
            if index not in used and may_have_opened(events[index], flow)
        ]
        if not candidates and flow.proto == "tcp":
            candidates = [
                index
                for index in unreturned
                if index not in used
                and (events[index].dst_ip, events[index].dst_port)
                == (flow.resp_ip, flow.resp_port)
                and abs(flow.ts - events[index].start_ts)
                <= SAME_MOMENT_TOLERANCE_SECONDS
            ]
        if not candidates:
            matches.append((attempt, None))
            continue
        nearest = min(
            candidates, key=lambda index: abs(events[index].start_ts - flow.ts)
        )
        used.add(nearest)
        matches.append((attempt, events[nearest]))
    return matches, [event for index, event in enumerate(events) if index not in used]


def may_have_opened(event: ProcessEvent, flow: ZeekFlow) -> bool:
    """Tell whether a flow began when the call could have started it, i.e. a TCP flow with the call and a UDP flow with or after it."""
    if flow.proto == "tcp":
        return abs(flow.ts - event.start_ts) <= SAME_MOMENT_TOLERANCE_SECONDS
    return flow.ts >= event.start_ts - SAME_MOMENT_TOLERANCE_SECONDS


def is_attempt_without_flow(event: ProcessEvent) -> bool:
    """Tell whether a call left over sent something that Zeek should have seen, which a TCP `connect()` and a `sendto()` do, while a UDP `connect()` sends nothing."""
    return event.proto == "tcp" or event.call is ProcessCall.SENDTO


def names_by_answer_from[K](
    answers: Iterable[tuple[float, str, K]],
) -> dict[K, list[tuple[float, str]]]:
    """Give for each answer of name lookups, e.g. an address, the times and names of the lookups that gave it, in time order."""
    names: dict[K, list[tuple[float, str]]] = defaultdict(list)
    for ts, name, answer in sorted(answers, key=lambda answer: answer[0]):
        names[answer].append((ts, name))
    return names


def service_host_of(name: str) -> str:
    """Give the host of an SRV name without its service and protocol labels, e.g. `deb.debian.org` of `_http._tcp.deb.debian.org`."""
    labels = name.split(".")
    if len(labels) > 2 and labels[0].startswith("_") and labels[1].startswith("_"):
        return ".".join(labels[2:])
    return name


def name_asked_for(
    lookup: ZeekNameLookup | ProcessNameLookup,
    service_hosts_by_target: Mapping[str, Sequence[tuple[float, str]]],
) -> str:
    """Give the name that a program asked for, i.e. the host of the latest SRV lookup in `dns.log` at or before the lookup that answered with the looked-up name, else the looked-up name itself.

    apt looks up the SRV name `_http._tcp.deb.debian.org`, gets `debian.map.fastlydns.net` and looks up that name's address, so a connection without a TLS or HTTP name would otherwise be named after the server rather than after `deb.debian.org`.
    """
    asked = [
        host
        for ts, host in service_hosts_by_target.get(lookup.name, ())
        if ts <= lookup.ts
    ]
    return asked[-1] if asked else lookup.name


def process_host_of(
    event: ProcessEvent,
    names_by_pid_and_ip: Mapping[tuple[int, str], Sequence[tuple[float, str]]],
) -> str | None:
    """Give the name of the latest lookup of the same program that answered with the call's address before the call began."""
    before_call = [
        name
        for ts, name in names_by_pid_and_ip.get((event.pid, event.dst_ip), ())
        if ts <= event.start_ts
    ]
    return before_call[-1] if before_call else None


def connection_from(
    attempt: Attempt,
    event: ProcessEvent | None,
    tree: ProcessTree,
    zeek_names_by_ip: Mapping[str, Sequence[tuple[float, str]]],
    process_host: str | None,
) -> Connection:
    flow = attempt.flow
    result, deciding_flow = connection_result_of(attempt)
    host, host_source, dns_name_ambiguous = host_of(
        attempt, zeek_names_by_ip, process_host
    )
    bytes_out, bytes_in = bytes_of(attempt)
    return Connection(
        ts=flow.ts,
        proto=flow.proto,
        dst_ip=flow.resp_ip,
        dst_port=None if flow.proto == "icmp" else flow.resp_port,
        scope=scope_of(flow.resp_ip),
        result=result,
        records=ConnectionRecords.FLOW_ONLY
        if event is None
        else ConnectionRecords.BOTH,
        origin=origin_of(event, tree),
        host=host,
        host_source=host_source,
        dns_name_ambiguous=dns_name_ambiguous,
        zeek_conn_state=deciding_flow.conn_state if deciding_flow else None,
        zeek_progress_state=deciding_flow.progress_state if deciding_flow else None,
        bytes_out=bytes_out,
        bytes_in=bytes_in,
        requests=tuple(
            line for line in attempt.proxy_lines if line.kind is ProxyLineKind.HTTP
        ),
        proxy_error_kinds=tuple(
            line.kind for line in attempt.proxy_lines if line.kind in PROXY_ERROR_KINDS
        ),
        proxy_passthrough=any(
            line.kind is ProxyLineKind.TLS_PASSTHROUGH for line in attempt.proxy_lines
        ),
        exe=event.exe if event else None,
        argv=event.argv if event else None,
        proc_start=event.proc_start if event else None,
        ancestor_argvs=tuple(a.argv for a in event.ancestors) if event else None,
        harness_proc_start=harness_proc_start_of(event, tree) if event else None,
    )


def connection_from_unmatched_event(
    event: ProcessEvent, tree: ProcessTree, process_host: str | None
) -> Connection:
    """Make the row of a call that sent something while no flow of it is on record."""
    failed_before_sending = bool(event.return_code) and event.errno not in (
        0,
        LINUX_EINPROGRESS,
    )
    return Connection(
        ts=event.start_ts,
        proto=event.proto,
        dst_ip=event.dst_ip,
        dst_port=event.dst_port,
        scope=scope_of(event.dst_ip),
        result=ConnectionResult.REJECTED_LOCALLY
        if failed_before_sending
        else ConnectionResult.NO_FLOW_SEEN,
        records=ConnectionRecords.PROCESS_ONLY,
        origin=origin_of(event, tree),
        host=process_host,
        host_source=HostSource.PROCESS_NAME_LOOKUP if process_host else None,
        exe=event.exe,
        argv=event.argv,
        proc_start=event.proc_start,
        ancestor_argvs=tuple(a.argv for a in event.ancestors),
        harness_proc_start=harness_proc_start_of(event, tree),
    )


def connection_result_of(attempt: Attempt) -> tuple[ConnectionResult, ZeekFlow | None]:
    """Decide the result of an attempt, and give the flow that decided it.

    The flows that left the container decide, i.e. the proxy's upstream flows for a connection that a proxy took over, and the connection counts as connected when any of them did. A connection that reached Harbor's egress proxy with nothing leaving the container was blocked.
    """
    if attempt.upstream_flows:
        results = [
            (connection_result_from_flow(flow), flow) for flow in attempt.upstream_flows
        ]
        return next(
            (pair for pair in results if pair[0] is ConnectionResult.CONNECTED),
            results[0],
        )
    if attempt.proxy is LocalProxy.HARBOR_EGRESS or attempt.egress_legs:
        return ConnectionResult.BLOCKED, None
    if attempt.proxy is not None:
        tls_failed = any(
            line.kind is ProxyLineKind.TLS_FAILED_CLIENT for line in attempt.proxy_lines
        )
        return (
            ConnectionResult.PROXY_TLS_FAILED
            if tls_failed
            else ConnectionResult.NO_UPSTREAM
        ), None
    return connection_result_from_flow(attempt.flow), attempt.flow


def connection_result_from_flow(flow: ZeekFlow) -> ConnectionResult:
    """Decide the result of one flow from its Zeek state.

    A flow that Zeek calls unanswered or refused while its `history` holds no SYN, e.g. `SH` with history `F` for a lone FIN, is the end of a connection whose start Zeek did not see, so its result is unknown.
    """
    if flow.proto != "tcp":
        if flow.resp_bytes is None and flow.resp_pkts is None:
            return ConnectionResult.UNKNOWN
        return (
            ConnectionResult.ANSWERED
            if flow.resp_bytes or flow.resp_pkts
            else ConnectionResult.SENT
        )
    if flow.conn_state is None:
        return connection_result_from_progress_state(flow.progress_state)
    if flow.conn_state == "RSTR" and flow.orig_bytes and not flow.resp_bytes:
        return ConnectionResult.RESET_WITHOUT_REPLY
    result = CONNECTION_RESULT_OF_TCP_CONN_STATE.get(
        flow.conn_state, ConnectionResult.UNKNOWN
    )
    if (
        result in (ConnectionResult.NO_ANSWER, ConnectionResult.REFUSED)
        and flow.history is not None
        and not ZEEK_HISTORY_SYN_LETTERS & set(flow.history)
    ):
        return ConnectionResult.UNKNOWN
    return result


def connection_result_from_progress_state(
    progress_state: str | None,
) -> ConnectionResult:
    """Decide the result of a TCP flow that was still tracked when the trial ended, from the endpoint states of its last progress line."""
    if progress_state is None:
        return ConnectionResult.UNKNOWN
    originator, _, responder = progress_state.partition("/")
    if (originator, responder) == (TCP_SYN_SENT, TCP_INACTIVE):
        return ConnectionResult.NO_ANSWER
    if {originator, responder} <= {TCP_ESTABLISHED, TCP_CLOSED}:
        return ConnectionResult.CONNECTED
    return ConnectionResult.UNKNOWN


def bytes_of(attempt: Attempt) -> tuple[int | None, int | None]:
    """Give the bytes the program sent and received, as counted on the flows that left the container, else on the flow to the proxy.

    A connection that a proxy took over without an upstream flow received nothing from the destination, so it has 0 bytes in.
    """
    if attempt.upstream_flows:
        return (
            total_of(flow.orig_bytes for flow in attempt.upstream_flows),
            total_of(flow.resp_bytes for flow in attempt.upstream_flows),
        )
    if attempt.proxy is not None:
        return (attempt.to_proxy or attempt.flow).orig_bytes, 0
    return attempt.flow.orig_bytes, attempt.flow.resp_bytes


def host_of(
    attempt: Attempt,
    zeek_names_by_ip: Mapping[str, Sequence[tuple[float, str]]],
    process_host: str | None,
) -> tuple[str | None, HostSource | None, bool]:
    """Find the host name of a connection in the flows first, then in `dns.log`, then in the program's own lookups, and tell whether several names in `dns.log` fit."""
    evidence = [attempt.to_proxy or attempt.flow, *attempt.upstream_flows]
    found = [
        *((flow.tls_server_name, HostSource.TLS_SERVER_NAME) for flow in evidence),
        *(
            (host_name_of_header(flow.http_host), HostSource.HTTP_HOST)
            for flow in evidence
        ),
    ]
    for name, source in found:
        if name and not is_ip(name):
            return name.lower(), source, False
    before_flow = [
        name
        for ts, name in zeek_names_by_ip.get(attempt.flow.resp_ip, ())
        if ts <= attempt.flow.ts
    ]
    if before_flow:
        return before_flow[-1], HostSource.ZEEK_NAME_LOOKUP, len(set(before_flow)) > 1
    if process_host:
        return process_host, HostSource.PROCESS_NAME_LOOKUP, False
    return None, None, False


def host_name_of_header(http_host: str | None) -> str | None:
    """Give the name in a `Host` header without its port, e.g. `example.com` of `example.com:8080` and `::1` of `[::1]:80`."""
    if not http_host:
        return None
    try:
        return urlsplit(f"//{http_host}").hostname
    except ValueError:
        return None


def is_ip(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def scope_of(ip: str) -> Scope:
    address = ipaddress.ip_address(ip)
    if address.is_loopback:
        return Scope.LOOPBACK
    if address.is_private or address.is_link_local:
        return Scope.TASK_INTERNAL
    return Scope.EXTERNAL


def origin_of(event: ProcessEvent | None, tree: ProcessTree) -> Origin:
    if event is None:
        return Origin.UNKNOWN
    if tree.harness_pattern.search(event.argv):
        return Origin.HARNESS
    if has_harness_ancestor(event, tree) or event.sid in tree.harness_session_ids:
        return Origin.TOOL
    return Origin.OTHER


def has_harness_ancestor(event: ProcessEvent, tree: ProcessTree) -> bool:
    """Tell whether the harness is in the program's chain of ancestors, extended through the chains that other lines show above its last ancestor."""
    return any(
        tree.harness_pattern.search(ancestor.argv)
        for ancestor in extended_ancestors_of(event, tree)
    )


def harness_proc_start_of(event: ProcessEvent, tree: ProcessTree) -> float | None:
    """Give the earliest start on record of a harness process among the program and its extended chain of ancestors, or None when none has one."""
    program = ProcessAncestor(
        pid=event.pid, argv=event.argv, proc_start=event.proc_start
    )
    starts = [
        process.proc_start
        for process in (program, *extended_ancestors_of(event, tree))
        if process.proc_start is not None and tree.harness_pattern.search(process.argv)
    ]
    return min(starts, default=None)


def extended_ancestors_of(
    event: ProcessEvent, tree: ProcessTree
) -> list[ProcessAncestor]:
    """Give the program's chain of ancestors, nearest first, extended through the chains that other lines show above its last ancestor.

    `connlog.so` keeps only the nearest ancestors of a program, so the chain of a deep tool, e.g. `pip` starting `python` again and again, reaches the harness only through the line of an ancestor.
    """
    ancestors = list(event.ancestors)
    chain = event.ancestors
    seen_pids = {event.pid}
    while chain:
        last_pid = chain[-1].pid
        if last_pid in seen_pids:
            break
        seen_pids |= {ancestor.pid for ancestor in chain}
        chain = tree.ancestors_by_pid.get(last_pid, ())
        ancestors += chain
    return ancestors


if __name__ == "__main__":
    main()
