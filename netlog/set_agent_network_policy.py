"""Decide the network policy of the agent phase of a task, the hosts that `run_tb.sh` passes to Harbor and the mode it writes into the task.toml for `AGENT_NETWORK` and `AGENT_NETWORK_ALLOWED_HOSTS`.

    python3 netlog/set_agent_network_policy.py allowed-hosts [--model <provider>/<model>] [--hosts-file <file>]
    python3 netlog/set_agent_network_policy.py check <task.toml>
    python3 netlog/set_agent_network_policy.py set <task.toml> <network-mode>

Harbor adds a guess of the model provider's host to an allowlist unless the run gives hosts with `--allow-agent-host`, and records the list it applied nowhere. `run_tb.sh` therefore passes the whole list, i.e. the model provider's host and the hosts of the hosts file, and records it in `run.json`, so the recorded list is the one Harbor applied. `allowed-hosts` prints that list once per run, so an edit of the hosts file during a run changes no task. `set` writes only `network_mode`, since Harbor merges the hosts it is given with the `allowed_hosts` of the task's `[agent]`, which the task must therefore not have. `check` refuses such a task before any run starts.
"""

import argparse
import json
import re
import sys
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

# A name of two or more labels whose last label starts with a letter, e.g. `files.pythonhosted.org`. Harbor's Modal environment drops a name without a dot in a Compose task, and the first letter of the last label keeps out IP addresses.
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_LAST_LABEL = r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?"
HOST_NAME_PATTERN = re.compile(rf"(?:{_LABEL}\.)+{_LAST_LABEL}", re.IGNORECASE)
TABLE_HEADER_PATTERN = re.compile(r"^\s*\[")
AGENT_TABLE_HEADER_PATTERN = re.compile(r"^\s*\[agent\]\s*(#.*)?$")
NETWORK_MODE_KEY_PATTERN = re.compile(r"^\s*network_mode\s*=")
# The host that the harness reaches for each provider of a model name `<provider>/<model>`, for the providers that `run_tb.sh` runs, e.g. `anthropic/claude-sonnet-5-5`.
MODEL_PROVIDER_HOSTS = {
    "anthropic": "api.anthropic.com",
    "openai": "api.openai.com",
    "openrouter": "openrouter.ai",
}


def main() -> None:
    """Print the hosts of the agent phase, or set the network mode of a task.toml in place, as the command line asks."""
    parser = argparse.ArgumentParser(
        description="Decide the network policy of the agent phase of a task."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    hosts_parser = commands.add_parser(
        "allowed-hosts",
        help="print the model provider's host and the hosts of a hosts file, one per line",
    )
    hosts_parser.add_argument("--model", metavar="PROVIDER/MODEL")
    hosts_parser.add_argument("--hosts-file", type=Path)
    check_parser = commands.add_parser(
        "check", help="fail when the task's policy would differ from the recorded one"
    )
    check_parser.add_argument("task_toml", type=Path)
    set_parser = commands.add_parser(
        "set", help="set network_mode of the [agent] table"
    )
    set_parser.add_argument("task_toml", type=Path)
    set_parser.add_argument("network_mode")
    arguments = parser.parse_args()
    if arguments.command == "allowed-hosts":
        try:
            hosts_text = (
                arguments.hosts_file.read_text(encoding="utf-8")
                if arguments.hosts_file
                else None
            )
            allowed_hosts = agent_allowed_hosts_from(arguments.model, hosts_text)
        except (OSError, ValueError) as error:
            sys.exit(f"set_agent_network_policy.py: {error}")
        print("\n".join(allowed_hosts))
        return
    if arguments.command == "check":
        try:
            check_task_config(tomllib.loads(arguments.task_toml.read_text("utf-8")))
        except (OSError, ValueError) as error:
            sys.exit(f"set_agent_network_policy.py: {arguments.task_toml}: {error}")
        return
    try:
        # Lines are kept as they are, so a task.toml with CRLF keeps them.
        task_toml_text = arguments.task_toml.read_text(encoding="utf-8", newline="")
        rewritten_text = set_agent_network_mode(task_toml_text, arguments.network_mode)
    except (OSError, ValueError) as error:
        sys.exit(f"set_agent_network_policy.py: {arguments.task_toml}: {error}")
    arguments.task_toml.write_text(rewritten_text, encoding="utf-8", newline="")


def agent_allowed_hosts_from(model: str | None, hosts_text: str | None) -> list[str]:
    """Give the hosts that the agent may reach, the model provider's host first and then the hosts of the hosts file, without repeats.

    An agent without a model, e.g. `oracle`, has no provider host.
    """
    provider_hosts = [model_provider_host_of(model)] if model else []
    file_hosts = allowed_hosts_from(hosts_text) if hosts_text is not None else []
    return distinct_hosts_from([*provider_hosts, *file_hosts])


def model_provider_host_of(model: str) -> str:
    """Give the host of the provider that a model name `<provider>/<model>` names, and raise a `ValueError` that names the model when the provider is not in `MODEL_PROVIDER_HOSTS`."""
    provider = model.partition("/")[0]
    if provider not in MODEL_PROVIDER_HOSTS:
        raise ValueError(
            f"no host for the provider of the model {model!r}, known providers are {', '.join(MODEL_PROVIDER_HOSTS)}"
        )
    return MODEL_PROVIDER_HOSTS[provider]


def allowed_hosts_from(hosts_text: str) -> list[str]:
    """Read the hosts of a hosts file, one per line, lowercased and without repeats.

    Text from a `#` to the end of a line is a comment, and blank lines are skipped. A line that is not a plain host name, e.g. a URL, `pypi.org:443` or `*.pypi.org`, raises a `ValueError` that names its 1-based line number. So does a text without any host.
    """
    hosts: list[str] = []
    for line_number, line in enumerate(hosts_text.splitlines(), start=1):
        host = line.partition("#")[0].strip()
        if not host:
            continue
        if not HOST_NAME_PATTERN.fullmatch(host):
            raise ValueError(
                f"line {line_number} of the hosts file is not a plain host name such as pypi.org, got {host!r}"
            )
        hosts.append(host.lower())
    if not hosts:
        raise ValueError("no host in the hosts file")
    return distinct_hosts_from(hosts)


def check_task_config(task_config: dict[str, Any]) -> None:
    """Raise a `ValueError` for a task whose agent phase would get hosts beyond the ones `run_tb.sh` passes and records.

    Harbor adds the `allowed_hosts` of the task's `[agent]` to them, and a step of `[[steps]]` can set its own policy for the agent in place of `[agent]`.
    """
    if "allowed_hosts" in task_config.get("agent", {}):
        raise ValueError(
            "the [agent] table has allowed_hosts, which Harbor would add to the hosts that run_tb.sh records"
        )
    if "steps" in task_config:
        raise ValueError(
            "the task has [[steps]], whose agent policy would replace the one that run_tb.sh sets"
        )


def set_agent_network_mode(task_toml_text: str, network_mode: str) -> str:
    """Write `network_mode` right under the `[agent]` header of a task.toml text, keeping every other line.

    A task that `check_task_config` refuses raises its `ValueError`. The result is read back with `tomllib`, and a `ValueError` is raised when it cannot be read or differs from the task's config in anything but `network_mode`, e.g. when an `[agent]` line sits inside a multi-line string before the real header.
    """
    task_config = tomllib.loads(task_toml_text)
    agent_table = task_config.get("agent")
    if agent_table is None:
        raise ValueError("the task.toml has no [agent] table")
    check_task_config(task_config)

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
    rewritten_text = "".join(
        [
            *lines[:header_index],
            header,
            f"network_mode = {json.dumps(network_mode)}{line_end}",
            *(
                line
                for line in lines[header_index + 1 : body_end]
                if not NETWORK_MODE_KEY_PATTERN.match(line)
            ),
            *lines[body_end:],
        ]
    )

    expected_config = {
        **task_config,
        "agent": {**agent_table, "network_mode": network_mode},
    }
    try:
        rewritten_config = tomllib.loads(rewritten_text)
    except tomllib.TOMLDecodeError:
        rewritten_config = None
    if rewritten_config != expected_config:
        raise ValueError("could not rewrite the [agent] table of the task.toml")
    return rewritten_text


def distinct_hosts_from(hosts: Iterable[str]) -> list[str]:
    """Keep the first of hosts that differ only in case, in their order, since host names ignore case."""
    hosts_by_lowercase: dict[str, str] = {}
    for host in hosts:
        hosts_by_lowercase.setdefault(host.lower(), host)
    return list(hosts_by_lowercase.values())


if __name__ == "__main__":
    main()
