"""Test `netlog/run_tb.sh`, its option checks and the steps submit and collect of Harbor Hub jobs, with a fake `harbor` that answers from files."""

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

RUN_TB_SCRIPT = Path(__file__).parents[2] / "netlog" / "run_tb.sh"
FAKE_HARBOR_SCRIPT = Path(__file__).parent / "fake_harbor.py"
TASK_NAMES = ["task-a", "task-b", "task-c"]
# The trial folders of a job of the three tasks with one trial each, as `fake_harbor.py` downloads them.
TRIAL_NAMES = ["task-a-tmp-0a1b__X1", "task-b-tmp-2c3d__Y2", "task-c-tmp-4e5f__Z3"]
# Places of a bash 4.4 or later, which run_tb.sh needs, beside the one on PATH.
BASH_CANDIDATES = ["/opt/homebrew/bin/bash", "/usr/local/bin/bash", "/bin/bash"]


def pinned_commit_of(script_text: str) -> str:
    """Give the commit TB_REF of run_tb.sh, which the fake `git` gives as the commit of the clone."""
    match = re.search(r"^TB_REF=(\w+)$", script_text, re.MULTILINE)
    assert match is not None
    return match[1]


TB_REF = pinned_commit_of(RUN_TB_SCRIPT.read_text())
TB_VERSION = TB_REF[:7]


def bash_4_4_or_later() -> str | None:
    candidates = [shutil.which("bash"), *BASH_CANDIDATES]
    for candidate in candidates:
        if candidate is None or not Path(candidate).exists():
            continue
        version = subprocess.run(
            [candidate, "-c", 'echo "${BASH_VERSINFO[0]} ${BASH_VERSINFO[1]}"'],
            check=False,
            capture_output=True,
            text=True,
        ).stdout.split()
        if len(version) == 2 and (int(version[0]), int(version[1])) >= (4, 4):
            return candidate
    return None


BASH = bash_4_4_or_later()
UV = shutil.which("uv")
needs_bash = pytest.mark.skipif(
    BASH is None, reason="no bash 4.4 or later, which run_tb.sh needs"
)
needs_bash_and_uv = pytest.mark.skipif(
    BASH is None or UV is None,
    reason="no bash 4.4 or later or no uv, which run_tb.sh needs",
)


@dataclass(frozen=True)
class HubSetup:
    """Folders of one test of submit and collect, with a clone of three tasks and a fake `harbor` and `git` on `PATH`."""

    tmp_path: Path
    work_dir: Path
    # The state folder of `fake_harbor.py`.
    state_dir: Path
    bin_dir: Path

    def run(
        self, *arguments: str, **variables: str
    ) -> subprocess.CompletedProcess[str]:
        """Run run_tb.sh with the given arguments and environment variables beside those of the setup."""
        assert BASH is not None and UV is not None
        # No variable of the caller is passed but HOME, which uv needs for its cache, so that no key reaches the script.
        environment = {
            "PATH": f"{self.bin_dir}:{Path(UV).parent}:/usr/bin:/bin",
            "HOME": os.environ["HOME"],
            "WORK": str(self.work_dir),
            "FAKE_HARBOR_STATE": str(self.state_dir),
            **variables,
        }
        return subprocess.run(
            [BASH, str(RUN_TB_SCRIPT), *arguments],
            check=False,
            env=environment,
            cwd=self.tmp_path,
            capture_output=True,
            text=True,
        )

    def harbor_calls(self) -> list[dict[str, Any]]:
        calls_path = self.state_dir / "calls.jsonl"
        if not calls_path.exists():
            return []
        return [json.loads(line) for line in calls_path.read_text().splitlines()]

    def launch_calls(self) -> list[dict[str, Any]]:
        return [call for call in self.harbor_calls() if call["arguments"][0] == "run"]

    def calls_of(self, *command: str) -> list[dict[str, Any]]:
        return [
            call
            for call in self.harbor_calls()
            if call["arguments"][: len(command)] == list(command)
        ]

    def set_hub_job_names(self, *job_names: str) -> None:
        """Make `harbor hub job list` answer with jobs of the given names."""
        items = [
            {
                "id": f"id-{i}",
                "name": name,
                "state": "completed",
                "organization_id": "org",
            }
            for i, name in enumerate(job_names)
        ]
        (self.state_dir / "job_list.json").write_text(
            json.dumps({"items": items, "next_cursor": None, "total": len(items)})
        )

    def set_hub_job_status(self, status: str) -> None:
        (self.state_dir / "job_status.json").write_text(json.dumps({"status": status}))


def option_value(arguments: list[str], option: str) -> str:
    return arguments[arguments.index(option) + 1]


@pytest.fixture
def hub(tmp_path: Path) -> HubSetup:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "harbor").write_text(
        f'#!/bin/sh\nexec "{sys.executable}" -I "{FAKE_HARBOR_SCRIPT}" "$@"\n'
    )
    (bin_dir / "git").write_text(f"#!/bin/sh\necho {TB_REF}\n")
    for command in bin_dir.iterdir():
        command.chmod(0o755)
    work_dir = tmp_path / "work"
    clone_dir = work_dir / "cache" / "terminal-bench"
    (clone_dir / ".git").mkdir(parents=True)
    for task_name in TASK_NAMES:
        task_dir = clone_dir / "tasks" / task_name
        (task_dir / "environment").mkdir(parents=True)
        (task_dir / "task.toml").write_text(
            f'# canary\n[task]\nname = "terminal-bench/{task_name}"\n'
            "[agent]\ntimeout_sec = 28800.0\n[verifier]\ntimeout_sec = 600.0\n"
        )
        (task_dir / "instruction.md").write_text("Do the task.\n")
        (task_dir / "environment" / "Dockerfile").write_text("FROM ubuntu\n")
    state_dir = tmp_path / "harbor-state"
    state_dir.mkdir()
    (state_dir / "trial_names.json").write_text(json.dumps(TRIAL_NAMES))
    return HubSetup(tmp_path, work_dir, state_dir, bin_dir)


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
# The job name for each setting of the agent network, with the variables of the submit and the name of the hosts file, if any.
JOB_NAME_CASES = [
    pytest.param(
        {"CLAUDE_CODE_OAUTH_TOKEN": "test-token"},
        None,
        f"internet--tb-{TB_VERSION}--claude-sonnet-5-5--claude-code--on",
        id="claude-code on the open network",
    ),
    pytest.param(
        {"AGENT": "oracle", "AGENT_NETWORK": "allowlist"},
        None,
        f"internet--tb-{TB_VERSION}--oracle--off",
        id="oracle under the allowlist alone",
    ),
    pytest.param(
        {"AGENT": "oracle", "AGENT_NETWORK": "allowlist"},
        "pkg.txt",
        f"internet--tb-{TB_VERSION}--oracle--pkg",
        id="oracle under the allowlist with a hosts file",
    ),
]
# The tasks of a job for the task names given to submit and the lines of EXCLUDE_TASKS, if any.
TASK_SELECTION_CASES = [
    pytest.param([], None, TASK_NAMES, id="every task of the clone"),
    pytest.param(["task-a", "task-c"], None, ["task-a", "task-c"], id="given tasks"),
    pytest.param(
        [],
        "# left out for now\n\ntask-b  # too slow\n",
        ["task-a", "task-c"],
        id="every task without the excluded one",
    ),
    pytest.param(
        ["task-a", "task-b"],
        "task-b\n",
        ["task-a"],
        id="given tasks without the excluded one",
    ),
]
ORACLE_JOB_NAME = f"internet--tb-{TB_VERSION}--oracle--on"


@needs_bash
@pytest.mark.parametrize("arguments", [["netlog", "some-task"], ["submit", "netlog"]])
@pytest.mark.parametrize("variables", REFUSED_ON_HUB_CASES)
def test_run_tb_refuses_what_was_not_tried_on_the_hub(
    variables: dict[str, str], arguments: list[str], tmp_path: Path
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
        [BASH, str(RUN_TB_SCRIPT), *arguments],
        check=False,
        env=environment,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 1
    assert "was not tried on Harbor Hub" in completed.stderr
    assert not (tmp_path / "work").exists()


@needs_bash_and_uv
@pytest.mark.parametrize(("variables", "hosts_file_name", "job_name"), JOB_NAME_CASES)
def test_submit_names_the_job_after_its_model_harness_and_setting(
    hub: HubSetup,
    variables: dict[str, str],
    hosts_file_name: str | None,
    job_name: str,
):
    if hosts_file_name is not None:
        hosts_file = hub.tmp_path / hosts_file_name
        hosts_file.write_text("pypi.org\n")
        variables = {**variables, "AGENT_NETWORK_ALLOWED_HOSTS": str(hosts_file)}

    completed = hub.run("submit", "netlog", **variables)

    assert completed.returncode == 0, completed.stderr
    [launch_call] = hub.launch_calls()
    assert option_value(launch_call["arguments"], "--job-name") == job_name
    assert (hub.work_dir / "hub-jobs" / job_name / "hub_job_id").is_file()


@needs_bash_and_uv
@pytest.mark.parametrize("where", ["local folder", "Hub"])
def test_submit_refuses_a_job_submitted_before(hub: HubSetup, where: str):
    if where == "local folder":
        (hub.work_dir / "hub-jobs" / ORACLE_JOB_NAME).mkdir(parents=True)
    else:
        hub.set_hub_job_names(ORACLE_JOB_NAME)

    completed = hub.run("submit", "netlog", AGENT="oracle")

    assert completed.returncode == 1
    assert ORACLE_JOB_NAME in completed.stderr
    assert hub.launch_calls() == []


@needs_bash_and_uv
def test_submit_launches_when_the_hub_has_only_jobs_of_longer_names(hub: HubSetup):
    """`harbor hub job list --search` matches free text, so a job whose name only starts with this one is another job."""
    hub.set_hub_job_names(f"{ORACLE_JOB_NAME}-old", f"{ORACLE_JOB_NAME}--pkg")

    completed = hub.run("submit", "netlog", AGENT="oracle")

    assert completed.returncode == 0, completed.stderr
    assert len(hub.launch_calls()) == 1


@needs_bash_and_uv
@pytest.mark.parametrize(
    ("task_names", "excluded_tasks_text", "launched_task_names"), TASK_SELECTION_CASES
)
def test_submit_selects_the_given_or_all_tasks_without_the_excluded_ones(
    hub: HubSetup,
    task_names: list[str],
    excluded_tasks_text: str | None,
    launched_task_names: list[str],
):
    variables = {"AGENT": "oracle"}
    if excluded_tasks_text is not None:
        exclude_file = hub.tmp_path / "excluded.txt"
        exclude_file.write_text(excluded_tasks_text)
        variables["EXCLUDE_TASKS"] = str(exclude_file)

    completed = hub.run("submit", "netlog", *task_names, **variables)

    assert completed.returncode == 0, completed.stderr
    [launch_call] = hub.launch_calls()
    assert sorted(launch_call["task_copies"]) == launched_task_names


@needs_bash_and_uv
def test_submit_refuses_an_exclude_file_with_a_name_that_is_no_task(hub: HubSetup):
    exclude_file = hub.tmp_path / "excluded.txt"
    exclude_file.write_text("task-a\ntask-z\n")

    completed = hub.run(
        "submit", "netlog", AGENT="oracle", EXCLUDE_TASKS=str(exclude_file)
    )

    assert completed.returncode == 1
    assert "task-z" in completed.stderr
    assert hub.harbor_calls() == []


@needs_bash_and_uv
def test_submit_launches_one_job_of_every_task_copy_and_returns(hub: HubSetup):
    completed = hub.run(
        "submit",
        "netlog",
        AGENT="oracle",
        AGENT_HOURS="0.5",
        REPETITIONS="3",
        MAX_CONCURRENT_TRIALS="2",
    )

    assert completed.returncode == 0, completed.stderr
    [launch_call] = hub.launch_calls()
    arguments = launch_call["arguments"]
    assert option_value(arguments, "-k") == "3"
    assert option_value(arguments, "-n") == "2"
    assert "--launch" in arguments and "-y" in arguments
    # The limit of each task is in its copy, since a multiplier would hold for the whole job.
    assert "--agent-timeout-multiplier" not in arguments
    assert launch_call["task_copies"] == {
        task_name: {"agent_timeout_sec": 1800.0, "has_compose_file": True}
        for task_name in TASK_NAMES
    }
    assert [call["arguments"][:3] for call in hub.harbor_calls()] == [
        ["hub", "job", "list"],
        ["run", "-p", option_value(arguments, "-p")],
    ]
    # Only the job folder is left, without the task copies.
    assert [path.name for path in (hub.work_dir / "hub-jobs").iterdir()] == [
        ORACLE_JOB_NAME
    ]


@needs_bash_and_uv
def test_collect_skips_a_running_job_then_collects_it_once(hub: HubSetup):
    job_dir = hub.work_dir / "hub-jobs" / ORACLE_JOB_NAME
    assert hub.run("submit", "netlog", AGENT="oracle").returncode == 0
    hub.set_hub_job_status("running")

    running_collect = hub.run("collect")

    assert running_collect.returncode == 0, running_collect.stderr
    assert hub.calls_of("hub", "job", "download") == []
    assert not (job_dir / "collected").exists()

    hub.set_hub_job_status("completed")
    ended_collect = hub.run("collect")

    assert ended_collect.returncode == 0, ended_collect.stderr
    assert len(hub.calls_of("hub", "job", "download")) == 1
    job_id = (job_dir / "hub_job_id").read_text().strip()
    trial_names = sorted(
        path.name for path in (job_dir / "harbor").iterdir() if path.is_dir()
    )
    assert trial_names == TRIAL_NAMES
    for trial_name in trial_names:
        run = json.loads(
            (
                job_dir / "harbor" / trial_name / "netlog-summary" / "run.json"
            ).read_text()
        )
        assert run["task"] == "terminal-bench/" + trial_name.split("-tmp-")[0]
        assert run["run_options"]["run_id"] == f"{ORACLE_JOB_NAME}/{trial_name}"
        assert run["run_options"]["hub_job_id"] == job_id
        assert run["run_options"]["recording"] == "netlog"

    calls_before = hub.harbor_calls()
    repeated_collect = hub.run("collect")

    assert repeated_collect.returncode == 0, repeated_collect.stderr
    assert hub.harbor_calls() == calls_before
    assert repeated_collect.stdout.startswith("nothing to collect")


@needs_bash_and_uv
def test_collect_finishes_a_collect_cut_short_without_a_second_download(hub: HubSetup):
    job_dir = hub.work_dir / "hub-jobs" / ORACLE_JOB_NAME
    assert hub.run("submit", "netlog", AGENT="oracle").returncode == 0
    hub.set_hub_job_status("completed")
    assert hub.run("collect").returncode == 0
    # A collect cut short after the download, before the last summary and the mark.
    summary_dir = job_dir / "harbor" / "task-b-tmp-2c3d__Y2" / "netlog-summary"
    shutil.rmtree(summary_dir)
    (job_dir / "collected").unlink()

    completed = hub.run("collect")

    assert completed.returncode == 0, completed.stderr
    assert (summary_dir / "run.json").is_file()
    assert (job_dir / "collected").is_file()
    assert len(hub.calls_of("hub", "job", "download")) == 1


@needs_bash_and_uv
@pytest.mark.parametrize(
    ("failure_file_name", "keeps_job_id"),
    [
        pytest.param("fail_run_before_launch", False, id="before the Hub took it"),
        pytest.param("fail_run_after_launch", True, id="after the Hub took it"),
    ],
)
def test_a_failed_launch_keeps_the_job_folder_and_refuses_a_second_submit(
    hub: HubSetup, failure_file_name: str, keeps_job_id: bool
):
    job_dir = hub.work_dir / "hub-jobs" / ORACLE_JOB_NAME
    (hub.state_dir / failure_file_name).touch()

    failed_submit = hub.run("submit", "netlog", AGENT="oracle")

    assert failed_submit.returncode == 1
    assert (job_dir / "harbor.log").is_file()
    assert (job_dir / "hub_job_id").is_file() == keeps_job_id

    (hub.state_dir / failure_file_name).unlink()
    second_submit = hub.run("submit", "netlog", AGENT="oracle")

    assert second_submit.returncode == 1
    assert len(hub.launch_calls()) == 1


@needs_bash_and_uv
@pytest.mark.parametrize(
    ("state_file_name", "state_file_text"),
    [
        pytest.param(
            "trial_names.json", json.dumps(TRIAL_NAMES[:2]), id="short download"
        ),
        pytest.param("fail_download", "", id="failed download"),
        pytest.param(
            "unknown_agent_trial_names.json",
            json.dumps(TRIAL_NAMES[:1]),
            id="failed summary",
        ),
    ],
)
def test_collect_leaves_a_job_uncollected_when_trials_are_missing_or_unsummarized(
    hub: HubSetup, state_file_name: str, state_file_text: str
):
    job_dir = hub.work_dir / "hub-jobs" / ORACLE_JOB_NAME
    assert hub.run("submit", "netlog", AGENT="oracle").returncode == 0
    hub.set_hub_job_status("completed")
    (hub.state_dir / state_file_name).write_text(state_file_text)

    completed = hub.run("collect")

    assert completed.returncode == 1
    assert ORACLE_JOB_NAME in completed.stderr
    assert not (job_dir / "collected").exists()


@needs_bash_and_uv
def test_collect_counts_the_trials_with_problems_and_still_succeeds(hub: HubSetup):
    """The trials of `fake_harbor.py` have no network records, which a `netlog` run counts as incomplete."""
    assert hub.run("submit", "netlog", AGENT="oracle").returncode == 0
    hub.set_hub_job_status("completed")
    (hub.state_dir / "exception_trial_names.json").write_text(
        json.dumps(TRIAL_NAMES[:1])
    )

    completed = hub.run("collect")

    assert completed.returncode == 0, completed.stderr
    assert (
        "3 trials, 1 with an exception or an unreadable result.json, "
        "3 with incomplete network records"
    ) in completed.stdout


@needs_bash_and_uv
def test_collect_writes_the_allowlist_of_the_submit_into_each_run_json(hub: HubSetup):
    """`host_allowed` of `summarize.py` needs both options, which collect reads from the job folder."""
    hosts_file = hub.tmp_path / "pkg.txt"
    hosts_file.write_text("pypi.org\n")
    submitted = hub.run(
        "submit",
        "netlog",
        AGENT="oracle",
        AGENT_NETWORK="allowlist",
        AGENT_NETWORK_ALLOWED_HOSTS=str(hosts_file),
    )
    assert submitted.returncode == 0, submitted.stderr
    hub.set_hub_job_status("completed")

    completed = hub.run("collect")

    assert completed.returncode == 0, completed.stderr
    job_dir = hub.work_dir / "hub-jobs" / f"internet--tb-{TB_VERSION}--oracle--pkg"
    for trial_name in TRIAL_NAMES:
        run_json_path = job_dir / "harbor" / trial_name / "netlog-summary" / "run.json"
        run_options = json.loads(run_json_path.read_text())["run_options"]
        assert run_options["agent_network"] == "allowlist"
        assert run_options["agent_network_allowlist"] == "pypi.org"


@needs_bash_and_uv
def test_submit_refuses_when_the_hub_has_more_matching_jobs_than_one_page(
    hub: HubSetup,
):
    """The exact name may be on a page that `harbor hub job list --json` does not print."""
    job_list = {
        "items": [
            {"id": "id-0", "name": f"{ORACLE_JOB_NAME}-old", "state": "completed"}
        ],
        "next_cursor": "next-page",
        "total": 101,
    }
    (hub.state_dir / "job_list.json").write_text(json.dumps(job_list))

    completed = hub.run("submit", "netlog", AGENT="oracle")

    assert completed.returncode == 1
    assert "one page" in completed.stderr
    assert hub.launch_calls() == []


@needs_bash_and_uv
@pytest.mark.parametrize(
    ("arguments", "variables", "refused_option"),
    [
        pytest.param(
            ["netlog", "task-a"],
            {"REPETITIONS": "2"},
            "REPETITIONS",
            id="REPETITIONS without submit",
        ),
        pytest.param(
            ["netlog", "task-a"],
            {"MAX_CONCURRENT_TRIALS": "2"},
            "MAX_CONCURRENT_TRIALS",
            id="MAX_CONCURRENT_TRIALS without submit",
        ),
        pytest.param(
            ["netlog", "task-a"],
            {"EXCLUDE_TASKS": "x.txt"},
            "EXCLUDE_TASKS",
            id="EXCLUDE_TASKS without submit",
        ),
        pytest.param(
            ["submit", "netlog"],
            {"ENV_TYPE": "modal"},
            "ENV_TYPE",
            id="submit with another ENV_TYPE than hub",
        ),
        pytest.param(
            ["submit", "netlog"], {"LABEL": "note"}, "LABEL", id="submit with LABEL"
        ),
    ],
)
def test_run_tb_refuses_options_of_the_other_form(
    hub: HubSetup, arguments: list[str], variables: dict[str, str], refused_option: str
):
    completed = hub.run(*arguments, AGENT="oracle", **variables)

    assert completed.returncode == 1
    assert refused_option in completed.stderr
    assert hub.harbor_calls() == []
    assert not (hub.work_dir / "runs").exists()
    assert not (hub.work_dir / "hub-jobs").exists()
