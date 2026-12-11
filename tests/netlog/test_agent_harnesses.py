"""Test `netlog/agent_harnesses.py`, the table of agent harnesses that `summarize.py` and `run_tb.sh` share."""

import re
from pathlib import Path

import pytest
from netlog_modules import netlog_module

agent_harnesses = netlog_module("agent_harnesses")

RUN_TB_SCRIPT = Path(__file__).parents[2] / "netlog" / "run_tb.sh"

# Command lines of a harness process and of programs in the same container, by agent name. The harness lines follow Harbor's launch commands, and the others are made up.
PROCESS_PATTERN_CASES = [
    ("claude-code", "/usr/local/bin/claude --verbose --print -- task", True),
    ("claude-code", "bash -c claude --print", False),
    # the installer binary of Claude Code, whose name starts with `claude-`
    ("claude-code", "/tmp/claude-2.1.0-linux-x64 install", False),
    ("codex", "node /root/.nvm/versions/node/v22.1.0/bin/codex exec --json -- -", True),
    (
        "codex",
        "/usr/lib/node_modules/@openai/codex/vendor/x86_64-unknown-linux-musl/codex/codex exec --json -- -",
        True,
    ),
    ("codex", "grep codex exec.log", False),
    ("codex", "/usr/local/bin/codex --version", False),
    ("codex", "bash -c . ~/.nvm/nvm.sh; codex exec --json -- -", False),
    (
        "mini-swe-agent",
        "/root/.local/share/uv/tools/mini-swe-agent/bin/python /root/.local/bin/mini-swe-agent --yolo --model=m",
        True,
    ),
    ("mini-swe-agent", "mini-swe-agent --yolo --model=m", True),
    ("mini-swe-agent", "python3 solve.py --name mini-swe-agent", False),
    ("mini-swe-agent", "/root/.local/bin/mini-swe-agent --help", False),
    ("mini-swe-agent", "cat /root/.local/bin/mini-swe-agent", False),
]


@pytest.mark.parametrize(
    ("agent_name", "command_line", "is_harness"),
    PROCESS_PATTERN_CASES,
    ids=[f"{case[0]}: {case[1][:40]}" for case in PROCESS_PATTERN_CASES],
)
def test_the_process_pattern_matches_the_harness_and_not_the_programs_it_starts(
    agent_name: str, command_line: str, is_harness: bool
):
    pattern = agent_harnesses.harness_for(agent_name).process_pattern

    assert bool(pattern.search(command_line)) is is_harness


def test_oracle_and_nop_get_no_harness():
    assert agent_harnesses.harness_for("oracle") is None
    assert agent_harnesses.harness_for("nop") is None


def test_run_tb_accepts_as_agents_exactly_the_harnesses_and_oracle():
    """`run_tb.sh` checks AGENT with a `case` list, which must not drift from the table."""
    script = RUN_TB_SCRIPT.read_text()
    (agent_list,) = re.findall(r'case "\$AGENT" in ([\w|-]+)\)', script)

    assert set(agent_list.split("|")) - {"oracle"} == {
        harness.name for harness in agent_harnesses.HARNESSES
    }
