"""Test `netlog/set_agent_network_policy.py`, the hosts that `run_tb.sh` passes to Harbor and the edit of a task.toml that it makes for `AGENT_NETWORK` and `AGENT_NETWORK_ALLOWED_HOSTS`."""

import subprocess
import sys
from pathlib import Path

import pytest
from netlog_modules import NETLOG_DIR, netlog_module

set_agent_network_policy_module = netlog_module("set_agent_network_policy")
agent_allowed_hosts_from = set_agent_network_policy_module.agent_allowed_hosts_from
allowed_hosts_from = set_agent_network_policy_module.allowed_hosts_from
set_agent_network_mode = set_agent_network_policy_module.set_agent_network_mode


def run_command_line(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-I",
            str(NETLOG_DIR / "set_agent_network_policy.py"),
            *arguments,
        ],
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
