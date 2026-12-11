"""Stand in for the `harbor` command in tests of `netlog/run_tb.sh`, answering the Hub commands it calls from files of a state folder.

    python3 tests/netlog/fake_harbor.py <harbor arguments>...

The folder is `FAKE_HARBOR_STATE`. Each call is appended to `calls.jsonl`, and a launch also records the task copies it was given, since `run_tb.sh` removes them once the job is launched.

| Command | Answer |
|---|---|
| `run ... --launch` | The line `Launched job <id> (<job name>)`, with an id made from the job name |
| `hub job list ... --json` | `job_list.json`, or a page without jobs |
| `hub job status --json <id>` | `job_status.json` |
| `hub job download <id> -o <dir>` | A job folder `<dir>/<job name>/` with one trial folder per name in `trial_names.json` |

Files of the state folder make a command fail on request.

| File | Effect |
|---|---|
| `fail_run_before_launch` | `run` exits with 1 without a launched job |
| `fail_run_after_launch` | `run` prints the launched job, then exits with 1 |
| `fail_download` | `hub job download` exits with 1 and writes nothing |
| `exception_trial_names.json` | These trials have an exception in `result.json` |
| `unknown_agent_trial_names.json` | These trials name an agent that `summarize.py` does not know, so it fails |
"""

import json
import os
import sys
import tomllib
import uuid
from pathlib import Path
from typing import Any

# The page of `harbor hub job list --json` when no job matches.
EMPTY_JOB_LIST = {"items": [], "next_cursor": None, "total": 0}


def main() -> None:
    """Record the call and answer it as the table of the module docstring says."""
    state_dir = Path(os.environ["FAKE_HARBOR_STATE"])
    arguments = sys.argv[1:]
    call: dict[str, Any] = {"arguments": arguments}
    if arguments[:1] == ["run"]:
        call["task_copies"] = task_copies_of(Path(option_value(arguments, "-p")))
    with (state_dir / "calls.jsonl").open("a") as calls_file:
        calls_file.write(json.dumps(call) + "\n")

    if arguments[:1] == ["run"]:
        if (state_dir / "fail_run_before_launch").exists():
            sys.exit("Hosted submit failed")
        job_name = option_value(arguments, "--job-name")
        job_id = str(uuid.uuid5(uuid.NAMESPACE_URL, job_name))
        (state_dir / f"job-name-{job_id}").write_text(job_name)
        print(f"Launched job {job_id} ({job_name})")
        if (state_dir / "fail_run_after_launch").exists():
            sys.exit("sharing failed")
    elif arguments[:3] == ["hub", "job", "list"]:
        job_list_path = state_dir / "job_list.json"
        print(
            job_list_path.read_text()
            if job_list_path.exists()
            else json.dumps(EMPTY_JOB_LIST)
        )
    elif arguments[:3] == ["hub", "job", "status"]:
        print((state_dir / "job_status.json").read_text())
    elif arguments[:3] == ["hub", "job", "download"]:
        if (state_dir / "fail_download").exists():
            sys.exit("Error: RuntimeError: download failed")
        job_id = arguments[3]
        job_name = (state_dir / f"job-name-{job_id}").read_text()
        write_job_folder(
            Path(option_value(arguments, "-o")) / job_name,
            json.loads((state_dir / "trial_names.json").read_text()),
            exception_trial_names=names_in(state_dir / "exception_trial_names.json"),
            unknown_agent_trial_names=names_in(
                state_dir / "unknown_agent_trial_names.json"
            ),
        )
    else:
        sys.exit(f"fake harbor: no answer for {arguments}")


def option_value(arguments: list[str], option: str) -> str:
    return arguments[arguments.index(option) + 1]


def names_in(path: Path) -> list[str]:
    return json.loads(path.read_text()) if path.exists() else []


def task_copies_of(path: Path) -> dict[str, dict[str, Any]]:
    """Give, for the task copy at the path or each one in the folder at the path, its agent time limit and whether it holds a compose file."""
    task_dirs = [path] if (path / "task.toml").exists() else sorted(path.iterdir())
    return {
        task_dir.name: {
            "agent_timeout_sec": tomllib.loads((task_dir / "task.toml").read_text())[
                "agent"
            ]["timeout_sec"],
            "has_compose_file": (
                task_dir / "environment" / "docker-compose.yaml"
            ).exists(),
        }
        for task_dir in task_dirs
    }


def write_job_folder(
    job_dir: Path,
    trial_names: list[str],
    *,
    exception_trial_names: list[str],
    unknown_agent_trial_names: list[str],
) -> None:
    """Write a job folder as `harbor hub job download` lays it out, with a trial of `oracle` per name."""
    job_dir.mkdir(parents=True)
    (job_dir / "result.json").write_text("{}")
    for trial_name in trial_names:
        trial_dir = job_dir / trial_name
        trial_dir.mkdir()
        task_name = "terminal-bench/" + trial_name.split("-tmp-")[0]
        agent_name = (
            "no-such-agent" if trial_name in unknown_agent_trial_names else "oracle"
        )
        exception_info = (
            {"exception_type": "AgentTimeoutError"}
            if trial_name in exception_trial_names
            else None
        )
        (trial_dir / "config.json").write_text(
            json.dumps({"agent": {"name": agent_name}})
        )
        (trial_dir / "result.json").write_text(
            json.dumps(
                {
                    "task_name": task_name,
                    "trial_name": trial_name,
                    "agent_info": {"name": agent_name},
                    "exception_info": exception_info,
                }
            )
        )


if __name__ == "__main__":
    main()
