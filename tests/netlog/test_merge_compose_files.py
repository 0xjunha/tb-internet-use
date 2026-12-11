"""Test `netlog/merge_compose_files.py`, which merges a task's own Compose file with the recorder's into the one file that `run_tb.sh` writes into a task copy for Harbor Hub."""

import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from netlog_modules import NETLOG_DIR, netlog_module

merge_compose_configs = netlog_module("merge_compose_files").merge_compose_configs

RECORDER_CONFIG = {
    "services": {
        "connlog-init": {"build": {"context": "/harbor/environment/_netlog"}},
        "main": {
            "depends_on": {
                "connlog-init": {"condition": "service_completed_successfully"}
            },
            "volumes": ["connlog-run:/run/connlog"],
        },
    },
    "volumes": {"connlog-run": {}},
}


def run_command_line(*arguments: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-I",
            str(NETLOG_DIR / "merge_compose_files.py"),
            *map(str, arguments),
        ],
        check=False,
        capture_output=True,
        text=True,
    )


def test_without_a_task_file_the_recorder_config_stays_as_it_is():
    assert merge_compose_configs([RECORDER_CONFIG]) == RECORDER_CONFIG


def test_services_of_both_files_are_kept():
    task_config = {"services": {"db": {"image": "example-db"}}}

    merged_config = merge_compose_configs([task_config, RECORDER_CONFIG])

    assert list(merged_config["services"]) == ["db", "connlog-init", "main"]
    assert merged_config["services"]["db"] == {"image": "example-db"}


def test_main_of_the_task_keeps_its_dependencies_and_volumes_beside_the_recorder():
    task_config = {
        "services": {
            "main": {
                "depends_on": {"db": {"condition": "service_healthy"}},
                "volumes": ["data:/data"],
            }
        }
    }

    main = merge_compose_configs([task_config, RECORDER_CONFIG])["services"]["main"]

    assert main == {
        "depends_on": {
            "db": {"condition": "service_healthy"},
            "connlog-init": {"condition": "service_completed_successfully"},
        },
        "volumes": ["data:/data", "connlog-run:/run/connlog"],
    }


def test_equal_scalars_at_the_same_key_are_no_conflict():
    """Two files may give `main` the same dependency with the same condition."""
    config = {
        "services": {"main": {"depends_on": {"db": {"condition": "service_healthy"}}}}
    }

    assert merge_compose_configs([config, config]) == config


def test_different_scalars_at_the_same_key_fail_with_the_key():
    task_config = {"services": {"netlog": {"network_mode": "host"}}}
    recorder_config = {"services": {"netlog": {"network_mode": "service:main"}}}

    with pytest.raises(ValueError, match=r"services\.netlog\.network_mode"):
        merge_compose_configs([task_config, recorder_config])


def test_a_list_against_a_mapping_at_the_same_key_fails_with_the_key():
    """A `depends_on` list of names in a task's file does not merge with the mapping of the recorder."""
    task_config = {"services": {"main": {"depends_on": ["db"]}}}

    with pytest.raises(ValueError, match=r"services\.main\.depends_on"):
        merge_compose_configs([task_config, RECORDER_CONFIG])


def test_the_command_line_writes_the_merge_of_its_files(tmp_path: Path):
    task_file = tmp_path / "docker-compose.yaml"
    task_file.write_text("services:\n  main:\n    volumes:\n      - data:/data\n")
    recorder_file = tmp_path / "recorder.yaml"
    recorder_file.write_text(yaml.safe_dump(RECORDER_CONFIG))

    completed = run_command_line(task_file, task_file, recorder_file)

    assert completed.returncode == 0, completed.stderr
    merged_main = yaml.safe_load(task_file.read_text())["services"]["main"]
    assert merged_main["volumes"] == ["data:/data", "connlog-run:/run/connlog"]
    assert (
        merged_main["depends_on"] == RECORDER_CONFIG["services"]["main"]["depends_on"]
    )


def test_the_command_line_fails_on_a_file_that_is_not_a_mapping(tmp_path: Path):
    list_file = tmp_path / "list.yaml"
    list_file.write_text("- main\n")
    output_file = tmp_path / "merged.yaml"

    completed = run_command_line(output_file, list_file)

    assert completed.returncode != 0
    assert "not a mapping" in completed.stderr
    assert not output_file.exists()
