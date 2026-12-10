"""Declare the harness of each Harbor agent that `summarize.py` knows, in one table so that a new harness is one more entry.

A harness is the program of an agent that runs inside the task container, e.g. Claude Code's `claude`. The agents `oracle` and `nop` of Harbor start no such program.
"""

import re
from dataclasses import dataclass


class UnknownAgentError(ValueError):
    """Error raised when a trial names no agent or an agent that neither table of this module holds, so its harness is not known."""


@dataclass(frozen=True)
class HarnessToolArgument:
    """A tool and one of its arguments in the trajectory of a harness, part of a `Harness`."""

    # The `function_name` of the tool call in the trajectory, e.g. `Bash`.
    function_name: str
    # The key in the `arguments` of the call, e.g. `command`.
    argument_name: str


@dataclass(frozen=True)
class Harness:
    """A Harbor agent that runs a harness process in the task container, with the pattern of that process's command line and the tool arguments that hold a command or a URL."""

    # The agent name Harbor gives in `result.json`, e.g. `claude-code`.
    name: str
    # A regular expression that the command line of the harness process matches and the command lines of the tools it starts do not.
    process_pattern: re.Pattern[str]
    # Arguments that hold a command text the harness runs, e.g. `Bash.command`.
    command_arguments: frozenset[HarnessToolArgument]
    # Arguments that hold a URL the harness process fetches itself, e.g. `WebFetch.url`.
    url_arguments: frozenset[HarnessToolArgument]


# The patterns of codex and mini-swe-agent are read from the launch command in Harbor's source and have not been checked against a recorded command line.
HARNESSES = (
    Harness(
        name="claude-code",
        process_pattern=re.compile(r"^(\S*/)?claude(\s|$)"),
        command_arguments=frozenset(
            {
                HarnessToolArgument("Bash", "command"),
                HarnessToolArgument("Monitor", "command"),
            }
        ),
        url_arguments=frozenset({HarnessToolArgument("WebFetch", "url")}),
    ),
    # Harbor runs `codex exec ...` from an npm install, so the process is `node .../codex exec ...` and the native binary it starts is `.../codex exec ...`. The `exec` keeps out the `codex --version` that ends Harbor's install.
    Harness(
        name="codex",
        process_pattern=re.compile(
            r"^((\S*/)?node\s+)?(\S*/)?codex(\.js)?\s+exec(\s|$)"
        ),
        command_arguments=frozenset(
            {
                HarnessToolArgument("exec_command", "cmd"),
                HarnessToolArgument("exec", "input"),
            }
        ),
        url_arguments=frozenset(),
    ),
    # Harbor runs `mini-swe-agent --yolo ...` from a `uv tool install`, whose script the kernel starts as `<python> .../mini-swe-agent --yolo ...`. The `--yolo` keeps out the `mini-swe-agent --help` that ends Harbor's install.
    Harness(
        name="mini-swe-agent",
        process_pattern=re.compile(
            r"^((\S*/)?python[0-9.]*\s+)?(\S*/)?mini-swe-agent\s+--yolo(\s|$)"
        ),
        command_arguments=frozenset({HarnessToolArgument("bash", "command")}),
        url_arguments=frozenset(),
    ),
)
HARNESSES_BY_NAME = {harness.name: harness for harness in HARNESSES}
# Harbor agents that start no harness process, e.g. `oracle`, which runs the task's reference solution.
AGENT_NAMES_WITHOUT_HARNESS = frozenset({"oracle", "nop"})


def harness_for(agent_name: str) -> Harness | None:
    """Give the harness of a Harbor agent name, None for an agent without one, and raise `UnknownAgentError` for a name in neither table."""
    if agent_name in HARNESSES_BY_NAME:
        return HARNESSES_BY_NAME[agent_name]
    if agent_name in AGENT_NAMES_WITHOUT_HARNESS:
        return None
    known_names = sorted([*HARNESSES_BY_NAME, *AGENT_NAMES_WITHOUT_HARNESS])
    raise UnknownAgentError(
        f"no harness for the agent {agent_name!r}, known agents are {', '.join(known_names)}. Add it to HARNESSES in netlog/agent_harnesses.py"
    )
