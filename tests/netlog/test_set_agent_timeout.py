"""Test `netlog/set_agent_timeout.py`, the agent time limit that `run_tb.sh` writes into each task copy in place of Harbor's multiplier."""

import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from netlog_modules import NETLOG_DIR, netlog_module

set_agent_timeout = netlog_module("set_agent_timeout").set_agent_timeout

# A task.toml as Terminal-Bench writes it, with a comment line that a dump of the parsed config would drop.
TASK_TOML_TEXT = (
    "# harbor-canary GUID 0000\n"
    '[task]\nname = "terminal-bench/some-task"\n'
    '[agent]\ntimeout_sec = 28800.0\nnetwork_mode = "public"\n'
    "[verifier]\ntimeout_sec = 600.0\n"
)


def test_the_limit_replaces_the_task_s_own_and_leaves_the_rest():
    rewritten_text = set_agent_timeout(TASK_TOML_TEXT, 0.5)

    assert rewritten_text == (
        "# harbor-canary GUID 0000\n"
        '[task]\nname = "terminal-bench/some-task"\n'
        '[agent]\ntimeout_sec = 1800.0\nnetwork_mode = "public"\n'
        "[verifier]\ntimeout_sec = 600.0\n"
    )


def test_a_task_with_steps_fails():
    """Harbor takes a step's own `timeout_sec` before the one of `[agent]`, so the limit would not hold."""
    with pytest.raises(ValueError, match="steps"):
        set_agent_timeout(
            '[agent]\ntimeout_sec = 60\n[[steps]]\nname = "a"\n[steps.agent]\ntimeout_sec = 60\n',
            1,
        )


def test_command_line_rewrites_the_task_toml_in_place(tmp_path: Path):
    task_toml = tmp_path / "task.toml"
    task_toml.write_text(TASK_TOML_TEXT)

    result = subprocess.run(
        [
            sys.executable,
            "-I",
            str(NETLOG_DIR / "set_agent_timeout.py"),
            str(task_toml),
            "2",
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    assert tomllib.loads(task_toml.read_text())["agent"]["timeout_sec"] == 7200


def test_a_limit_is_added_to_an_agent_table_without_one():
    rewritten_text = set_agent_timeout('[agent]\nuser = "agent"\n', 1.0)

    assert rewritten_text == '[agent]\ntimeout_sec = 3600.0\nuser = "agent"\n'


@pytest.mark.parametrize("hours", [0, -1])
def test_a_limit_that_is_not_positive_fails(hours: float):
    with pytest.raises(ValueError, match="positive"):
        set_agent_timeout(TASK_TOML_TEXT, hours)
