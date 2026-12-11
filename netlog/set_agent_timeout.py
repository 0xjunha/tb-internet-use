"""Write the agent time limit of `run_tb.sh` into a task.toml as `timeout_sec` of its `[agent]` table.

    python3 netlog/set_agent_timeout.py <task.toml> <hours>

Harbor's `--agent-timeout-multiplier` is one value for a whole job, while Harbor computes the limit of each trial from the `timeout_sec` of its own task. A multiplier gives the same limit to every task of a job only when their `timeout_sec` are equal, so each task copy carries the limit itself, and Harbor uses it with the multiplier of 1 that it takes when none is given.
"""

import argparse
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from agent_table import set_agent_table_value

SECONDS_PER_HOUR = 3600


def main() -> None:
    """Rewrite the task.toml named on the command line in place."""
    parser = argparse.ArgumentParser(
        description="Write the agent time limit into a task.toml."
    )
    parser.add_argument("task_toml", type=Path)
    parser.add_argument("hours", type=float)
    arguments = parser.parse_args()
    try:
        # Lines are kept as they are, so a task.toml with CRLF keeps them.
        task_toml_text = arguments.task_toml.read_text(encoding="utf-8", newline="")
        rewritten_text = set_agent_timeout(task_toml_text, arguments.hours)
    except (OSError, ValueError) as error:
        sys.exit(f"set_agent_timeout.py: {arguments.task_toml}: {error}")
    arguments.task_toml.write_text(rewritten_text, encoding="utf-8", newline="")


def set_agent_timeout(task_toml_text: str, hours: float) -> str:
    """Write `timeout_sec` of the given hours into the `[agent]` table of a task.toml text.

    A task with `steps` raises a `ValueError`, since a step can set its own `timeout_sec` in place of the one of `[agent]`.
    """
    if hours <= 0:
        raise ValueError(f"the agent time limit must be positive, got {hours} hours")
    if "steps" in tomllib.loads(task_toml_text):
        raise ValueError(
            "the task has steps, whose own timeout_sec the [agent] table does not set"
        )
    return set_agent_table_value(
        task_toml_text, "timeout_sec", hours * SECONDS_PER_HOUR
    )


if __name__ == "__main__":
    main()
