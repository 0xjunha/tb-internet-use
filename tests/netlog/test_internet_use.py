"""Test `netlog/internet_use.py` on made-up connection summaries."""

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from netlog_modules import netlog_module

internet_use = netlog_module("internet_use")
summarize = netlog_module("summarize")
netrecord = netlog_module("netrecord")

COLUMNS = list(internet_use.INTERNET_USE_COLUMNS)
STEPS = [
    summarize.TrajectoryStep(
        step_id=2, ts=0.0, tools=("Bash", None), commands=(), url_hosts=frozenset()
    )
]


def connection(**changes: Any) -> Any:
    """Give an external connection of a tool from step 2, with the given fields changed."""
    base = summarize.ConnectionSummary(
        ts=1.0,
        proto="tcp",
        host="pypi.org",
        host_source="tls-sni",
        dns_name_ambiguous=False,
        dst_ip="151.101.0.223",
        dst_port=443,
        scope="external",
        result="connected",
        host_allowed=None,
        bytes_out=100,
        bytes_in=2048,
        records="both",
        origin=netrecord.Origin.TOOL,
        program="pip",
        candidate_step_id=2,
        step_command_match=True,
        requests=(),
        proxy_error_kinds=(),
        proxy_passthrough=False,
    )
    return replace(base, **changes)


def request(path: str | None = "/simple/pkg/", status: int | None = 200) -> Any:
    return summarize.RequestSummary(
        method="GET", host="pypi.org", path=path, status=status, resp_bytes=10
    )


def table_of(
    connections: list[Any], *, has_proxy_record: bool = True
) -> list[dict[str, str]]:
    """Give the written table as one dict of column name to cell per row."""
    rows = internet_use.internet_use_rows_from(
        connections, STEPS, has_proxy_record=has_proxy_record
    )
    header, *lines = internet_use.internet_use_tsv_of(rows).splitlines()
    assert header.split("\t") == COLUMNS
    return [dict(zip(COLUMNS, line.split("\t"), strict=True)) for line in lines]


# Changes to both connections, then changes to the second only.
KEY_PART_CASES = [
    ("origin", {}, {"origin": netrecord.Origin.OTHER}),
    ("step", {}, {"candidate_step_id": None}),
    ("program", {}, {"program": "curl"}),
    ("host", {}, {"host": "files.pythonhosted.org"}),
    ("address without a host", {"host": None}, {"dst_ip": "151.101.64.223"}),
    ("port", {}, {"dst_port": 80}),
]


def test_connections_with_the_same_key_share_a_row_and_other_scopes_are_left_out():
    """Only external connections reach the internet, so a loopback connection must not raise the count."""
    connections = [
        connection(ts=1.0),
        connection(ts=2.0, result="refused", bytes_out=50),
        connection(ts=3.0, scope="loopback", dst_ip="127.0.0.1"),
    ]

    (row,) = table_of(connections)

    assert (row["connections"], row["sent"]) == ("2", "150B")


@pytest.mark.parametrize(
    ("case", "shared_changes", "second_changes"),
    KEY_PART_CASES,
    ids=[case[0] for case in KEY_PART_CASES],
)
def test_each_part_of_the_key_gives_its_own_row(
    case: str, shared_changes: dict[str, Any], second_changes: dict[str, Any]
):
    first = connection(ts=1.0, **shared_changes)
    second = connection(ts=2.0, **shared_changes | second_changes)

    rows = table_of([first, second])

    assert [row["connections"] for row in rows] == ["1", "1"]


def test_one_host_named_by_two_sources_gives_two_rows_that_split_the_counts():
    """A name from `process-lookup-guess` is a guess, so its connections must not add to those whose name the TLS handshake gave."""
    connections = [
        connection(ts=1.0, bytes_out=100),
        connection(ts=2.0, host_source="process-lookup-guess", bytes_out=1000),
        connection(ts=3.0, result="refused", bytes_out=50),
    ]

    rows = table_of(connections)

    assert [
        (row["host"], row["host_source"], row["connections"], row["result"])
        for row in rows
    ] == [
        ("pypi.org", "tls-sni", "2", "connected×1 refused×1"),
        ("pypi.org", "process-lookup-guess", "1", "connected×1"),
    ]
    assert [row["sent"] for row in rows] == ["150B", "1000B"]


def test_a_row_without_a_host_name_shows_the_address_and_no_host_source():
    (row,) = table_of([connection(host=None, host_source=None)])

    assert (row["host"], row["host_source"]) == ("151.101.0.223", "-")


def test_a_row_counts_mixed_results_and_statuses_the_most_frequent_first():
    """Values of the same count keep the order in which they were first seen."""
    connections = [
        connection(ts=1.0, requests=(request(status=404),)),
        connection(ts=2.0, result="reset_without_reply"),
        connection(ts=3.0, result="reset_without_reply"),
        connection(ts=4.0, requests=(request(status=200), request(status=None))),
    ]

    (row,) = table_of(connections)

    assert row["result"] == "connected×2 reset_without_reply×2"
    assert (row["requests"], row["status"]) == ("3", "404×1 200×1 ?×1")


def test_a_row_without_a_step_has_no_tool_and_no_step_match():
    (row,) = table_of(
        [
            connection(
                candidate_step_id=None,
                step_command_match=None,
                origin=netrecord.Origin.SETUP,
            )
        ]
    )

    assert (row["step"], row["tool"], row["step_matches_command"]) == ("-", "-", "-")


def test_a_row_of_a_step_names_every_call_of_the_step_with_a_question_mark_for_a_nameless_one():
    (row,) = table_of([connection()])

    assert (row["step"], row["tool"]) == ("2", "Bash,?")


STEP_COMMAND_MATCH_CASES = [
    ("all match", (True, True), "yes"),
    ("none matches", (False,), "no"),
    ("some match", (True, False), "mixed"),
    # A bare `yes` would claim that every connection matched.
    ("some without a match on record", (True, None), "yes+?"),
]


@pytest.mark.parametrize(
    ("case", "step_command_matches", "expected"),
    STEP_COMMAND_MATCH_CASES,
    ids=[case[0] for case in STEP_COMMAND_MATCH_CASES],
)
def test_step_matches_command_tells_agreement_and_marks_connections_without_a_match(
    case: str, step_command_matches: tuple[bool | None, ...], expected: str
):
    connections = [
        connection(ts=float(n), step_command_match=match)
        for n, match in enumerate(step_command_matches)
    ]

    (row,) = table_of(connections)

    assert row["step_matches_command"] == expected


@pytest.mark.parametrize(
    ("host_allowed", "expected"), [(True, "yes"), (False, "no"), (None, "-")]
)
def test_host_allowed_is_yes_no_or_a_dash_where_the_question_does_not_apply(
    host_allowed: bool | None, expected: str
):
    (row,) = table_of([connection(host_allowed=host_allowed)])

    assert row["host_allowed"] == expected


def test_connections_before_and_after_the_agent_phase_end_get_their_own_rows():
    """`host_allowed` turns null for a connection that began after the agent phase, so one row would mix `no` with null."""
    rows = table_of(
        [connection(ts=1.0, host_allowed=False), connection(ts=2.0, host_allowed=None)]
    )

    assert [row["host_allowed"] for row in rows] == ["no", "-"]


def test_without_proxy_records_the_request_columns_are_empty_rather_than_zero():
    """A 0 would claim that mitmproxy ran and saw no request."""
    (without_proxy,) = table_of([connection()], has_proxy_record=False)
    (with_proxy,) = table_of([connection()], has_proxy_record=True)

    assert (without_proxy["requests"], without_proxy["status"]) == ("-", "-")
    assert (with_proxy["requests"], with_proxy["status"]) == ("0", "-")


BYTE_TOTAL_CASES = [
    ("all known", (1000, 48), "1.0K"),
    ("some missing", (3 * 1024 * 1024, None), "3.0M+?"),
    ("all missing", (None, None), "?"),
    # 1,048,575 bytes is 1023.999 K, which rounds to 1024.0 K.
    ("just below a unit", (1024 * 1024 - 1,), "1.0M"),
    ("gigabytes", (5 * 1024**3 // 2,), "2.5G"),
]


@pytest.mark.parametrize(
    ("case", "byte_counts", "expected"),
    BYTE_TOTAL_CASES,
    ids=[case[0] for case in BYTE_TOTAL_CASES],
)
def test_bytes_are_summed_and_a_missing_count_is_marked(
    case: str, byte_counts: tuple[int | None, ...], expected: str
):
    assert internet_use.byte_total_text_of(byte_counts) == expected


def test_example_paths_keep_the_first_three_distinct_paths_whole_and_mark_a_passthrough():
    """Paths stay as `connections.jsonl` gives them, so a path in the table can be found there."""
    long_path = "/packages/" + "a" * 60
    connections = [
        connection(
            ts=1.0,
            requests=tuple(request(p) for p in (long_path, "/b", long_path, "/c")),
        ),
        connection(ts=2.0, requests=(request("/d"), request(None))),
        connection(ts=3.0, proxy_passthrough=True),
    ]

    (row,) = table_of(connections)

    assert row["example_paths"] == f"{long_path}, /b, /c (+1 more) (passthrough)"


def test_rows_follow_the_time_of_their_first_connection():
    connections = [
        connection(ts=5.0, host="b.example"),
        connection(ts=1.0, host="a.example"),
        connection(ts=9.0, host="a.example"),
        connection(ts=3.0, host="c.example"),
    ]

    assert [row["host"] for row in table_of(connections)] == [
        "a.example",
        "c.example",
        "b.example",
    ]


def test_a_tab_newline_or_backslash_in_a_value_is_escaped_and_keeps_the_line_whole():
    """`table_of` splits with `str.splitlines`, which also splits at U+0085, U+2028 and U+2029."""
    (row,) = table_of([connection(program="a\tb\nc\r\\d\x00e\x85f g ")])

    assert row["program"] == "a\\tb\\nc\\r\\\\d\\x00e\\x85f\\u2028g\\u2029"


def test_a_lone_surrogate_is_escaped_so_the_cell_can_be_written_as_utf_8():
    cell = internet_use.tsv_cell_of("a\udcffb")

    assert cell == "a\\udcffb"
    assert cell.encode("utf-8") == b"a\\udcffb"


PROGRAM_CELL_CASES = [
    ("formula", "=HYPERLINK()", "'=HYPERLINK()"),
    ("plus", "+1", "'+1"),
    ("at sign", "@sum", "'@sum"),
    ("leading dash", "-cmd", "'-cmd"),
    ("empty", "", "-"),
]


@pytest.mark.parametrize(
    ("case", "program", "expected"),
    PROGRAM_CELL_CASES,
    ids=[case[0] for case in PROGRAM_CELL_CASES],
)
def test_a_cell_that_a_spreadsheet_would_run_as_a_formula_starts_with_a_quote(
    case: str, program: str, expected: str
):
    """A lone `-` is the marker of a cell without a value, e.g. the `port` of ICMP, and stays bare."""
    (row,) = table_of([connection(program=program, dst_port=None)])

    assert (row["program"], row["port"]) == (expected, "-")


def test_the_table_is_written_as_utf_8_whatever_the_locale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """A locale such as ISO 8859-1 is stood in for by a `write_text` whose default encoding is Latin-1."""
    write_text = Path.write_text

    def write_text_in_latin_1(path: Path, text: str, encoding: str | None = None):
        return write_text(path, text, encoding=encoding or "latin-1")

    monkeypatch.setattr(Path, "write_text", write_text_in_latin_1)
    (tmp_path / "result.json").write_text('{"agent_info": {"name": "oracle"}}')
    run, _, _ = summarize.summarize_trial(tmp_path, run_options={})

    summarize.write_trial_summary(
        run, STEPS, [connection(program="café")], tmp_path / "out"
    )

    text = (tmp_path / "out" / "internet_use.tsv").read_bytes().decode("utf-8")
    assert "\tcafé\t" in text and "connected×1" in text


def test_the_written_table_holds_no_credential_and_keeps_its_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The table goes through `without_tokens` as the other files do, while its counts stay numbers until then, so a credential `1` cannot change a count of 1."""
    credential = "zqxw-fake-credential"
    monkeypatch.setenv("NETLOG_TEST_TOKEN", credential)
    monkeypatch.setenv("DEBUG_TOKEN", "1")
    (tmp_path / "result.json").write_text('{"agent_info": {"name": "oracle"}}')
    run, _, _ = summarize.summarize_trial(tmp_path, run_options={})
    connections = [connection(requests=(request(f"/x/{credential}"),))]

    summarize.write_trial_summary(run, STEPS, connections, tmp_path / "out")

    header, line = (tmp_path / "out" / "internet_use.tsv").read_text().splitlines()
    row = dict(zip(header.split("\t"), line.split("\t"), strict=True))
    assert row["example_paths"] == "/x/[token]"
    assert (row["connections"], row["requests"]) == ("1", "-")
