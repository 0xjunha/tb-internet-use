"""Read the tool calls in a Codex exec script without running it.

`exec` runs JavaScript that calls tools as `tools.NAME(argument)`.
Each argument is read where it is a literal, i.e. a string or template string, a number, true, false or null, an array or object of those, or a name that `const` binds once to such a value and that no code changes or hides, e.g. as the parameter of a function.
A part of such a value is read too, e.g. `job.cmd` or `pair[1]`, and so is an object spread into the argument, e.g. `{...job, workdir: "/app"}`.
Any other value is left out, so the field it would fill stays empty.

A call in a loop over an array that `const` binds to a literal is read once per item, with the parameter of the loop bound to the item.
The loop is `NAME.map(PARAMETER => ...)` or `for (const PARAMETER of NAME) ...`, and the parameter is a name, an array of names or an object of names, e.g. `cmds.map(async ([label, cmd]) => tools.exec_command({cmd}))` after `const cmds = [["install", "npm install"], ...]`.
A loop whose calls may not each run once per item is read once with its parameter unread, as a call outside a loop would be, e.g. a loop in a function, a body with `break`, `continue` or a branch before a call, or a `for` body without braces that does not end with `;`.

A script that cannot be split into tokens, e.g. with an unclosed string, gives no calls, and Codex reports it as a SyntaxError that ran nothing.

`web__run` gives its ToolCallActions from the argument's content, so it is read here too. The patch of `apply_patch` is read by `parse_patch`.
"""

import re
from dataclasses import dataclass
from typing import Any, NamedTuple

from tb_internet_use.tool_call.model import (
    OtherAction,
    ToolCallAction,
    WebFetchAction,
    WebFindAction,
    WebSearchAction,
    strings_from_values,
)

_SKIP = re.compile(r"(?:\s+|//[^\n]*|/\*[\s\S]*?\*/)+")
_NAME = re.compile(r"[A-Za-z_$\u0080-\uffff][\w$\u0080-\uffff]*")
_NUMBER = re.compile(
    r"(?:0[xXbBoO][\da-fA-F_]+|(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d+)?)n?"
)
_QUOTED = re.compile(r"""'(?:[^'\\\n]|\\[\s\S])*'|"(?:[^"\\\n]|\\[\s\S])*\"""")
# A slash stands alone, since a regex or a comment can follow an operator, e.g. `=>/a/`.
_PUNCT = re.compile(r"\.\.\.|[{}()\[\];,.]|[!%&*+\-:<=>?^|~@#]+|/")
_ESCAPE = re.compile(
    r"\\(u\{[0-9a-fA-F]+\}|u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|\r\n|[\s\S])"
)
_SIMPLE_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v"}
# Names after which a slash starts a regex rather than a division.
_BEFORE_REGEX = frozenset(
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
    ]
)


_UNREAD = object()  # a value that is not a literal
_CLOSERS = frozenset({",", ")", "]", "}", ";"})
_OPENERS = {"(": ")", "[": "]", "{": "}"}
_CLOSING_BRACKETS = frozenset(_OPENERS.values())
_KEYWORD_VALUES = {"true": True, "false": False, "null": None}
_DECLARING_WORDS = frozenset({"const", "let", "var", "function"})
# Words that start code which may not run, e.g. `if (ok) tools.x(...)`.
_BRANCH_WORDS = frozenset({"if", "else", "switch", "catch", "throw"})
# Methods of an array that read it without changing it or handing its items to other code.
_READING_ARRAY_METHODS = frozenset({"join", "includes", "indexOf"})
# The methods of a JavaScript array that change it in place.
_MUTATING_ARRAY_METHODS = frozenset(
    {
        "push",
        "pop",
        "shift",
        "unshift",
        "splice",
        "sort",
        "reverse",
        "fill",
        "copyWithin",
    }
)
# An operator that assigns to the name before it, e.g. `=`, `+=`, `??=` or `++`, but not `==` or `=>`.
_ASSIGNMENT = re.compile(r"(?:\*\*|<<|>>>?|&&|\|\||\?\?|[-+*%&|^])?=(?![=>])|\+\+|--")


_URL = re.compile(r"https?://", re.IGNORECASE)


def parse_codex_exec_script(code: str) -> list[tuple[str, Any]]:
    """List each `tools.NAME(argument)` call in the script, in order, as the name and the literal value of the argument.

    The value is None when it is not a literal, e.g. for `tools.exec_command(x)`.
    An object is read key by key and keeps only the keys whose values are literals, e.g. `{}` for `{cmd: "ls " + dir}`.
    A call inside a loop over a known array is listed once per item, and a call inside any other loop or a branch is listed once, whether it ran or not.
    """
    try:
        tokens, _ = _tokens_from_code(code)
    except _Unreadable, ValueError:  # ValueError from a bad escape
        return []
    # A parameter of a function may hide a const of the same name anywhere, e.g. `cmd` in `const cmd = "ls"; const run = (cmd) => tools.exec_command({cmd})`.
    hidden = dict.fromkeys(_function_parameter_names_of(tokens), _UNREAD)
    return _calls_from_tokens(tokens, _consts_from_tokens(tokens, {}) | hidden)


def _tokens_from_code(
    code: str, i: int = 0, in_template: bool = False
) -> tuple[list[_Token], int]:
    """Split the code from code[i] into tokens, up to its end or to the brace that closes a `${`, and give the index after them."""
    tokens: list[_Token] = []
    depth = 0
    while True:
        if skipped := _SKIP.match(code, i):
            i = skipped.end()
        if i >= len(code):
            if in_template:
                raise _Unreadable
            return tokens, i
        char = code[i]
        previous = tokens[-1] if tokens else None
        if char in "'\"":
            if not (found := _QUOTED.match(code, i)):
                raise _Unreadable
            tokens.append(_Token("string", _unescape(found[0][1:-1])))
            i = found.end()
        elif char == "`":
            template, i = _template_from_code(code, i + 1)
            tokens.append(_Token("template", template))
        elif found := _NAME.match(code, i):
            tokens.append(_Token("name", found[0]))
            i = found.end()
        elif char.isdigit() or (char == "." and code[i + 1 : i + 2].isdigit()):
            found = _NUMBER.match(code, i)
            assert found is not None
            tokens.append(_Token("number", found[0]))
            i = found.end()
        elif char == "/" and _is_regex_start_after(previous):
            end = _regex_end_from(code, i)
            tokens.append(_Token("regex", code[i:end]))
            i = end
        elif in_template and char == "}" and depth == 0:
            return tokens, i + 1
        elif found := _PUNCT.match(code, i):
            depth += {"{": 1, "}": -1}.get(found[0], 0)
            tokens.append(_Token("punct", found[0]))
            i = found.end()
        else:
            raise _Unreadable


def _template_from_code(code: str, i: int) -> tuple[_Template, int]:
    """Read the template whose text starts at code[i], after its backtick, and give the index after it."""
    raw: list[str] = []
    exprs: list[tuple[_Token, ...]] = []
    start = i
    while i < len(code):
        if code[i] == "\\":
            i += 2
        elif code[i] == "`":
            raw.append(code[start:i])
            return _Template(
                tuple(map(_unescape, raw)), tuple(raw), tuple(exprs)
            ), i + 1
        elif code.startswith("${", i):
            raw.append(code[start:i])
            tokens, i = _tokens_from_code(code, i + 2, in_template=True)
            exprs.append(tuple(tokens))
            start = i
        else:
            i += 1
    raise _Unreadable


def _unescape(text: str) -> str:
    def character_of_escape(found: re.Match[str]) -> str:
        escape = found[1]
        if escape[0] == "u" and len(escape) > 1:
            return chr(int(escape.strip("u{}"), 16))
        if escape[0] == "x" and len(escape) == 3:
            return chr(int(escape[1:], 16))
        if escape in ("\n", "\r\n", "\r", "\u2028", "\u2029"):
            return ""  # a line continuation
        return "\0" if escape == "0" else _SIMPLE_ESCAPES.get(escape, escape)

    if "\\" not in text:
        return text
    # JavaScript writes a character past U+FFFF as two escapes, a surrogate pair.
    return (
        _ESCAPE.sub(character_of_escape, text)
        .encode("utf-16", "surrogatepass")
        .decode("utf-16", "replace")
    )


def _is_regex_start_after(previous: _Token | None) -> bool:
    if previous is None:
        return True
    if previous.kind == "name":
        return previous.value in _BEFORE_REGEX
    return previous.kind == "punct" and previous.value not in (")", "]", "}")


def _regex_end_from(code: str, i: int) -> int:
    """Find the index after the regex literal that starts at code[i]."""
    j, in_class = i + 1, False
    while j < len(code) and code[j] != "\n":
        if code[j] == "\\":
            j += 1
        elif code[j] == "[":
            in_class = True
        elif code[j] == "]":
            in_class = False
        elif code[j] == "/" and not in_class:
            flags = _NAME.match(code, j + 1)
            return flags.end() if flags else j + 1
        j += 1
    raise _Unreadable


class _Unreadable(Exception):
    """Error raised inside `parse_codex_exec_script` when the script cannot be split into tokens."""


def _calls_from_tokens(
    tokens: list[_Token], consts: dict[str, Any], *, may_read_per_item: bool = True
) -> list[tuple[str, Any]]:
    """List each `tools.NAME(argument)` call in tokens, in order, as `parse_codex_exec_script` gives them.

    The body of a loop over a known array is read once per item when `may_read_per_item` is true and `_may_run_per_item` allows it. Otherwise it is read once with the parameter of the loop unread, so that its calls stay as they were before loops were read.
    """
    function_bodies = _function_body_ranges_of(tokens) if may_read_per_item else []
    calls: list[tuple[str, Any]] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if loop := _loop_from_tokens(tokens, i, consts):
            body = tokens[loop.body_start : loop.body_end]
            per_item = (
                may_read_per_item
                and isinstance(loop.iterated_value, list)
                and not any(start <= i < end for start, end in function_bodies)
                and _may_run_per_item(body)
            )
            for body_consts in _body_consts_of_loop(
                loop, body, consts, per_item=per_item
            ):
                calls.extend(
                    _calls_from_tokens(body, body_consts, may_read_per_item=per_item)
                )
            i = loop.body_end
            continue
        if token.kind == "template":
            # A loop in a template is read once, since the template may sit in a function.
            for expr in token.value.exprs:
                calls.extend(
                    _calls_from_tokens(list(expr), consts, may_read_per_item=False)
                )
        elif (
            token == ("name", "tools")
            and _is_punct_at(tokens, i + 1, ".")
            and i + 2 < len(tokens)
            and tokens[i + 2].kind == "name"
            and _is_punct_at(tokens, i + 3, "(")
        ):
            argument, end = _value_from_tokens(tokens, i + 4, consts)
            if argument is _UNREAD or not (
                _is_punct_at(tokens, end, ",") or _is_punct_at(tokens, end, ")")
            ):
                argument = None
            calls.append((tokens[i + 2].value, argument))
        i += 1
    return calls


@dataclass(frozen=True, slots=True)
class _Loop:
    """A loop of a script found by `_loop_from_tokens`, whose body `_calls_from_tokens` reads once per item when the items are known."""

    # The literal value of the name it iterates, or _UNREAD. Only a list gives items.
    iterated_value: Any
    # The tokens of the parameter that takes each item.
    parameter: tuple[_Token, ...]
    # Names the loop binds besides its parameter, e.g. the index `i` of `xs.map((x, i) => ...)`, which are not read.
    other_names: frozenset[str]
    body_start: int
    # The index after the body.
    body_end: int


def _loop_from_tokens(
    tokens: list[_Token], i: int, consts: dict[str, Any]
) -> _Loop | None:
    """Find the loop that starts at tokens[i], i.e. `NAME.map(PARAMETER => BODY)` or `for (const PARAMETER of NAME) BODY`."""
    if (
        tokens[i].kind == "name"
        and not _is_punct_at(tokens, i - 1, ".")
        and tokens[i + 1 : i + 4] == [("punct", "."), ("name", "map"), ("punct", "(")]
    ):
        return _map_loop_from_tokens(tokens, i, consts)
    if tokens[i] == ("name", "for") and tokens[i + 1 : i + 3] == [
        ("punct", "("),
        ("name", "const"),
    ]:
        return _for_of_loop_from_tokens(tokens, i, consts)
    return None


def _map_loop_from_tokens(
    tokens: list[_Token], i: int, consts: dict[str, Any]
) -> _Loop | None:
    """Read `NAME.map(PARAMETER => BODY)` at tokens[i], whose body runs up to the parenthesis that closes `map(`."""
    j = i + 4 + (tokens[i + 4 : i + 5] == [("name", "async")])
    if _is_name_at(tokens, j) and _is_punct_at(tokens, j + 1, "=>"):
        parameters, body_start = [tokens[j : j + 1]], j + 2
    elif _is_punct_at(tokens, j, "("):
        close = _closer_index_from(tokens, j)
        if not _is_punct_at(tokens, close + 1, "=>"):
            return None
        parameters = _comma_separated_parts_of(tokens[j + 1 : close])
        body_start = close + 2
    else:
        return None
    if not all(map(_is_plain_parameter, parameters)):
        return None
    return _Loop(
        consts.get(tokens[i].value, _UNREAD),
        tuple(parameters[0]) if parameters else (),
        frozenset(_names_of_tokens([t for p in parameters[1:] for t in p])),
        body_start,
        _closer_index_from(tokens, i + 3),
    )


def _for_of_loop_from_tokens(
    tokens: list[_Token], i: int, consts: dict[str, Any]
) -> _Loop | None:
    """Read `for (const PARAMETER of NAME) BODY` at tokens[i], whose body is a block or one statement that ends with `;`.

    A statement without `;` may run on into the next line, e.g. `for (const c of cs) await tools.x({cmd: c})` and then `await tools.y({})`, so such a loop is not read.
    """
    close = _closer_index_from(tokens, i + 1)
    head = tokens[i + 3 : close]
    if ("name", "of") not in head:
        return None
    of_index = head.index(_Token("name", "of"))
    if not _is_plain_parameter(head[:of_index]):
        return None
    subject = head[of_index + 1 :]
    iterated_value = (
        consts.get(subject[0].value, _UNREAD)
        if len(subject) == 1 and subject[0].kind == "name"
        else _UNREAD
    )
    if _is_punct_at(tokens, close + 1, "{"):
        body_end = _closer_index_from(tokens, close + 1) + 1
    else:
        statement_end = _expression_end_from(tokens, close + 1)
        if not _is_punct_at(tokens, statement_end, ";"):
            return None
        body_end = statement_end + 1
    return _Loop(
        iterated_value, tuple(head[:of_index]), frozenset(), close + 1, body_end
    )


def _function_parameter_names_of(tokens: list[_Token]) -> set[str]:
    """Find the names of the parameters of functions, arrow functions and `catch` in tokens, other than those of the callback of a `map` loop, which `_body_consts_of_loop` binds."""
    names: set[str] = set()
    for i, token in enumerate(tokens):
        if token == ("punct", "=>") and _is_punct_at(tokens, i - 1, ")"):
            start = _opener_index_from(tokens, i - 1)
            if not _is_map_callback_start(tokens, start):
                names.update(_names_of_tokens(tokens[start:i]))
        elif token == ("punct", "=>") and _is_name_at(tokens, i - 1):
            if not _is_map_callback_start(tokens, i - 1):
                names.add(tokens[i - 1].value)
        elif token.kind == "name" and token.value in ("function", "catch"):
            opener = i + 1 + _is_name_at(tokens, i + 1)
            if _is_punct_at(tokens, opener, "("):
                end = _closer_index_from(tokens, opener)
                names.update(_names_of_tokens(tokens[opener:end]))
    return names


def _is_map_callback_start(tokens: list[_Token], i: int) -> bool:
    """Tell whether the parameters at tokens[i] open the callback of `NAME.map(`, as `_map_loop_from_tokens` reads it."""
    i -= tokens[i - 1 : i] == [("name", "async")]
    return tokens[max(i - 3, 0) : i] == [
        ("punct", "."),
        ("name", "map"),
        ("punct", "("),
    ]


def _is_plain_parameter(tokens: list[_Token]) -> bool:
    """Tell whether the parameter of a loop holds only names, commas and brackets, e.g. `[label, cmd]`, and so no default value or call, e.g. `r = tools.y({})`."""
    return all(
        token.kind == "name"
        or (token.kind == "punct" and token.value in ("[", "]", "{", "}", ","))
        for token in tokens
    )


def _function_body_ranges_of(tokens: list[_Token]) -> list[tuple[int, int]]:
    """List the index ranges of the bodies of the functions and arrow functions in tokens, which may run any number of times, e.g. a helper `async function run(cmds) { ... }` that is called twice or never."""
    ranges: list[tuple[int, int]] = []
    for i, token in enumerate(tokens):
        if token == ("punct", "=>"):
            if _is_punct_at(tokens, i + 1, "{"):
                ranges.append((i + 1, _closer_index_from(tokens, i + 1) + 1))
            else:
                ranges.append((i + 1, _expression_end_from(tokens, i + 1)))
        elif token == ("name", "function"):
            opener = next(
                (j for j in range(i + 1, len(tokens)) if _is_punct_at(tokens, j, "(")),
                len(tokens),
            )
            body_start = (
                _closer_index_from(tokens, opener) + 1
                if opener < len(tokens)
                else opener
            )
            if _is_punct_at(tokens, body_start, "{"):
                ranges.append((body_start, _closer_index_from(tokens, body_start) + 1))
    return ranges


def _may_run_per_item(body: list[_Token]) -> bool:
    """Tell whether every call in the body of a loop runs once per item, so that the body may be read once per item.

    It does not when the body has `break` or `continue`, a `return` before its end, or a branch before its last call, i.e. `if`, `else`, `switch`, `catch`, `throw`, `?`, `&&` or `||`, e.g. `if (c === "a") continue;` or `ok || tools.x({cmd: c})`.
    """
    tool_indexes = [k for k, token in enumerate(body) if token == ("name", "tools")]
    last_call = tool_indexes[-1] if tool_indexes else 0
    for k, token in enumerate(body):
        if token.kind == "name" and token.value in ("break", "continue"):
            return False
        if token == ("name", "return") and not all(
            rest.kind == "punct" and rest.value in (";", "}")
            for rest in body[_expression_end_from(body, k + 1) :]
        ):
            return False
        is_branch = (token.kind == "name" and token.value in _BRANCH_WORDS) or (
            token.kind == "punct"
            and ("?" in token.value or "&&" in token.value or "||" in token.value)
        )
        if is_branch and k < last_call:
            return False
    return True


def _body_consts_of_loop(
    loop: _Loop, body: list[_Token], consts: dict[str, Any], *, per_item: bool
) -> list[dict[str, Any]]:
    """Give the consts that the body of a loop reads, one dict per item when `per_item` is true, else one dict with the parameter unread.

    A name that the body declares or assigns again is not read from outside the body, e.g. `cmd` in `cmds.map((cmd) => { cmd += " -q"; ... })`.
    """
    rebound = _bound_names_of(body)
    parameter_names = _names_of_tokens(list(loop.parameter))
    unread_names = rebound | loop.other_names | set(parameter_names)
    outside = consts | dict.fromkeys(unread_names, _UNREAD)
    if not per_item or not isinstance(loop.iterated_value, list):
        return [_consts_from_tokens(body, outside)]
    return [
        _consts_from_tokens(
            body,
            outside
            | {
                name: value
                for name, value in _consts_of_parameter(loop.parameter, item).items()
                if name not in rebound
            },
        )
        for item in loop.iterated_value
    ]


def _consts_of_parameter(parameter: tuple[_Token, ...], item: Any) -> dict[str, Any]:
    """Bind the names of the parameter of a loop to the parts of one item.

    The parameter is a name, an array of names that may skip a place, e.g. `[, cmd]`, or an object of names, e.g. `{name, cmd}`.
    A name gets _UNREAD where the item has no such part, since JavaScript gives it undefined.
    Any other parameter, e.g. one with a default value, binds nothing.
    """
    if len(parameter) == 1 and parameter[0].kind == "name":
        return {parameter[0].value: item}
    if len(parameter) < 2:
        return {}
    parts = _comma_separated_parts_of(list(parameter[1:-1]))
    if not all(
        part == [] or (len(part) == 1 and part[0].kind == "name") for part in parts
    ):
        return {}
    names = [part[0].value if part else None for part in parts]
    brackets = (parameter[0].value, parameter[-1].value)
    if brackets == ("[", "]"):
        values = item if isinstance(item, list) else []
        return {
            name: values[k] if k < len(values) else _UNREAD
            for k, name in enumerate(names)
            if name is not None
        }
    if brackets == ("{", "}"):
        keys = item if isinstance(item, dict) else {}
        return {name: keys.get(name, _UNREAD) for name in names if name is not None}
    return {}


def _comma_separated_parts_of(tokens: list[_Token]) -> list[list[_Token]]:
    """Split tokens at the commas outside brackets, e.g. `[a, b], i` into `[a, b]` and `i`."""
    if not tokens:
        return []
    parts: list[list[_Token]] = [[]]
    depth = 0
    for token in tokens:
        if token.kind == "punct" and token.value in _OPENERS:
            depth += 1
        elif token.kind == "punct" and token.value in _CLOSING_BRACKETS:
            depth -= 1
        if token == ("punct", ",") and depth == 0:
            parts.append([])
        else:
            parts[-1].append(token)
    return parts


def _names_of_tokens(tokens: list[_Token]) -> list[str]:
    return [token.value for token in tokens if token.kind == "name"]


def _bound_names_of(tokens: list[_Token]) -> set[str]:
    """Find the names that tokens declare or change, i.e. after `const`, `let`, `var` or `function`, as parameters of an arrow function or as `_changed_names_of` finds them."""
    names = _changed_names_of(tokens)
    for i, token in enumerate(tokens):
        if token.kind == "name" and token.value in _DECLARING_WORDS:
            if _is_punct_at(tokens, i + 1, "[") or _is_punct_at(tokens, i + 1, "{"):
                end = _closer_index_from(tokens, i + 1)
                names.update(_names_of_tokens(tokens[i + 1 : end]))
            elif _is_name_at(tokens, i + 1):
                names.add(tokens[i + 1].value)
        elif token == ("punct", "=>") and _is_punct_at(tokens, i - 1, ")"):
            start = _opener_index_from(tokens, i - 1)
            names.update(_names_of_tokens(tokens[start:i]))
        elif token == ("punct", "=>") and _is_name_at(tokens, i - 1):
            names.add(tokens[i - 1].value)
    return names


def _changed_names_of(tokens: list[_Token]) -> set[str]:
    """Find the names whose values tokens change, by an assignment to the name or to a part of it, e.g. `job.cmd += " -q"`, by an assignment to an array or object of names, e.g. `[k, c] = [c, k]`, by `delete`, by a `++` or `--` before it, or by a method of an array that changes it, e.g. `cmds.push("ls")`."""
    names: set[str] = set()
    for i, token in enumerate(tokens):
        is_change_before_name = token in (
            ("name", "delete"),
            ("punct", "++"),
            ("punct", "--"),
        )
        if is_change_before_name and _is_name_at(tokens, i + 1):
            names.add(tokens[i + 1].value)
        if (
            token.kind == "punct"
            and _ASSIGNMENT.match(token.value)
            and (_is_punct_at(tokens, i - 1, "]") or _is_punct_at(tokens, i - 1, "}"))
        ):
            opener = _opener_index_from(tokens, i - 1)
            before = tokens[opener - 1] if opener > 0 else None
            is_pattern = before is None or (
                before.kind == "punct" and before.value not in (")", "]")
            )
            if is_pattern:
                names.update(_names_of_tokens(tokens[opener : i - 1]))
                continue
        is_mutating_call = (
            token.kind == "name"
            and token.value in _MUTATING_ARRAY_METHODS
            and _is_punct_at(tokens, i - 1, ".")
            and _is_punct_at(tokens, i + 1, "(")
        )
        if is_mutating_call:
            k = _base_name_index_of(tokens, i - 2)
        elif token.kind == "punct" and _ASSIGNMENT.match(token.value):
            k = _base_name_index_of(tokens, i - 1)
        else:
            continue
        is_declaration = k is not None and (
            tokens[k].value in _DECLARING_WORDS
            or (_is_name_at(tokens, k - 1) and tokens[k - 1].value in _DECLARING_WORDS)
        )
        if k is not None and not is_declaration:
            names.add(tokens[k].value)
    return names


def _base_name_index_of(tokens: list[_Token], i: int) -> int | None:
    """Find the index of the name that the chain of parts ending at tokens[i] starts from, e.g. of `jobs` in `jobs[0].cmd`."""
    while i >= 0:
        if _is_punct_at(tokens, i, "]"):
            i = _opener_index_from(tokens, i) - 1
        elif _is_name_at(tokens, i) and _is_punct_at(tokens, i - 1, "."):
            i -= 2
        elif _is_name_at(tokens, i):
            return i
        else:
            return None
    return None


def _consts_from_tokens(tokens: list[_Token], consts: dict[str, Any]) -> dict[str, Any]:
    """Add to consts the names that `const` binds to a literal, when the tokens declare them once and never change them.

    A name the tokens change is _UNREAD, e.g. `cmds` after `const cmds = []; cmds.push("ls")`.
    So is an array or object that other code may change, i.e. one that `_has_only_reading_uses` does not allow, e.g. `cmds` after `const more = cmds; more.push("ls")`.
    """
    declared: dict[str, int] = {}
    for i, token in enumerate(tokens[:-1]):
        if token.kind == "name" and token.value in ("const", "let", "var"):
            name = tokens[i + 1]
            declared[name.value] = declared.get(name.value, 0) + (name.kind == "name")
    changed = _changed_names_of(tokens)
    consts = consts | dict.fromkeys(changed, _UNREAD)
    for i, token in enumerate(tokens[:-3]):
        name = tokens[i + 1].value
        if (
            token == ("name", "const")
            and declared.get(name) == 1
            and name not in changed
            and _is_punct_at(tokens, i + 2, "=")
        ):
            value, _ = _value_from_tokens(tokens, i + 3, consts)
            if value is not _UNREAD and (
                not isinstance(value, (list, dict))
                or _has_only_reading_uses(tokens, name)
            ):
                consts[name] = value
    return consts


def _has_only_reading_uses(tokens: list[_Token], name: str) -> bool:
    """Tell whether tokens use an array or object only to read it, so that no other code can change it.

    A use that reads it is its declaration, the array of a loop whose body does not change the items, a part such as `.cmd`, `[1]` or `.join(" ")`, a spread, or the argument of a tool call.
    Any other use may hand it to code that changes it, e.g. `Object.assign(job, more)` or `const alias = cmds`.
    """
    tool_argument_ranges = [
        (i + 4, _closer_index_from(tokens, i + 3))
        for i, token in enumerate(tokens)
        if token == ("name", "tools")
        and _is_punct_at(tokens, i + 1, ".")
        and _is_name_at(tokens, i + 2)
        and _is_punct_at(tokens, i + 3, "(")
    ]
    for k, token in enumerate(tokens):
        if token.kind == "template":
            if not all(
                _has_only_reading_uses(list(expr), name) for expr in token.value.exprs
            ):
                return False
        elif (
            token == ("name", name)
            and not _is_punct_at(tokens, k - 1, ".")
            and not _is_reading_use(tokens, k, tool_argument_ranges)
        ):
            return False
    return True


def _is_reading_use(
    tokens: list[_Token], k: int, tool_argument_ranges: list[tuple[int, int]]
) -> bool:
    """Tell whether the name at tokens[k] is used in one of the ways `_has_only_reading_uses` allows."""
    previous = tokens[k - 1] if k > 0 else None
    if previous in (("name", "const"), ("punct", "...")):
        return True
    if _is_punct_at(tokens, k + 1, ":") and previous in (
        ("punct", "{"),
        ("punct", ","),
    ):
        return True  # a key of an object
    if _is_punct_at(tokens, k + 1, "["):
        return True
    if _is_punct_at(tokens, k + 1, ".") and _is_name_at(tokens, k + 2):
        member = tokens[k + 2].value
        if not _is_punct_at(tokens, k + 3, "("):
            return True
        if member in _READING_ARRAY_METHODS:
            return True
        return member == "map" and _is_loop_that_keeps_items(tokens, k)
    if previous == ("name", "of") and _is_punct_at(tokens, k + 1, ")"):
        return _is_loop_that_keeps_items(tokens, _opener_index_from(tokens, k + 1) - 1)
    return any(
        start <= k < end
        and previous in (("punct", "("), ("punct", ":"), ("punct", ","))
        and any(_is_punct_at(tokens, k + 1, closer) for closer in (",", ")", "}"))
        for start, end in tool_argument_ranges
    )


def _is_loop_that_keeps_items(tokens: list[_Token], i: int) -> bool:
    """Tell whether tokens[i] starts a loop whose body does not change the items it takes, e.g. not `js.map((j) => { j.cmd = "ls"; })`."""
    loop = _loop_from_tokens(tokens, i, {}) if i >= 0 else None
    if loop is None:
        return False
    body = tokens[loop.body_start : loop.body_end]
    return not (_changed_names_of(body) & set(_names_of_tokens(list(loop.parameter))))


def _value_from_tokens(
    tokens: list[_Token], i: int, consts: dict[str, Any]
) -> tuple[Any, int]:
    """Read the literal value of the expression at tokens[i], and the index after it."""
    value, j = _literal_from_tokens(tokens, i, consts)
    # Anything but a closer, or a name that starts the next statement, continues the expression, e.g. "a" + b or a template that tags the value.
    after = tokens[j] if j < len(tokens) else None
    if (
        after
        and after.kind != "name"
        and not (after.kind == "punct" and after.value in _CLOSERS)
    ):
        return _UNREAD, _expression_end_from(tokens, j)
    return value, j


def _literal_from_tokens(
    tokens: list[_Token], i: int, consts: dict[str, Any]
) -> tuple[Any, int]:
    if i >= len(tokens):
        return _UNREAD, i
    kind, value = tokens[i]
    if kind == "string":
        return value, i + 1
    if kind == "number":
        return _number_from_text(value), i + 1
    if kind == "template":
        return _value_of_template(value, value.cooked, consts), i + 1
    if tokens[i : i + 3] == [("name", "String"), ("punct", "."), ("name", "raw")]:
        raw = tokens[i + 3] if i + 3 < len(tokens) else None
        if raw and raw.kind == "template":
            return _value_of_template(raw.value, raw.value.raw, consts), i + 4
    if kind == "name":
        found = _KEYWORD_VALUES.get(value, consts.get(value, _UNREAD))
        return _member_from_tokens(tokens, i + 1, found, consts)
    if _is_punct_at(tokens, i, "["):
        return _array_from_tokens(tokens, i + 1, consts)
    if _is_punct_at(tokens, i, "{"):
        return _object_from_tokens(tokens, i + 1, consts)
    return _UNREAD, i + 1


def _member_from_tokens(
    tokens: list[_Token], i: int, value: Any, consts: dict[str, Any]
) -> tuple[Any, int]:
    """Read the part of a known value that the tokens from tokens[i] on name, e.g. `.cmd` of an object or `[1]` of an array, and give the index after them.

    A part the value lacks is _UNREAD, since JavaScript gives it undefined or a property such as `length`.
    """
    while isinstance(value, (dict, list)):
        if _is_punct_at(tokens, i, ".") and _is_name_at(tokens, i + 1):
            key, i = tokens[i + 1].value, i + 2
        elif _is_punct_at(tokens, i, "["):
            key, i = _value_from_tokens(tokens, i + 1, consts)
            if not _is_punct_at(tokens, i, "]"):
                return _UNREAD, i
            i += 1
        else:
            break
        if isinstance(value, dict) and isinstance(key, str):
            value = value.get(key, _UNREAD)
        elif isinstance(value, list) and type(key) is int and 0 <= key < len(value):
            value = value[key]
        else:
            return _UNREAD, i
    return value, i


def _value_of_template(
    template: _Template, parts: tuple[str, ...], consts: dict[str, Any]
) -> Any:
    text = parts[0]
    for expr, part in zip(template.exprs, parts[1:], strict=True):
        value, end = _value_from_tokens(list(expr), 0, consts)
        if end != len(expr) or isinstance(value, (list, dict)) or value is _UNREAD:
            return _UNREAD
        text += _js_text_of(value) + part
    return text


def _array_from_tokens(
    tokens: list[_Token], i: int, consts: dict[str, Any]
) -> tuple[Any, int]:
    items: list[Any] = []
    while not _is_punct_at(tokens, i, "]"):
        if i >= len(tokens):
            return _UNREAD, i
        item, i = _value_from_tokens(tokens, i, consts)
        if not (
            _is_punct_at(tokens, i, ",") or _is_punct_at(tokens, i, "]")
        ):  # e.g. "a" in b
            item, i = _UNREAD, max(_expression_end_from(tokens, i), i + 1)
        items.append(item)
        i += _is_punct_at(tokens, i, ",")
    if any(item is _UNREAD for item in items):
        return _UNREAD, i + 1
    return items, i + 1


def _object_from_tokens(
    tokens: list[_Token], i: int, consts: dict[str, Any]
) -> tuple[Any, int]:
    """Read an object of the keys whose values are literals. Other keys are left out."""
    found: dict[str, Any] = {}
    while not _is_punct_at(tokens, i, "}"):
        if i >= len(tokens):
            return _UNREAD, i
        kind, key = tokens[i]
        if kind in ("name", "string", "number") and _is_punct_at(tokens, i + 1, ":"):
            value, i = _value_from_tokens(tokens, i + 2, consts)
        elif kind == "name" and (
            _is_punct_at(tokens, i + 1, ",") or _is_punct_at(tokens, i + 1, "}")
        ):
            value, i = consts.get(key, _UNREAD), i + 1  # a shorthand such as {cmd}
        elif _is_punct_at(tokens, i, "..."):
            key = None
            value, i = _value_from_tokens(tokens, i + 1, consts)
        else:  # a computed key, which may be any key and so is read like a spread, or a method
            if _is_punct_at(tokens, i, "["):
                key = None
            value, i = _UNREAD, max(_expression_end_from(tokens, i), i + 1)
        if not (
            _is_punct_at(tokens, i, ",") or _is_punct_at(tokens, i, "}")
        ):  # e.g. "a" in b
            value, i = _UNREAD, max(_expression_end_from(tokens, i), i + 1)
        if key is None:  # a spread, whose keys replace those before it
            found = {**found, **value} if isinstance(value, dict) else {}
        elif value is _UNREAD:
            found.pop(str(key), None)
        else:
            found[str(key)] = value
        i += _is_punct_at(tokens, i, ",")
    return found, i + 1


@dataclass(frozen=True, slots=True)
class _Template:
    cooked: tuple[str, ...]  # the text parts with escapes applied
    raw: tuple[str, ...]  # the text parts as written, for String.raw
    exprs: tuple[tuple[_Token, ...], ...]  # the tokens of each ${...}


def _is_punct_at(tokens: list[_Token], i: int, value: str) -> bool:
    return 0 <= i < len(tokens) and tokens[i] == ("punct", value)


def _is_name_at(tokens: list[_Token], i: int) -> bool:
    return 0 <= i < len(tokens) and tokens[i].kind == "name"


def _number_from_text(text: str) -> Any:
    text = text.replace("_", "").rstrip("n")
    try:
        if text[:2].lower() in ("0x", "0b", "0o"):
            return int(text, 0)
        return float(text) if any(c in text for c in ".eE") else int(text)
    except ValueError:
        return _UNREAD


def _js_text_of(value: str | bool | float | None) -> str:
    """Write a literal as JavaScript writes it into a string."""
    if isinstance(value, bool) or value is None:
        return {True: "true", False: "false", None: "null"}[value]
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _closer_index_from(tokens: list[_Token], i: int) -> int:
    """Find the index of the bracket that closes the one at tokens[i], or the end of the tokens."""
    closers = [_OPENERS[tokens[i].value]]
    for j in range(i + 1, len(tokens)):
        kind, value = tokens[j]
        if kind == "punct" and value in _OPENERS:
            closers.append(_OPENERS[value])
        elif kind == "punct" and value == closers[-1]:
            closers.pop()
            if not closers:
                return j
    return len(tokens)


def _opener_index_from(tokens: list[_Token], i: int) -> int:
    """Find the index of the bracket that opens the one that closes at tokens[i], or 0."""
    depth = 0
    for j in range(i, -1, -1):
        kind, value = tokens[j]
        if kind == "punct" and value in _CLOSING_BRACKETS:
            depth += 1
        elif kind == "punct" and value in _OPENERS:
            depth -= 1
            if depth == 0:
                return j
    return 0


def _expression_end_from(tokens: list[_Token], i: int) -> int:
    """Find the index of the separator or closer that ends the expression at tokens[i]."""
    closers: list[str] = []
    while i < len(tokens):
        kind, value = tokens[i]
        if kind == "punct" and value in _OPENERS:
            closers.append(_OPENERS[value])
        elif kind == "punct" and closers and value == closers[-1]:
            closers.pop()
        elif kind == "punct" and not closers and value in _CLOSERS:
            return i
        i += 1
    return i


class _Token(NamedTuple):
    kind: str  # name, number, string, template, regex or punct
    value: Any


def actions_from_web_run_argument(argument: dict[str, Any]) -> list[ToolCallAction]:
    """List one ToolCallAction per kind of request in a web__run argument, in the order given.

    Pages are named by a URL or by a reference to an earlier result, such as `turn0search1`, and only URLs fill `urls`.
    """
    actions: list[ToolCallAction] = []
    for key, value in argument.items():
        requests = [
            r
            for r in (value if isinstance(value, list) else [value])
            if isinstance(r, dict)
        ]
        match key:
            case "search_query" | "image_query":
                queries = strings_from_values([r.get("q") for r in requests])
                actions.append(WebSearchAction(queries))
            case "open":
                actions.append(WebFetchAction(_urls_from_requests(requests)))
            case "find":
                actions.append(WebFindAction(_urls_from_requests(requests)))
            case "click" | "screenshot":
                actions.append(OtherAction())
    return actions


def _urls_from_requests(requests: list[dict[str, Any]]) -> tuple[str, ...]:
    refs = (str(r.get("ref_id")) for r in requests)
    return strings_from_values([ref for ref in refs if _URL.match(ref)])
