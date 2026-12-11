"""Test `netlog/set_agent_network_policy.py`, the hosts that `run_tb.sh` passes to Harbor and the edit of a task.toml that it makes for `AGENT_NETWORK` and `AGENT_NETWORK_ALLOWED_HOSTS`."""

import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from netlog_modules import NETLOG_DIR, netlog_module

set_agent_network_policy_module = netlog_module("set_agent_network_policy")
agent_allowed_hosts_from = set_agent_network_policy_module.agent_allowed_hosts_from
allowed_hosts_from = set_agent_network_policy_module.allowed_hosts_from
set_agent_network_mode = set_agent_network_policy_module.set_agent_network_mode


def run_command_line(
    *arguments: str, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-I",
            str(NETLOG_DIR / "set_agent_network_policy.py"),
            *arguments,
        ],
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
    )


MODE_CASES = [
    pytest.param(
        "[agent]\ntimeout_sec = 60\n\n[verifier]\ntimeout_sec = 10\n",
        '[agent]\nnetwork_mode = "allowlist"\ntimeout_sec = 60\n\n[verifier]\ntimeout_sec = 10\n',
        id="no network_mode yet",
    ),
    pytest.param(
        "[task]\n[agent]",
        '[task]\n[agent]\nnetwork_mode = "allowlist"\n',
        id="header ends the file",
    ),
    pytest.param(
        '[agent]\ntimeout_sec = 60\n  network_mode="public"\n[verifier]\n',
        '[agent]\nnetwork_mode = "allowlist"\ntimeout_sec = 60\n[verifier]\n',
        id="existing indented network_mode replaced",
    ),
    pytest.param(
        '[environment]\nnetwork_mode = "public"\n[agent] # phase\n[verifier]\nnetwork_mode = "public"\n',
        '[environment]\nnetwork_mode = "public"\n[agent] # phase\nnetwork_mode = "allowlist"\n[verifier]\nnetwork_mode = "public"\n',
        id="other tables left alone",
    ),
]


@pytest.mark.parametrize(("toml_text", "expected"), MODE_CASES)
def test_network_mode_is_written_once_under_the_agent_header(
    toml_text: str, expected: str
):
    assert set_agent_network_mode(toml_text, "allowlist") == expected


@pytest.mark.parametrize(
    "toml_text",
    [
        pytest.param('[task]\nname = "x"\n', id="no agent table"),
        pytest.param("agent.timeout_sec = 60\n", id="agent table as dotted keys"),
    ],
)
def test_a_task_without_an_agent_header_fails(toml_text: str):
    with pytest.raises(ValueError, match=r"\[agent\]"):
        set_agent_network_mode(toml_text, "allowlist")


def test_a_task_whose_agent_table_has_allowed_hosts_fails():
    """Harbor would add them to the hosts given with `--allow-agent-host`, so `run.json` would not hold the whole list."""
    with pytest.raises(ValueError, match="allowed_hosts"):
        set_agent_network_mode(
            '[agent]\nallowed_hosts = ["example.com"]\n', "allowlist"
        )


def test_a_task_with_steps_fails():
    """A step can set its own policy for the agent in place of `[agent]`."""
    with pytest.raises(ValueError, match="steps"):
        set_agent_network_mode(
            '[agent]\ntimeout_sec = 60\n[[steps]]\nname = "a"\n', "allowlist"
        )


def test_command_line_checks_a_task_before_any_run(tmp_path: Path):
    task_toml = tmp_path / "task.toml"
    task_toml.write_text('[agent]\nallowed_hosts = ["example.com"]\n')

    result = run_command_line("check", str(task_toml))

    assert result.returncode == 1
    assert "allowed_hosts" in result.stderr


NETWORK_RESTRICTED_CASES = [
    pytest.param(
        '[verifier]\nnetwork_mode = "no-network"\n[verifier.environment]\ndocker_image = "x"\n',
        False,
        id="a verifier in an environment of its own",
    ),
    pytest.param(
        '[agent]\nnetwork_mode = "allowlist"\n',
        True,
        id="the agent phase of the task, as run_tb.sh writes it",
    ),
    pytest.param(
        '[[steps]]\nname = "a"\n[steps.agent]\nnetwork_mode = "no-network"\n',
        True,
        id="the agent phase of a step",
    ),
    pytest.param(
        '[[steps]]\nname = "a"\n[steps.verifier]\nnetwork_mode = "no-network"\n',
        True,
        id="the verifier phase of a step",
    ),
    pytest.param(
        '[verifier]\nnetwork_mode = "no-network"\n'
        '[[steps]]\nname = "a"\n[steps.verifier]\nenvironment_mode = "separate"\n',
        False,
        id="a step's own separate verifier environment",
    ),
    pytest.param(
        "[environment]\nallow_internet = false\n",
        True,
        id="the older allow_internet",
    ),
    pytest.param(
        '[environment]\nallow_internet = "off"\n',
        True,
        id="the older allow_internet as a text that Harbor reads as false",
    ),
    pytest.param(
        "[environment]\nallow_internet = 0\n",
        True,
        id="the older allow_internet as a number that Harbor reads as false",
    ),
    pytest.param(
        '[environment]\nallow_internet = false\nallowed_hosts = ["a.example.com"]\n',
        False,
        id="the older allow_internet beside allowed_hosts",
    ),
    pytest.param(
        'steps = 5\n[agent]\nnetwork_mode = "allowlist"\n',
        True,
        id="steps that is not a list",
    ),
    pytest.param(
        '[verifier]\nnetwork_mode = "no-network"\n',
        True,
        id="a verifier in the task's environment",
    ),
    pytest.param(
        '[environment]\nnetwork_mode = "no-network"\n',
        True,
        id="the task's environment",
    ),
    pytest.param(
        '[metadata]\nnetwork_mode = "no-network"\nallow_internet = false\n',
        False,
        id="a table that Harbor does not read for the network",
    ),
    pytest.param(
        '[environment.env]\nnetwork_mode = "no-network"\n',
        False,
        id="a variable of the environment named network_mode",
    ),
    pytest.param(
        '[environment]\nnetwork_mode = "public"\nallow_internet = false\n',
        False,
        id="network_mode before the older allow_internet",
    ),
    pytest.param(
        '[verifier]\nenvironment_mode = "separate"\n'
        '[[steps]]\nname = "a"\n[steps.verifier]\nnetwork_mode = "no-network"\n',
        False,
        id="a step's verifier that takes the task's separate environment",
    ),
    pytest.param(
        '[verifier]\nenvironment_mode = "separate"\nnetwork_mode = "no-network"\n',
        False,
        id="a verifier set to a separate environment",
    ),
    pytest.param(
        '[verifier]\nenvironment_mode = "shared"\nnetwork_mode = "no-network"\n',
        True,
        id="a verifier set to the shared environment",
    ),
]


@pytest.mark.parametrize(("toml_text", "expected"), NETWORK_RESTRICTED_CASES)
def test_only_a_phase_in_the_task_s_container_makes_the_network_restricted(
    toml_text: str, expected: bool
):
    """On local Docker a restricted task gets Harbor's egress sidecar, whose network the recorders join instead of the task's main network."""
    assert (
        set_agent_network_policy_module.is_network_restricted(tomllib.loads(toml_text))
        is expected
    )


def test_command_line_check_refuses_a_task_that_set_would_refuse(tmp_path: Path):
    task_toml = tmp_path / "task.toml"
    task_toml.write_text("[environment]\ncpus = 1\n")

    checked = run_command_line("check", str(task_toml))
    rewritten = run_command_line("set", str(task_toml), "allowlist")

    assert (checked.returncode, rewritten.returncode) == (1, 1)
    assert checked.stderr == rewritten.stderr
    assert "no [agent] table" in checked.stderr


def test_a_rewrite_that_changes_the_task_fails():
    toml_text = '[task]\ndescription = """\n[agent]\n"""\n[agent]\ntimeout_sec = 60\n'

    with pytest.raises(ValueError, match="could not rewrite"):
        set_agent_network_mode(toml_text, "allowlist")


AGENT_ALLOWED_HOSTS_CASES = [
    pytest.param(
        "anthropic/claude-sonnet-5-5", None, ["api.anthropic.com"], id="anthropic"
    ),
    pytest.param("openai/gpt-5", None, ["api.openai.com"], id="openai"),
    pytest.param(
        "openrouter/qwen/qwen3-coder", None, ["openrouter.ai"], id="openrouter"
    ),
    pytest.param(
        "openai/gpt-5",
        "pypi.org\nAPI.openai.com\n",
        ["api.openai.com", "pypi.org"],
        id="provider host first and a repeat in the file dropped",
    ),
    pytest.param(None, "pypi.org\n", ["pypi.org"], id="oracle without a model"),
    pytest.param(None, None, [], id="oracle without a hosts file"),
]


@pytest.mark.parametrize(("model", "hosts_text", "expected"), AGENT_ALLOWED_HOSTS_CASES)
def test_agent_allowed_hosts_are_the_provider_host_and_the_file_hosts(
    model: str | None, hosts_text: str | None, expected: list[str]
):
    assert agent_allowed_hosts_from(model, hosts_text) == expected


def test_a_model_of_an_unknown_provider_fails_with_its_name():
    with pytest.raises(ValueError, match="'gemini/gemini-3-pro'"):
        agent_allowed_hosts_from("gemini/gemini-3-pro", None)


ENDPOINT_VARIABLE_NAMES = [
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_API_BASE",
    "OPENAI_BASE_URL",
    "OPENAI_API_BASE",
    "OPENROUTER_BASE_URL",
    "OPENROUTER_API_BASE",
]
# The variables that send each harness elsewhere, by agent and model, as Harbor 0.28.0 resolves them, e.g. codex with an `openrouter/` model reads `OPENAI_BASE_URL` but not `OPENAI_API_BASE`.
REDIRECTING_VARIABLES = {
    ("claude-code", "anthropic/claude-sonnet-5-5"): {
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_API_BASE",
    },
    ("codex", "openai/gpt-5"): {"OPENAI_BASE_URL", "OPENAI_API_BASE"},
    ("codex", "openrouter/openai/gpt-5"): {
        "OPENROUTER_BASE_URL",
        "OPENROUTER_API_BASE",
        "OPENAI_BASE_URL",
    },
    ("mini-swe-agent", "openai/gpt-5"): {"OPENAI_BASE_URL", "OPENAI_API_BASE"},
    ("mini-swe-agent", "openrouter/qwen/qwen3-coder"): {
        "OPENROUTER_BASE_URL",
        "OPENROUTER_API_BASE",
        "OPENAI_BASE_URL",
        "OPENAI_API_BASE",
    },
    ("mini-swe-agent", "anthropic/claude-sonnet-5-5"): {
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_API_BASE",
        "OPENAI_BASE_URL",
        "OPENAI_API_BASE",
    },
}
ENDPOINT_VARIABLE_CASES = [
    pytest.param(
        agent,
        model,
        variable,
        variable in redirecting,
        id=f"{agent} {model} {variable}",
    )
    for (agent, model), redirecting in REDIRECTING_VARIABLES.items()
    for variable in ENDPOINT_VARIABLE_NAMES
]


@pytest.mark.parametrize(
    ("agent", "model", "variable", "is_refused"), ENDPOINT_VARIABLE_CASES
)
def test_a_variable_that_sends_the_harness_elsewhere_is_refused_under_the_allowlist(
    agent: str, model: str, variable: str, is_refused: bool
):
    """A variable is set even when empty, as Harbor tests it."""
    refused = set_agent_network_policy_module.endpoint_variables_refused_for(
        "allowlist", agent, model, {variable: ""}
    )

    assert refused == ([variable] if is_refused else [])


def test_no_variable_is_refused_without_an_allowlist():
    environment = dict.fromkeys(ENDPOINT_VARIABLE_NAMES, "https://gateway.example")

    assert (
        set_agent_network_policy_module.endpoint_variables_refused_for(
            "", "claude-code", "anthropic/claude-sonnet-5-5", environment
        )
        == []
    )


# Variables that move the endpoint only for some values, with a value that moves it and one that does not, as Harbor 0.28.0 reads them.
VALUE_DEPENDENT_VARIABLE_CASES = [
    pytest.param(
        "claude-code",
        "anthropic/claude-sonnet-5-5",
        "AWS_BEARER_TOKEN_BEDROCK",
        "made-up",
        "",
        id="claude-code AWS_BEARER_TOKEN_BEDROCK",
    ),
    pytest.param(
        "claude-code",
        "anthropic/claude-sonnet-5-5",
        "CLAUDE_CODE_USE_BEDROCK",
        " Yes ",
        "maybe",
        id="claude-code CLAUDE_CODE_USE_BEDROCK",
    ),
    pytest.param(
        "codex",
        "openai/gpt-5",
        "CODEX_FORCE_AUTH_JSON",
        "true",
        "0",
        id="codex CODEX_FORCE_AUTH_JSON",
    ),
]


@pytest.mark.parametrize(
    ("agent", "model", "variable", "moving_value", "other_value"),
    VALUE_DEPENDENT_VARIABLE_CASES,
)
def test_a_variable_is_refused_only_for_a_value_that_moves_the_endpoint(
    agent: str, model: str, variable: str, moving_value: str, other_value: str
):
    refused_for = set_agent_network_policy_module.endpoint_variables_refused_for

    assert (
        refused_for("allowlist", agent, model, {variable: moving_value}),
        refused_for("allowlist", agent, model, {variable: other_value}),
    ) == ([variable], [])


def test_an_auth_json_path_is_refused_only_when_it_names_a_file(tmp_path: Path):
    """Harbor stops by itself when the file does not exist."""
    auth_json_path = tmp_path / "auth.json"
    auth_json_path.write_text("{}")
    refused_for = set_agent_network_policy_module.endpoint_variables_refused_for

    assert (
        refused_for(
            "allowlist",
            "codex",
            "openai/gpt-5",
            {"CODEX_AUTH_JSON_PATH": str(auth_json_path)},
        ),
        refused_for(
            "allowlist",
            "codex",
            "openai/gpt-5",
            {"CODEX_AUTH_JSON_PATH": str(tmp_path / "missing.json")},
        ),
    ) == (["CODEX_AUTH_JSON_PATH"], [])


def test_a_variable_of_another_harness_is_not_refused():
    assert (
        set_agent_network_policy_module.endpoint_variables_refused_for(
            "allowlist",
            "mini-swe-agent",
            "anthropic/claude-sonnet-5-5",
            {"CLAUDE_CODE_USE_BEDROCK": "1", "CODEX_FORCE_AUTH_JSON": "1"},
        )
        == []
    )


def test_an_agent_without_a_harness_has_no_endpoint_variable():
    assert (
        set_agent_network_policy_module.endpoint_variables_refused_for(
            "allowlist",
            "oracle",
            None,
            {"ANTHROPIC_BASE_URL": "https://gateway.example"},
        )
        == []
    )


@pytest.mark.parametrize(
    ("agent", "model", "message"),
    [
        pytest.param(
            "codex",
            "anthropic/claude-sonnet-5-5",
            "openai/<model>, openrouter/<model>",
            id="codex with an anthropic model, for which Harbor names no endpoint",
        ),
        pytest.param(
            "made-up-harness",
            "openai/gpt-5",
            "PROVIDER_ENDPOINT_VARIABLES",
            id="an agent with a harness but without a row",
        ),
    ],
)
def test_an_agent_and_provider_whose_endpoint_is_not_known_is_refused(
    agent: str, model: str, message: str
):
    with pytest.raises(ValueError, match=re.escape(message)):
        set_agent_network_policy_module.endpoint_variables_refused_for(
            "allowlist", agent, model, {}
        )


def test_a_dotenv_line_that_sets_an_endpoint_variable_is_refused_whatever_its_value():
    env_local_text = "# ANTHROPIC_BASE_URL=x\nexport OPENAI_BASE_URL=\nOTHER=1\n"

    assert set_agent_network_policy_module.env_local_variables_refused_for(
        "allowlist", "codex", "openai/gpt-5", env_local_text
    ) == ["OPENAI_BASE_URL"]


def test_command_line_refuses_an_env_local_that_sets_an_endpoint_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    for variable in ENDPOINT_VARIABLE_NAMES:
        monkeypatch.delenv(variable, raising=False)
    (tmp_path / ".env.local").write_text("ANTHROPIC_API_BASE=https://gateway.example\n")

    result = run_command_line(
        "check-endpoint-variables",
        "--agent-network",
        "allowlist",
        "--agent",
        "claude-code",
        "--model",
        "anthropic/claude-sonnet-5-5",
        cwd=tmp_path,
    )

    assert (
        result.returncode,
        ".env.local sets ANTHROPIC_API_BASE" in result.stderr,
    ) == (1, True)


def test_command_line_refuses_an_agent_and_provider_whose_endpoint_is_not_known():
    result = run_command_line(
        "check-endpoint-variables",
        "--agent-network",
        "allowlist",
        "--agent",
        "codex",
        "--model",
        "anthropic/claude-sonnet-5-5",
    )

    assert (
        result.returncode,
        result.stderr.startswith("set_agent_network_policy.py: the endpoint of codex"),
    ) == (1, True)


def test_command_line_refuses_a_set_endpoint_variable_under_the_allowlist(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gateway.example")

    result = run_command_line(
        "check-endpoint-variables",
        "--agent-network",
        "allowlist",
        "--agent",
        "claude-code",
        "--model",
        "anthropic/claude-sonnet-5-5",
    )

    assert result.returncode == 1
    assert "ANTHROPIC_BASE_URL" in result.stderr


def test_hosts_file_skips_comments_and_blank_lines_and_repeats():
    hosts_text = "# package indexes\n\nPyPI.org\nfiles.pythonhosted.org  # wheels\n   \npypi.org\n"

    assert allowed_hosts_from(hosts_text) == ["pypi.org", "files.pythonhosted.org"]


@pytest.mark.parametrize(
    "bad_line",
    [
        "https://pypi.org/simple",
        "pypi.org:443",
        "*.pythonhosted.org",
        "localhost",
        "10.0.0.1",
        "pypi.org github.com",
        "-bad.example.com",
    ],
)
def test_hosts_file_line_that_is_not_a_plain_host_name_fails(bad_line: str):
    with pytest.raises(ValueError, match="line 3 "):
        allowed_hosts_from(f"# hosts\npypi.org\n{bad_line}\n")


def test_hosts_file_without_a_host_fails():
    with pytest.raises(ValueError, match="no host"):
        allowed_hosts_from("# nothing yet\n\n")


def test_command_line_prints_the_allowed_hosts_one_per_line(tmp_path: Path):
    hosts_file = tmp_path / "hosts.txt"
    hosts_file.write_text("# indexes\nPyPI.org\n\nfiles.pythonhosted.org\n")

    result = run_command_line(
        "allowed-hosts", "--model", "anthropic/x", "--hosts-file", str(hosts_file)
    )

    assert (result.returncode, result.stdout) == (
        0,
        "api.anthropic.com\npypi.org\nfiles.pythonhosted.org\n",
    )


def test_command_line_fails_on_a_bad_hosts_file(tmp_path: Path):
    hosts_file = tmp_path / "hosts.txt"
    hosts_file.write_text("pypi.org\nhttps://example.com\n")

    result = run_command_line("allowed-hosts", "--hosts-file", str(hosts_file))

    assert (result.returncode, result.stdout) == (1, "")
    assert "line 2 " in result.stderr


def test_command_line_rewrites_the_task_toml_in_place_keeping_crlf(tmp_path: Path):
    task_toml = tmp_path / "task.toml"
    task_toml.write_bytes(b"[agent]\r\ntimeout_sec = 60\r\n")

    result = run_command_line("set", str(task_toml), "allowlist")

    assert result.returncode == 0, result.stderr
    assert task_toml.read_bytes() == (
        b'[agent]\r\nnetwork_mode = "allowlist"\r\ntimeout_sec = 60\r\n'
    )
