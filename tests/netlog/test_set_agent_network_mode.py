"""Tests of `netlog/set_agent_network_mode.awk`, the edit of a task.toml that `run_tb.sh` makes for `AGENT_NETWORK`."""

import subprocess
from pathlib import Path

import pytest

AWK_PROGRAM = Path(__file__).parents[2] / "netlog" / "set_agent_network_mode.awk"

EDIT_CASES = [
    pytest.param(
        "[agent]\ntimeout_sec = 60\n\n[verifier]\ntimeout_sec = 10\n",
        '[agent]\ntimeout_sec = 60\n\nnetwork_mode = "allowlist"\n[verifier]\ntimeout_sec = 10\n',
        id="added at the end of the agent table",
    ),
    pytest.param(
        "[task]\n[agent]\ntimeout_sec = 60\n",
        '[task]\n[agent]\ntimeout_sec = 60\nnetwork_mode = "allowlist"\n',
        id="added when the agent table ends the file",
    ),
    pytest.param(
        '[agent]\nnetwork_mode = "public"\ntimeout_sec = 60\n',
        '[agent]\nnetwork_mode = "allowlist"\ntimeout_sec = 60\n',
        id="replaced instead of written twice",
    ),
    pytest.param(
        '[agent]\n  network_mode="public"\n[verifier]\n',
        '[agent]\nnetwork_mode = "allowlist"\n[verifier]\n',
        id="indented line replaced",
    ),
    pytest.param(
        '[environment]\nnetwork_mode = "public"\n[agent]\n',
        '[environment]\nnetwork_mode = "public"\n[agent]\nnetwork_mode = "allowlist"\n',
        id="other tables left alone",
    ),
]


def edited(toml_text: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    path = tmp_path / "task.toml"
    path.write_text(toml_text)
    return subprocess.run(
        ["awk", "-v", "mode=allowlist", "-f", str(AWK_PROGRAM), str(path)],
        check=False,
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize(("toml_text", "expected"), EDIT_CASES)
def test_agent_network_mode_is_set_once_in_the_agent_table(
    toml_text: str, expected: str, tmp_path: Path
):
    result = edited(toml_text, tmp_path)

    assert (result.returncode, result.stdout) == (0, expected)


def test_a_task_without_an_agent_table_fails(tmp_path: Path):
    assert edited('[task]\nname = "x"\n', tmp_path).returncode == 1
