"""Decide the network policy of the agent phase of a task, the hosts that `run_tb.sh` passes to Harbor and the mode it writes into the task.toml for `AGENT_NETWORK` and `AGENT_NETWORK_ALLOWED_HOSTS`.

    python3 netlog/set_agent_network_policy.py allowed-hosts [--model <provider>/<model>] [--hosts-file <file>]
    python3 netlog/set_agent_network_policy.py check <task.toml>
    python3 netlog/set_agent_network_policy.py check-endpoint-variables --agent-network <mode> --agent <agent> [--model <provider>/<model>]
    python3 netlog/set_agent_network_policy.py set <task.toml> <network-mode>

Harbor adds a guess of the model provider's host to an allowlist unless the run gives hosts with `--allow-agent-host`, and records the list it applied nowhere. `run_tb.sh` therefore passes the whole list, i.e. the model provider's host and the hosts of the hosts file, and records it in `run.json`, so the recorded list is the one Harbor applied. `allowed-hosts` prints that list once per run, so an edit of the hosts file during a run changes no task. `set` writes only `network_mode`, since Harbor merges the hosts it is given with the `allowed_hosts` of the task's `[agent]`, which the task must therefore not have. `check` refuses such a task, and any other that `set` would refuse, before any run starts. `check-endpoint-variables` refuses a run under the allowlist whose harness a variable such as `ANTHROPIC_BASE_URL`, in the environment or in a `.env.local` that `harbor run` loads, would send to another host than its provider's. `is_network_restricted` tells `run_tb.sh` whether a task gets Harbor's egress sidecar on local Docker.
"""

import argparse
import json
import os
import re
import sys
import tomllib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
from agent_harnesses import AGENT_NAMES_WITHOUT_HARNESS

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


@dataclass(frozen=True)
class EndpointVariable:
    """An environment variable that sends a harness to another endpoint than the host of `MODEL_PROVIDER_HOSTS`, with the values for which it does so, used by `endpoint_variables_refused_for`."""

    name: str
    # Whether a value of the variable moves the endpoint as Harbor 0.28.0 reads it.
    moves_endpoint: Callable[[str], bool]


def is_set(value: str) -> bool:
    """Tell that a base URL variable moves the endpoint whatever its value. Harbor treats an empty one as unset for some harnesses, so refusing it is deliberately wider than Harbor."""
    return True


def is_not_empty(value: str) -> bool:
    return value != ""


def is_harbor_true(value: str) -> bool:
    """Tell whether Harbor reads a flag as true, as `parse_bool_env_value` of Harbor 0.28.0 does."""
    return value.strip().lower() in HARBOR_TRUE_VALUES


def is_existing_file(value: str) -> bool:
    """Tell whether a path names a file, without which Harbor stops instead of using it."""
    return value != "" and Path(value).is_file()


# The texts that pydantic 2 reads as false for a boolean field of Harbor's config model, after it makes them lowercase.
FALSE_BOOLEAN_TEXTS = frozenset({"0", "off", "f", "false", "n", "no"})
# The values that `parse_bool_env_value` of Harbor 0.28.0 reads as true, after it strips them and makes them lowercase.
HARBOR_TRUE_VALUES = frozenset({"true", "1", "yes"})
ANTHROPIC_BASE_URL_VARIABLES = (
    EndpointVariable("ANTHROPIC_BASE_URL", is_set),
    EndpointVariable("ANTHROPIC_API_BASE", is_set),
)
OPENAI_BASE_URL_VARIABLES = (
    EndpointVariable("OPENAI_BASE_URL", is_set),
    EndpointVariable("OPENAI_API_BASE", is_set),
)
OPENROUTER_BASE_URL_VARIABLES = (
    EndpointVariable("OPENROUTER_BASE_URL", is_set),
    EndpointVariable("OPENROUTER_API_BASE", is_set),
)
# Variables that make Harbor launch Claude Code for Amazon Bedrock.
CLAUDE_CODE_BEDROCK_VARIABLES = (
    EndpointVariable("AWS_BEARER_TOKEN_BEDROCK", is_not_empty),
    EndpointVariable("CLAUDE_CODE_USE_BEDROCK", is_harbor_true),
)
# Variables that make Harbor give codex an `auth.json` instead of the provider's API key.
CODEX_AUTH_JSON_VARIABLES = (
    EndpointVariable("CODEX_AUTH_JSON_PATH", is_existing_file),
    EndpointVariable("CODEX_FORCE_AUTH_JSON", is_harbor_true),
)
# The endpoint variables of each agent with a harness, by the provider of the model, as Harbor 0.28.0 reads them in `resolve_agent_model_connection` and when it launches the harness. A pair without a row, e.g. codex with an `anthropic/` model, for which Harbor names no endpoint, is refused under the allowlist.
PROVIDER_ENDPOINT_VARIABLES: dict[str, dict[str, tuple[EndpointVariable, ...]]] = {
    "claude-code": {
        "anthropic": (*ANTHROPIC_BASE_URL_VARIABLES, *CLAUDE_CODE_BEDROCK_VARIABLES)
    },
    "codex": {
        "openai": (*OPENAI_BASE_URL_VARIABLES, *CODEX_AUTH_JSON_VARIABLES),
        "openrouter": (
            *OPENROUTER_BASE_URL_VARIABLES,
            OPENAI_BASE_URL_VARIABLES[0],
        ),
    },
    "mini-swe-agent": {
        "openai": OPENAI_BASE_URL_VARIABLES,
        "openrouter": (*OPENROUTER_BASE_URL_VARIABLES, *OPENAI_BASE_URL_VARIABLES),
        "anthropic": (*ANTHROPIC_BASE_URL_VARIABLES, *OPENAI_BASE_URL_VARIABLES),
    },
}
# The file that `harbor run` loads from the folder it runs in before it resolves the model connection, without overriding variables that are set already.
ENV_LOCAL_FILE_NAME = ".env.local"
# A line of a dotenv file that sets a variable, e.g. `export OPENAI_BASE_URL=...`, giving its name.
DOTENV_ASSIGNMENT_PATTERN = re.compile(
    r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", re.MULTILINE
)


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
    endpoint_parser = commands.add_parser(
        "check-endpoint-variables",
        help="fail when a set variable would send the harness past the allowlist",
    )
    endpoint_parser.add_argument("--agent-network", required=True, metavar="MODE")
    endpoint_parser.add_argument("--agent", required=True)
    endpoint_parser.add_argument("--model", metavar="PROVIDER/MODEL")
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
    if arguments.command == "check-endpoint-variables":
        env_local_path = Path.cwd() / ENV_LOCAL_FILE_NAME
        try:
            refused_variables = endpoint_variables_refused_for(
                arguments.agent_network, arguments.agent, arguments.model, os.environ
            )
            env_local_text = (
                env_local_path.read_text(encoding="utf-8")
                if env_local_path.is_file()
                else ""
            )
            env_local_variables = env_local_variables_refused_for(
                arguments.agent_network,
                arguments.agent,
                arguments.model,
                env_local_text,
            )
        except (OSError, ValueError) as error:
            sys.exit(f"set_agent_network_policy.py: {error}")
        if refused_variables:
            sys.exit(
                f"set_agent_network_policy.py: {', '.join(refused_variables)} would send {arguments.agent} to another host than the allowlist holds, unset it for AGENT_NETWORK={arguments.agent_network}"
            )
        if env_local_variables:
            sys.exit(
                f"set_agent_network_policy.py: {env_local_path} sets {', '.join(env_local_variables)}, which harbor run loads and which may send {arguments.agent} to another host than the allowlist holds, remove it for AGENT_NETWORK={arguments.agent_network}"
            )
        return
    if arguments.command == "check":
        try:
            task_toml_text = arguments.task_toml.read_text(encoding="utf-8", newline="")
            check_task_config(tomllib.loads(task_toml_text))
            # The rewrite of `set` is tried too, so that `check` refuses every task that `set` would refuse later.
            set_agent_network_mode(task_toml_text, "allowlist")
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


def endpoint_variables_refused_for(
    agent_network: str,
    agent: str,
    model: str | None,
    environment: Mapping[str, str],
) -> list[str]:
    """Give the variables of `endpoint_variables_for` the agent and model that the environment sets to a value that moves the endpoint, when the agent network is `allowlist`.

    The allowlist holds only the provider's host, so a harness sent elsewhere would fail on its own model calls. Without an allowlist none is refused.
    """
    if agent_network != "allowlist":
        return []
    return [
        variable.name
        for variable in endpoint_variables_for(agent, model)
        if variable.name in environment
        and variable.moves_endpoint(environment[variable.name])
    ]


def env_local_variables_refused_for(
    agent_network: str, agent: str, model: str | None, env_local_text: str
) -> list[str]:
    """Give the variables of `endpoint_variables_for` the agent and model that a `.env.local` file sets, whatever their values, when the agent network is `allowlist`."""
    if agent_network != "allowlist":
        return []
    set_names = set(DOTENV_ASSIGNMENT_PATTERN.findall(env_local_text))
    return [
        variable.name
        for variable in endpoint_variables_for(agent, model)
        if variable.name in set_names
    ]


def endpoint_variables_for(
    agent: str, model: str | None
) -> tuple[EndpointVariable, ...]:
    """Give the variables of `PROVIDER_ENDPOINT_VARIABLES` for an agent and the provider of its model, none for an agent without a harness, e.g. `oracle`, and raise a `ValueError` for an agent or provider without a row, since its endpoint is not known."""
    if agent in AGENT_NAMES_WITHOUT_HARNESS:
        return ()
    if agent not in PROVIDER_ENDPOINT_VARIABLES:
        raise ValueError(
            f"the endpoint of the agent {agent} is not known, so the allowlist cannot be checked, add it to PROVIDER_ENDPOINT_VARIABLES"
        )
    variables_by_provider = PROVIDER_ENDPOINT_VARIABLES[agent]
    provider = model.partition("/")[0] if model else ""
    if provider not in variables_by_provider:
        model_forms = ", ".join(f"{name}/<model>" for name in variables_by_provider)
        raise ValueError(
            f"the endpoint of {agent} with the model {model!r} is not known, so the allowlist cannot be checked, use a model of the form {model_forms}"
        )
    return variables_by_provider[provider]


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


def is_network_restricted(task_config: dict[str, Any]) -> bool:
    """Tell whether the task's environment or a phase that runs in it has a network mode other than `public`, as Harbor 0.28.0 resolves the modes.

    On local Docker such a task gets Harbor's egress sidecar, whose network namespace the recorders must join. Only the tables that Harbor reads count, i.e. `[environment]`, `[agent]` and `[verifier]` and those of each step, so a key such as `network_mode` under `[metadata]` does not.
    """
    return any(mode != "public" for mode in container_network_modes_of(task_config))


def container_network_modes_of(task_config: dict[str, Any]) -> list[str]:
    """Give the network mode of the task's environment and the modes that the agent phase and the shared verifier phase set, of the task or of each of its steps.

    A phase without a mode of its own, in its step or in the task, has the environment's, which is among the modes already. A verifier in an environment of its own, see `verifier_environment_mode_of`, runs outside the task's container and is left out. A `steps` that is not a list counts as no steps.
    """
    agent = table_of(task_config, "agent")
    verifier = table_of(task_config, "verifier")
    steps = task_config.get("steps")
    step_tables = (
        [step for step in steps if isinstance(step, dict)]
        if isinstance(steps, list)
        else []
    )
    modes = [environment_network_mode_of(table_of(task_config, "environment"))]
    for step in step_tables or [{}]:
        step_verifier = table_of(step, "verifier")
        phase_modes = [
            table_of(step, "agent").get("network_mode") or agent.get("network_mode")
        ]
        verifier_environment_mode = (
            verifier_environment_mode_of(step_verifier)
            or verifier_environment_mode_of(verifier)
            or "shared"
        )
        if verifier_environment_mode == "shared":
            phase_modes.append(
                step_verifier.get("network_mode") or verifier.get("network_mode")
            )
        modes.extend(mode for mode in phase_modes if mode is not None)
    return modes


def table_of(config: dict[str, Any], key: str) -> dict[str, Any]:
    """Give the table at `key`, or an empty one when there is none."""
    table = config.get(key)
    return table if isinstance(table, dict) else {}


def environment_network_mode_of(environment: dict[str, Any]) -> str:
    """Give the network mode of an `[environment]` table, reading the older `allow_internet` that is false as `no-network` only when neither `network_mode` nor `allowed_hosts` is set, as Harbor does."""
    if "network_mode" in environment:
        return environment["network_mode"]
    if (
        is_read_as_false(environment.get("allow_internet"))
        and "allowed_hosts" not in environment
    ):
        return "no-network"
    return "public"


def is_read_as_false(value: Any) -> bool:
    """Tell whether Harbor's config model reads a value of a boolean field as false, as pydantic 2 does, e.g. `0` or `"off"`."""
    if isinstance(value, bool):
        return not value
    if isinstance(value, int | float):
        return value == 0
    return isinstance(value, str) and value.lower() in FALSE_BOOLEAN_TEXTS


def verifier_environment_mode_of(verifier: dict[str, Any]) -> str | None:
    """Give the `environment_mode` of a `[verifier]` table, `separate` when it has none but an `environment` table, and None when it sets neither, so that a step's verifier takes the task's."""
    if "environment_mode" in verifier:
        return verifier["environment_mode"]
    if "environment" in verifier:
        return "separate"
    return None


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
