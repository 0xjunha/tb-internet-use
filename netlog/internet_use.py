"""Group the external connections of one trial into the rows of `internet_use.tsv`, a table that a person reads beside `connections.jsonl`.

`connections.jsonl` has a line per connection attempt, e.g. 1,240 lines in one trial, most of them repeats of one program reaching one host. A row of the table stands for every external connection with the same origin, candidate step, program, host, host source, port and `host_allowed`, so the table shows in a few dozen rows who reached what and when.

Only external connections are rows, since loopback and task-internal connections never reach the internet. The sum of `connections` over the rows of an origin therefore equals `external_connections_by_origin` of `run.json`.
"""

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from netrecord import Origin, Scope

if TYPE_CHECKING:
    from summarize import ConnectionSummary, TrajectoryStep

# The columns of the table in their order, as the user named them.
INTERNET_USE_COLUMNS = (
    "origin",
    "step",
    "tool",
    "program",
    "host",
    "host_source",
    "port",
    "connections",
    "result",
    "host_allowed",
    "requests",
    "status",
    "sent",
    "received",
    "step_matches_command",
    "example_paths",
)
# How many request paths `example_paths` shows. The cell gives examples for a person to read and says how many it leaves out, while `connections.jsonl` holds every path.
EXAMPLE_PATH_COUNT = 3
# Characters that would break a line of the table or hide in it, i.e. the backslash of the escapes, the control characters such as a tab, a line feed and a carriage return, the line separators that `str.splitlines` also splits at, and the halves of a UTF-16 pair that come alone, e.g. from an escape such as `\udcff` in a JSON line of a recorder, which UTF-8 cannot encode.
TSV_ESCAPED_CHARACTERS = re.compile(r"[\\\x00-\x1f\x7f\x85\u2028\u2029\ud800-\udfff]")
TSV_ESCAPES = {"\\": "\\\\", "\t": "\\t", "\n": "\\n", "\r": "\\r"}
# First characters that make a spreadsheet read a cell as a formula. A lone `-` is the marker of a cell without a value and stays as it is.
FORMULA_FIRST_CHARACTERS = ("=", "+", "@", "-")

# The values that put connections into one row, i.e. the origin, the candidate step id, the program, the host or address, the host source, the port and `host_allowed`.
type InternetUseRowKey = tuple[
    Origin, int | None, str | None, str, str | None, int | None, bool | None
]


@dataclass(frozen=True)
class InternetUseRow:
    """A group of external connections of one trial with the same origin, candidate step, program, host, host source, port and `host_allowed`, one line of `internet_use.tsv`.

    It holds the values of its connections as `connections.jsonl` gives them, and `internet_use_tsv_of` writes them as counts and sums.
    """

    origin: Origin
    # The `candidate_step_id` of the connections. None for connections without a candidate step, e.g. those of `setup`.
    step_id: int | None
    # The tool names of the candidate step's calls in their order, e.g. `("Bash", "Bash")`, which shows that several calls of the step could have made the connections.
    tools: tuple[str | None, ...]
    program: str | None
    # The host name, or the destination address when no name is on record.
    host: str
    # The `host_source` of the connections, e.g. `tls-sni`, which tells a host name read from the connection from a guess. None when no name is on record.
    host_source: str | None
    port: int | None
    connection_count: int
    # Each result with its number of connections, the most frequent first.
    result_counts: tuple[tuple[str, int], ...]
    # The `host_allowed` of the connections, a part of the key since connections to one host can begin before and after the agent phase ends.
    host_allowed: bool | None
    # The requests that mitmproxy read on the connections. None when the trial has no mitmproxy records, since 0 would claim that a proxy saw no request.
    request_count: int | None
    # Each response status with its number of requests, the most frequent first.
    status_counts: tuple[tuple[int | None, int], ...]
    # The `bytes_out` and `bytes_in` of each connection, None where Zeek gave no count.
    bytes_out: tuple[int | None, ...]
    bytes_in: tuple[int | None, ...]
    # The `step_command_match` of each connection, None where no match is on record.
    step_command_matches: tuple[bool | None, ...]
    # The distinct request paths in the order they were first sent, as `connections.jsonl` gives them.
    paths: tuple[str, ...]
    # Whether mitmproxy passed any of the connections through unread, which explains a row without paths.
    proxy_passthrough: bool


def internet_use_rows_from(
    connections: list[ConnectionSummary],
    steps: list[TrajectoryStep],
    *,
    has_proxy_record: bool,
) -> list[InternetUseRow]:
    """Group the external connections into rows in the order of each row's first connection.

    The key holds only values that the table shows, so a row can mix protocols, e.g. TCP and UDP to port 443, which shows in `result`. Credentials are replaced after grouping, so two rows can look the same when their hosts differ only inside a credential. `host_allowed` is part of the key, since connections of one program to one host can begin before and after the agent phase ends.
    """
    tools_by_step_id = {step.step_id: step.tools for step in steps}
    connections_by_key: dict[InternetUseRowKey, list[ConnectionSummary]] = {}
    for connection in sorted(connections, key=lambda c: c.ts):
        if connection.scope != Scope.EXTERNAL:
            continue
        key = (
            connection.origin,
            connection.candidate_step_id,
            connection.program,
            connection.host or connection.dst_ip,
            connection.host_source,
            connection.dst_port,
            connection.host_allowed,
        )
        connections_by_key.setdefault(key, []).append(connection)
    return [
        internet_use_row_of(
            members,
            tools_by_step_id.get(members[0].candidate_step_id, ()),
            has_proxy_record=has_proxy_record,
        )
        for members in connections_by_key.values()
    ]


def internet_use_row_of(
    connections: list[ConnectionSummary],
    tools: tuple[str | None, ...],
    *,
    has_proxy_record: bool,
) -> InternetUseRow:
    """Gather the values of the connections of one key into a row, taking the key's values from the first connection."""
    first = connections[0]
    requests = [request for c in connections for request in c.requests]
    return InternetUseRow(
        origin=first.origin,
        step_id=first.candidate_step_id,
        tools=tools if first.candidate_step_id is not None else (),
        program=first.program,
        host=first.host or first.dst_ip,
        host_source=first.host_source,
        port=first.dst_port,
        connection_count=len(connections),
        result_counts=tuple(Counter(c.result for c in connections).most_common()),
        host_allowed=first.host_allowed,
        request_count=len(requests) if has_proxy_record else None,
        status_counts=tuple(Counter(r.status for r in requests).most_common()),
        bytes_out=tuple(c.bytes_out for c in connections),
        bytes_in=tuple(c.bytes_in for c in connections),
        step_command_matches=tuple(c.step_command_match for c in connections),
        paths=tuple(dict.fromkeys(r.path for r in requests if r.path)),
        proxy_passthrough=any(c.proxy_passthrough for c in connections),
    )


def internet_use_tsv_of(rows: Iterable[InternetUseRow]) -> str:
    r"""Give the rows as tab-separated lines under a line of the column names, to be read with a plain split at tabs or with `csv` and `QUOTE_NONE`.

    A cell without a value is `-`. A value that the records lack inside a cell is `?`, e.g. a byte count that Zeek did not give. A backslash, tab, line feed or carriage return inside a value is written as `\\`, `\t`, `\n` or `\r`, any other control character as `\x` and two hex digits, and U+2028, U+2029 and a lone surrogate, i.e. U+D800 to U+DFFF, as `\u` and four, so a value cannot break a line, the table holds no invisible character and it can be written as UTF-8. A cell that a spreadsheet would read as a formula gets a `'` in front.
    """
    lines = [INTERNET_USE_COLUMNS] + [cells_of(row) for row in rows]
    return "".join("\t".join(map(tsv_cell_of, line)) + "\n" for line in lines)


def cells_of(row: InternetUseRow) -> tuple[str, ...]:
    """Give the text of each column of a row, in the order of `INTERNET_USE_COLUMNS`."""
    return (
        str(row.origin),
        cell_text_of(row.step_id),
        ",".join(part_text_of(tool) for tool in row.tools) or "-",
        cell_text_of(row.program),
        cell_text_of(row.host),
        cell_text_of(row.host_source),
        cell_text_of(row.port),
        str(row.connection_count),
        counts_text_of(row.result_counts),
        yes_or_no_text_of(row.host_allowed),
        cell_text_of(row.request_count),
        counts_text_of(row.status_counts),
        byte_total_text_of(row.bytes_out),
        byte_total_text_of(row.bytes_in),
        step_command_match_text_of(row.step_command_matches),
        example_paths_text_of(row.paths, proxy_passthrough=row.proxy_passthrough),
    )


def cell_text_of(value: object | None) -> str:
    """Give the text of a value that fills a cell alone, `-` when it is None or empty."""
    return "-" if value is None or value == "" else str(value)


def part_text_of(value: object | None) -> str:
    """Give the text of one of several values in a cell, `?` when it is None or empty."""
    return "?" if value is None or value == "" else str(value)


def counts_text_of(value_counts: tuple[tuple[object, int], ...]) -> str:
    """Give each value with its count, e.g. `connected×3 refused×1`, the most frequent first and values of the same count in the order first seen, or `-` when there is none."""
    texts = [f"{part_text_of(value)}×{count}" for value, count in value_counts]
    return " ".join(texts) or "-"


def byte_total_text_of(byte_counts: tuple[int | None, ...]) -> str:
    """Give the sum of the known byte counts, with `+?` after it when some counts are missing and `?` alone when all are."""
    known = [count for count in byte_counts if count is not None]
    if not known:
        return "?"
    total = byte_count_text_of(sum(known))
    return total if len(known) == len(byte_counts) else total + "+?"


def byte_count_text_of(byte_count: int) -> str:
    """Give a byte count in B, or in K, M or G with one decimal, where K is 1,024 bytes, taking the next unit when the rounded value would reach 1,024, e.g. `1.0M` and not `1024.0K` for 1,048,575."""
    if byte_count < 1024:
        return f"{byte_count}B"
    size = byte_count / 1024
    for unit in ("K", "M"):
        if round(size, 1) < 1024:
            return f"{size:.1f}{unit}"
        size /= 1024
    return f"{size:.1f}G"


def yes_or_no_text_of(value: bool | None) -> str:
    """Give `yes` or `no` for a boolean, and `-` for None."""
    if value is None:
        return "-"
    return "yes" if value else "no"


def step_command_match_text_of(step_command_matches: tuple[bool | None, ...]) -> str:
    """Give `yes`, `no` or `mixed` for the matches on record, with `+?` after it when some connections have none, and `-` when none has one."""
    known = {match for match in step_command_matches if match is not None}
    if not known:
        return "-"
    text = "mixed" if len(known) == 2 else ("yes" if True in known else "no")
    return text + "+?" if None in step_command_matches else text


def example_paths_text_of(paths: tuple[str, ...], *, proxy_passthrough: bool) -> str:
    """Give the first paths, e.g. `/simple/pkg/, /pkg.whl (+2 more)`, and add `(passthrough)` when mitmproxy passed a connection through unread."""
    text = ", ".join(paths[:EXAMPLE_PATH_COUNT])
    if len(paths) > EXAMPLE_PATH_COUNT:
        text += f" (+{len(paths) - EXAMPLE_PATH_COUNT} more)"
    if proxy_passthrough:
        text = f"{text} (passthrough)" if text else "(passthrough)"
    return text or "-"


def tsv_cell_of(text: str) -> str:
    """Give the text of a cell with the characters of `TSV_ESCAPED_CHARACTERS` escaped and a `'` in front when a spreadsheet would read it as a formula."""
    escaped = TSV_ESCAPED_CHARACTERS.sub(lambda match: escape_of(match[0]), text)
    if escaped.startswith(FORMULA_FIRST_CHARACTERS) and escaped != "-":
        return "'" + escaped
    return escaped


def escape_of(character: str) -> str:
    """Give the escape of a character of `TSV_ESCAPED_CHARACTERS`."""
    if character in TSV_ESCAPES:
        return TSV_ESCAPES[character]
    code = ord(character)
    return f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}"
