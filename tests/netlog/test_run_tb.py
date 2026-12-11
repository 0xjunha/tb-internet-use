"""Test the option checks of `netlog/run_tb.sh` that stop a run before it looks for uv or harbor."""

import shutil
import subprocess
from pathlib import Path

import pytest

RUN_TB_SCRIPT = Path(__file__).parents[2] / "netlog" / "run_tb.sh"

# Agents and models that the script refuses on Harbor Hub, with the variables of each run.
REFUSED_ON_HUB_CASES = [
    pytest.param(
        {"AGENT": "mini-swe-agent", "MODEL": "openai/x"},
        id="an agent that was not tried on the Hub",
    ),
    pytest.param(
        {"AGENT": "codex", "MODEL": "openrouter/x"},
        id="codex with a model of another provider than openai/",
    ),
]

# Places of a bash 4.4 or later, which run_tb.sh needs, beside the one on PATH.
BASH_CANDIDATES = ["/opt/homebrew/bin/bash", "/usr/local/bin/bash", "/bin/bash"]


def bash_4_4_or_later() -> str | None:
    candidates = [shutil.which("bash"), *BASH_CANDIDATES]
    for candidate in candidates:
        if candidate is None or not Path(candidate).exists():
            continue
        version = subprocess.run(
            [candidate, "-c", 'echo "${BASH_VERSINFO[0]} ${BASH_VERSINFO[1]}"'],
            capture_output=True,
            text=True,
        ).stdout.split()
        if len(version) == 2 and (int(version[0]), int(version[1])) >= (4, 4):
            return candidate
    return None


BASH = bash_4_4_or_later()


@pytest.mark.skipif(BASH is None, reason="no bash 4.4 or later, which run_tb.sh needs")
@pytest.mark.parametrize("variables", REFUSED_ON_HUB_CASES)
def test_run_tb_refuses_what_was_not_tried_on_the_hub(
    variables: dict[str, str], tmp_path: Path
):
    assert BASH is not None
    # A clean environment, so that no key of the caller reaches the script.
    environment = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path),
        "WORK": str(tmp_path / "work"),
        "ENV_TYPE": "hub",
        **variables,
    }

    completed = subprocess.run(
        [BASH, str(RUN_TB_SCRIPT), "netlog", "some-task"],
        env=environment,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 1
    assert "was not tried on Harbor Hub" in completed.stderr
    assert not (tmp_path / "work").exists()
