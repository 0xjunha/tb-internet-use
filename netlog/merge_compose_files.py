"""Merge a task's own Compose file with the recorder's compose files into one file, for runners that take no extra compose files.

    python3 netlog/merge_compose_files.py <output> <compose file> [<compose file> ...]

Harbor Hub refuses `--extra-docker-compose`, but it merges a task's own `environment/docker-compose.yaml` at the place of the extra compose files. `run_tb.sh` therefore writes the recorder into that file of its task copy, together with what the task's own file held, e.g. the sidecar services of a task and a `depends_on` of its `main`. Mappings merge key by key and lists are appended. Appending is right for the keys that the recorder sets on `main`, e.g. `volumes`, while Compose itself replaces `command`, `entrypoint` and `healthcheck.test`. PyYAML reads YAML 1.1, so an unquoted `no`, `on` or `22:22` in a task's file would be written back as a boolean or a number. None of the 11 Terminal-Bench tasks that have their own file has one.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml


def main() -> None:
    """Merge the compose files of the command line in their order and write the result to the output file."""
    parser = argparse.ArgumentParser(
        description="Merge Compose files in their order into one file."
    )
    parser.add_argument("output", type=Path)
    parser.add_argument("compose_files", type=Path, nargs="+")
    arguments = parser.parse_args()
    try:
        compose_configs = [
            yaml.safe_load(compose_file.read_text(encoding="utf-8"))
            for compose_file in arguments.compose_files
        ]
        for compose_file, compose_config in zip(
            arguments.compose_files, compose_configs, strict=True
        ):
            if not isinstance(compose_config, dict):
                sys.exit(
                    f"merge_compose_files.py: {compose_file} is not a mapping of keys"
                )
        merged_config = merge_compose_configs(compose_configs)
    except (OSError, ValueError, yaml.YAMLError) as error:
        sys.exit(f"merge_compose_files.py: {error}")
    arguments.output.write_text(
        yaml.safe_dump(merged_config, sort_keys=False), encoding="utf-8"
    )


def merge_compose_configs(
    compose_configs: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Merge Compose configs in their order, mappings key by key and lists by appending the items of a later config.

    Two different values at the same key that are not both mappings or both lists raise a `ValueError` that names the key, e.g. `services.netlog.network_mode`, since one file would silently replace the value of the other. So does a `depends_on` written as a list of names in one file and as a mapping in another.
    """
    merged_config: dict[str, Any] = {}
    for compose_config in compose_configs:
        merged_config = merge_compose_values(merged_config, compose_config, "")
    return merged_config


def merge_compose_values(earlier_value: Any, later_value: Any, key_path: str) -> Any:
    """Merge the values of one key of two Compose configs, keeping the keys of mappings and the items of lists of both.

    `key_path` is the dotted path of the key, e.g. `services.main.volumes`, for the error of a conflict.
    """
    if isinstance(earlier_value, dict) and isinstance(later_value, dict):
        merged_mapping = dict(earlier_value)
        for key, value in later_value.items():
            merged_mapping[key] = (
                merge_compose_values(
                    earlier_value[key], value, f"{key_path}.{key}" if key_path else key
                )
                if key in earlier_value
                else value
            )
        return merged_mapping
    if isinstance(earlier_value, list) and isinstance(later_value, list):
        return [*earlier_value, *later_value]
    if earlier_value == later_value:
        return earlier_value
    raise ValueError(
        f"the compose files set {key_path} to different values, {earlier_value!r} and {later_value!r}"
    )


if __name__ == "__main__":
    main()
