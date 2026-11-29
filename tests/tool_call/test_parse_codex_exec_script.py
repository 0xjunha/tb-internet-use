"""Tests for parse_codex_exec_script.py, with made-up scripts shaped as in the trajectories."""

import pytest

from tb_internet_use.tool_call.model import (
    OtherAction,
    WebFetchAction,
    WebFindAction,
    WebSearchAction,
)
from tb_internet_use.tool_call.parse_codex_exec_script import (
    actions_from_web_run_argument,
    parse_codex_exec_script,
)


@pytest.mark.parametrize(
    ("code", "argument"),
    [
        (
            'tools.x({cmd: "ls", yield_time_ms: 1000})',
            {"cmd": "ls", "yield_time_ms": 1000},
        ),
        ('tools.x({"cmd": "ls"})', {"cmd": "ls"}),
        ('const c = "ls";\ntools.x({cmd: c})', {"cmd": "ls"}),
        # Without a semicolon the name that starts the next statement ends the value.
        ('const c = "ls"\ntools.x({cmd: c})', {"cmd": "ls"}),
        (
            'const cmd = `ls`; tools.x({cmd, workdir: "/w"})',
            {"cmd": "ls", "workdir": "/w"},
        ),
        ('const d = "/a"; tools.x({cmd: `ls ${d}/b`})', {"cmd": "ls /a/b"}),
        ('const d = "/a"; const p = `${d}/b`; tools.x({cmd: p})', {"cmd": "/a/b"}),
        ('const $c = "ls"; tools.x({cmd: $c})', {"cmd": "ls"}),
        ("tools.x({cmd: String.raw`a\\d`})", {"cmd": "a\\d"}),
        (
            "tools.x({session_id: 0x1F, chars: '\\u0003'})",
            {"session_id": 31, "chars": "\x03"},
        ),
        (
            'tools.x({a: 1.5, b: 1e3, c: .5, d: 10n, e: true, f: null, g: ["a", 1]})',
            {
                "a": 1.5,
                "b": 1000.0,
                "c": 0.5,
                "d": 10,
                "e": True,
                "f": None,
                "g": ["a", 1],
            },
        ),
        (
            'tools.x({cmd: "a\\"b\\\\c\\td\\x41\\u{42}\\r\\b\\f\\v\\0\\\nz"})',
            {"cmd": 'a"b\\c\tdAB\r\b\f\v\0z'},
        ),
        ('tools.x({cmd: "\\uD83D\\uDE00"})', {"cmd": "\U0001f600"}),  # a surrogate pair
        ("tools.x({cmd: `a\\`b\\` \\${x} \\n`})", {"cmd": "a`b` ${x} \n"}),
        (
            "const n = 1.0; tools.x({cmd: `${n} ${true} ${null}`})",
            {"cmd": "1 true null"},
        ),
    ],
)
def test_literal_arguments_are_read(code: str, argument: dict[str, object]):
    assert parse_codex_exec_script(code) == [("x", argument)]


@pytest.mark.parametrize(
    "code",
    [
        'tools.x({cmd: "a" + b, workdir: "/w"})',
        'tools.x({cmd: "a" in b, workdir: "/w"})',
        'tools.x({cmd: f({a: 1}), workdir: "/w"})',
        'tools.x({cmd: ["a", c], workdir: "/w"})',
        'const c = "a" + b; tools.x({cmd: c, workdir: "/w"})',
        "const c = String.raw`a``b`; tools.x({cmd: c, workdir: '/w'})",  # a tagged call
        'let c = "ls"; tools.x({cmd: c, workdir: "/w"})',
        'let c = "a"; { const c = "b"; } tools.x({cmd: c, workdir: "/w"})',
        'for (const c of ["a", "b"]) tools.x({cmd: c, workdir: "/w"})',
        # A const whose value the script changes, by a method of an array or by an assignment to a part of it.
        'const cs = []; cs.push("ls"); cs.map((c) => tools.x({cmd: c, workdir: "/w"}))',
        'const j = {cmd: "a"}; j.cmd = "b"; tools.x({cmd: j.cmd, workdir: "/w"})',
        'const cs = ["a"]; cs[0] += " -q"; for (const c of cs) tools.x({cmd: c, workdir: "/w"})',
        # An array with an item that is not a literal, or a loop that is not read.
        'const cs = ["a", b]; cs.map((c) => tools.x({cmd: c, workdir: "/w"}))',
        'let cs = ["a"]; cs.map((c) => tools.x({cmd: c, workdir: "/w"}))',
        'const cs = ["a"]; cs.forEach((c) => tools.x({cmd: c, workdir: "/w"}))',
        'const cs = ["a"]; for (let c of cs) tools.x({cmd: c, workdir: "/w"})',
        # The loop parameter hides a const of the same name.
        'const c = "a"; cs.map((c) => tools.x({cmd: c, workdir: "/w"}))',
        # A parameter that the body assigns or declares again, or that binds nothing.
        'const cs = ["a"]; cs.map((c) => { c += " -q"; return tools.x({cmd: c, workdir: "/w"}); })',
        'const cs = ["a"]; cs.map((c) => { const c = f(); return tools.x({cmd: c, workdir: "/w"}); })',
        'const cs = [["a", "b"]]; cs.map(([k, c = "x"]) => tools.x({cmd: c, workdir: "/w"}))',
        'const i = "a"; const cs = ["a"]; cs.map((c, i) => tools.x({cmd: i, workdir: "/w"}))',
        # A hole or a part that is not known, or a concatenation.
        'const cs = ["a"]; cs.map((c) => tools.x({cmd: `${c} ${d}`, workdir: "/w"}))',
        'const cs = ["a"]; cs.map((c) => tools.x({cmd: "cd /a && " + c, workdir: "/w"}))',
        'const cs = [{dir: "a"}]; cs.map((c) => tools.x({cmd: c.cmd, workdir: "/w"}))',
        'const cs = ["a"]; cs.map((c) => tools.x({cmd: c.length, workdir: "/w"}))',
        'const cs = ["a"]; tools.x({cmd: cs[1], workdir: "/w"})',
        'const cs = [["a"]]; cs.map(([k, c]) => tools.x({cmd: c, workdir: "/w"}))',
        'const cs = ["a"]; cs.map(({c}) => tools.x({cmd: c, workdir: "/w"}))',
        # An array or object that other code may change, through an alias, a function or a loop that changes its items.
        'const cs = ["a"]; const d = cs; d.push("b"); cs.map((c) => tools.x({cmd: c, workdir: "/w"}))',
        'const cs = ["a"]; mutate(cs); cs.map((c) => tools.x({cmd: c, workdir: "/w"}))',
        'const j = {cmd: "a"}; Object.assign(j, {cmd: "b"}); tools.x({cmd: j.cmd, workdir: "/w"})',
        'const js = [{cmd: "a"}]; js.forEach((j) => { j.cmd = "b"; }); js.map((j) => tools.x({cmd: j.cmd, workdir: "/w"}))',
        'const js = [{cmd: "a"}]; js.map((j) => { j.cmd = "b"; }); js.map((j) => tools.x({cmd: j.cmd, workdir: "/w"}))',
        'const j = {cmd: "a"}; delete j.cmd; tools.x({cmd: j.cmd, workdir: "/w"})',
        'const cs = ["a"]; [cs[0]] = ["b"]; cs.map((c) => tools.x({cmd: c, workdir: "/w"}))',
        'const n = ["a"]; ++n[0]; tools.x({cmd: n[0], workdir: "/w"})',
        'const cs = [["a", "b"]]; cs.map(([k, c]) => { [k, c] = [c, k]; return tools.x({cmd: c, workdir: "/w"}); })',
        # A parameter of a function or of `catch` may hide a const anywhere.
        'const cmd = "a"; const run = (cmd) => tools.x({cmd, workdir: "/w"}); run("b")',
        'const cmd = "a"; function run(cmd) { tools.x({cmd, workdir: "/w"}); }',
        'const e = "a"; try {} catch (e) { tools.x({cmd: e, workdir: "/w"}); }',
        # A computed key may be any key.
        'const k = "cmd"; tools.x({cmd: "a", [k]: b, workdir: "/w"})',
    ],
)
def test_a_value_that_is_not_a_literal_is_left_out(code: str):
    assert parse_codex_exec_script(code) == [("x", {"workdir": "/w"})]


@pytest.mark.parametrize(
    ("code", "calls"),
    [
        (
            'const cs = [["install", "npm install"], ["build", "npm run build"]]; await Promise.all(cs.map(async ([label, cmd]) => tools.x({cmd})));',
            [("x", {"cmd": "npm install"}), ("x", {"cmd": "npm run build"})],
        ),
        (
            'const ds = ["/a", "/b"]; for (const d of ds) { await tools.x({cmd: `ls ${d}`}); }',
            [("x", {"cmd": "ls /a"}), ("x", {"cmd": "ls /b"})],
        ),
        (
            'const ps = [["a", 1], ["b", 2]]; for (const [cmd, n] of ps) tools.x({cmd, n}); tools.y({})',
            [("x", {"cmd": "a", "n": 1}), ("x", {"cmd": "b", "n": 2}), ("y", {})],
        ),
        (
            'const js = [{name: "a", cmd: "ls"}]; js.map(({name, cmd}) => tools.x({cmd}))',
            [("x", {"cmd": "ls"})],
        ),
        (
            'const js = [{cmd: "ls"}, {cmd: "pwd"}]; js.map((j) => tools.x({cmd: j.cmd}))',
            [("x", {"cmd": "ls"}), ("x", {"cmd": "pwd"})],
        ),
        (
            'const js = [["a", "ls"]]; js.map(j => tools.x({cmd: j[1], n: j["length"]}))',
            [("x", {"cmd": "ls"})],
        ),
        (
            'const js = [{cmd: "ls", workdir: "/a"}]; js.map((j) => tools.x({...j, workdir: "/w"}))',
            [("x", {"cmd": "ls", "workdir": "/w"})],
        ),
        (
            'const js = [["a", "ls"]]; js.map(([, cmd], i) => tools.x({cmd, i}))',
            [("x", {"cmd": "ls"})],
        ),
        (
            'const as = ["1", "2"]; const bs = ["x"]; for (const a of as) { for (const b of bs) tools.x({cmd: `${a}${b}`}); }',
            [("x", {"cmd": "1x"}), ("x", {"cmd": "2x"})],
        ),
        # The array may also be read by a part, a reading method or a tool call.
        (
            'const cs = ["a", "b"]; tools.y({n: cs.length, s: cs.join(" "), cs}); cs.map((c) => tools.x({cmd: c}))',
            [("y", {"cs": ["a", "b"]}), ("x", {"cmd": "a"}), ("x", {"cmd": "b"})],
        ),
        # A call that does not read the parameter still runs once per item, and a branch after the last call does not stop that.
        (
            'const cs = ["a", "b"]; cs.map(async () => { const r = await tools.x({cmd: "ls"}); return r.ok ? 1 : 0; })',
            [("x", {"cmd": "ls"}), ("x", {"cmd": "ls"})],
        ),
        ("const cs = []; cs.map((c) => tools.x({cmd: c}))", []),
    ],
)
def test_a_call_in_a_loop_over_a_known_array_is_read_once_per_item(
    code: str, calls: list[tuple[str, object]]
):
    assert parse_codex_exec_script(code) == calls


# A loop whose items may not each run every call once is read once with the item unread, as before loops were read.
@pytest.mark.parametrize(
    ("code", "calls"),
    [
        # A statement without `;` may run on into the next line.
        (
            'const cs = ["a", "b"]\nfor (const c of cs) await tools.x({cmd: c})\nconst r = await tools.y({cmd: "q"})',
            [("x", {}), ("y", {"cmd": "q"})],
        ),
        (
            'const cs = ["a", "b"]; for (const c of cs) { if (c === "a") continue; await tools.x({cmd: c}); }',
            [("x", {})],
        ),
        (
            'const cs = ["a", "b"]; for (const c of cs) { const r = await tools.x({cmd: c}); if (r.ok) break; }',
            [("x", {})],
        ),
        (
            'const cs = ["a", "b"]; cs.map((c) => { try { return tools.x({cmd: c}); } catch { return tools.y({cmd: c}); } })',
            [("x", {}), ("y", {})],
        ),
        (
            'const cs = ["a", "b"]; cs.map((c) => { if (c) return; return tools.x({cmd: c}); })',
            [("x", {})],
        ),
        (
            'const cs = ["a", "b"]; cs.map((c) => done || tools.x({cmd: c}))',
            [("x", {})],
        ),
        (
            'const cs = ["a", "b"]; cs.map((c) => c ? tools.x({cmd: c}) : null)',
            [("x", {})],
        ),
        # A loop in a function may run any number of times, and a parameter may hide the array.
        (
            'const cs = ["a", "b"]; async function run(cs) { for (const c of cs) { await tools.x({cmd: c}); } } await run(["z"]);',
            [("x", {})],
        ),
        (
            'const cs = ["a", "b"]; const run = () => cs.map((c) => tools.x({cmd: c}));',
            [("x", {})],
        ),
        # A loop in a loop that is read once, or in a template.
        (
            'const cs = ["a"]; us.map((u) => cs.map((c) => tools.x({cmd: c})))',
            [("x", {})],
        ),
        (
            'const cs = ["a"]; text(`${cs.map((c) => tools.x({cmd: c}))}`)',
            [("x", {})],
        ),
        # A parameter with a default value is no loop parameter, and its call is read where it is written.
        (
            'const cs = ["a", "b"]; cs.map((c, r = tools.y({})) => tools.x({cmd: c}))',
            [("y", {}), ("x", {})],
        ),
    ],
)
def test_a_loop_whose_calls_may_not_run_for_each_item_is_read_once(
    code: str, calls: list[tuple[str, object]]
):
    assert parse_codex_exec_script(code) == calls


@pytest.mark.parametrize(
    ("code", "argument"),
    [
        (
            'const o = {cmd: "a", workdir: "/a"}; tools.x({...o, workdir: "/w"})',
            {"cmd": "a", "workdir": "/w"},
        ),
        # A spread that is not known may replace any key before it, but not one after it.
        ('tools.x({cmd: "a", ...o, workdir: "/w"})', {"workdir": "/w"}),
        ('const o = {cmd: "a"}; tools.x({...o, cmd: b})', {}),
    ],
)
def test_a_spread_replaces_the_keys_before_it(code: str, argument: dict[str, object]):
    assert parse_codex_exec_script(code) == [("x", argument)]


def test_calls_are_found_in_order_outside_comments_strings_and_regexes():
    code = (
        '// tools.a({cmd: "no"})\n/** tools.b()\n */\n'
        'const re = /tools\\.c\\(/g; const s = "tools.d()"; const f = tools.e;\n'
        'text(`${await tools.x({cmd: "a"})}`); await tools.y({});'
    )
    assert parse_codex_exec_script(code) == [("x", {"cmd": "a"}), ("y", {})]


@pytest.mark.parametrize(
    "code",
    [
        "const h = (a + b) / 2;",  # a slash after a value divides
        "const h = xs[0] / 2;",
        "const h = 10 / 2;",
        "const h = n / 2;",
        'xs.filter(x=>/a"b/.test(x));',  # a slash after an operator starts a regex
        '/"/.test(s);',
        'const r = /a\\/"/;',
        'const r = /[/"]/;',
    ],
)
def test_a_slash_is_a_division_or_a_regex_by_what_comes_before(code: str):
    assert parse_codex_exec_script(code + ' tools.x({cmd: "a/b"})') == [
        ("x", {"cmd": "a/b"})
    ]


# A slash after one of these names starts a regex, e.g. `return /"/.test(s)`, where a division would leave the quote to open a string.
@pytest.mark.parametrize(
    "keyword",
    [
        "return",
        "typeof",
        "instanceof",
        "in",
        "of",
        "new",
        "delete",
        "void",
        "throw",
        "case",
        "do",
        "else",
        "yield",
        "await",
    ],
)
def test_a_slash_after_a_keyword_that_comes_before_a_value_starts_a_regex(
    keyword: str,
):
    code = f'const f = (s) => {{ {keyword} /"/.test(s); }}; tools.x({{cmd: "a/b"}})'
    assert parse_codex_exec_script(code) == [("x", {"cmd": "a/b"})]


@pytest.mark.parametrize(
    "code",
    [
        'tools.x({cmd: "unclosed})',
        'tools.x({cmd: "a\nb"})',  # a line break inside a string
        "tools.x(); const s = `x",
        "tools.x(); const s = `${x",
        "tools.x(); const r = /x",
        "tools.x(); const r = /a\n/;",
        'tools.x("\\u{110000}")',
    ],
)
def test_a_script_that_does_not_tokenize_has_no_calls(code: str):
    assert parse_codex_exec_script(code) == []


def test_a_call_whose_argument_does_not_parse_has_none():
    code = 'tools.a({cmd: "ls"); tools.b({a: 1,); tools.c([1'
    assert parse_codex_exec_script(code) == [("a", None), ("b", None), ("c", None)]
    assert parse_codex_exec_script("tools.x([ ) + ])") == [("x", None)]


def test_web_run_gives_one_action_per_kind_of_request_and_keeps_only_urls():
    argument = {
        "search_query": [{"q": "a"}, {"q": "b"}, {"q": "a"}, {"q": ""}, "bare"],
        "image_query": [{"q": "i"}],
        "open": {"ref_id": "HTTPS://a.org"},
        "find": [{"ref_id": "turn0view1"}, {"ref_id": "https://b.org"}],
        "click": [{"ref_id": "turn1view0", "id": 3}],
        "screenshot": [{"ref_id": "turn0view0", "pageno": 1}],
        "response_length": "short",
    }
    assert actions_from_web_run_argument(argument) == [
        WebSearchAction(("a", "b")),
        WebSearchAction(("i",)),
        WebFetchAction(("HTTPS://a.org",)),
        WebFindAction(("https://b.org",)),
        OtherAction(),
        OtherAction(),
    ]
