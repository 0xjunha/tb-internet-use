"""Write one key of the `[agent]` table of a task.toml text, keeping every other line, for the edits of a task copy that `run_tb.sh` makes.

A task.toml is rewritten line by line instead of being parsed and dumped again, since Python has no TOML writer and a dump would drop the comments of the task, e.g. the canary line of a Terminal-Bench task.
"""

import json
import re
import tomllib

TABLE_HEADER_PATTERN = re.compile(r"^\s*\[")
AGENT_TABLE_HEADER_PATTERN = re.compile(r"^\s*\[agent\]\s*(#.*)?$")


def set_agent_table_value(task_toml_text: str, key: str, value: str | float) -> str:
    """Write `key` right under the `[agent]` header of a task.toml text, in place of any line of the table that sets it already.

    The result is read back with `tomllib`, and a `ValueError` is raised when the text has no `[agent]` table, or when the result cannot be read or differs from the task's config in anything but the key, e.g. when an `[agent]` line sits inside a multi-line string before the real header.
    """
    task_config = tomllib.loads(task_toml_text)
    agent_table = task_config.get("agent")
    if agent_table is None:
        raise ValueError("the task.toml has no [agent] table")

    lines = task_toml_text.splitlines(keepends=True)
    header_index = next(
        (i for i, line in enumerate(lines) if AGENT_TABLE_HEADER_PATTERN.match(line)),
        None,
    )
    if header_index is None:
        raise ValueError("the task.toml has no [agent] header line")
    header = lines[header_index]
    line_end = "\r\n" if header.endswith("\r\n") else "\n"
    if not header.endswith("\n"):
        header += line_end
    body_end = next(
        (
            i
            for i in range(header_index + 1, len(lines))
            if TABLE_HEADER_PATTERN.match(lines[i])
        ),
        len(lines),
    )
    key_pattern = re.compile(rf"^\s*{re.escape(key)}\s*=")
    rewritten_text = "".join(
        [
            *lines[:header_index],
            header,
            # A JSON string or number is also a TOML basic string or number.
            f"{key} = {json.dumps(value)}{line_end}",
            *(
                line
                for line in lines[header_index + 1 : body_end]
                if not key_pattern.match(line)
            ),
            *lines[body_end:],
        ]
    )

    expected_config = {**task_config, "agent": {**agent_table, key: value}}
    try:
        rewritten_config = tomllib.loads(rewritten_text)
    except tomllib.TOMLDecodeError:
        rewritten_config = None
    if rewritten_config != expected_config:
        raise ValueError("could not rewrite the [agent] table of the task.toml")
    return rewritten_text
