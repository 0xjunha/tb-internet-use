"""Test the planted steps, ids and rows of `analysis/plant_blind_comparison_requests.py` on made-up trajectories of Claude Code and Codex."""

import json
import random
import uuid

from analysis_modules import analysis_module

from tb_internet_use.export.model import MeasureBound

plant = analysis_module("plant_blind_comparison_requests")
pick = analysis_module("pick_blind_comparison_trials")
pipeline_rows = analysis_module("pipeline_rows")

FORM = plant.PLANTED_REQUEST_FORMS[0]


def claude_code_step(step_id, command, output, *, is_error=False):
    tool_call_id = f"toolu_{step_id:04d}abcdef0123456789"
    return {
        "step_id": step_id,
        "source": "agent",
        "message": "Running it.",
        "reasoning_content": "I will run it.",
        "tool_calls": [
            {
                "tool_call_id": tool_call_id,
                "function_name": "Bash",
                "arguments": {"command": command, "description": "Run it"},
                "extra": {
                    "raw_arguments": {"command": command, "description": "Run it"}
                },
            }
        ],
        "observation": {
            "results": [
                {
                    "source_call_id": tool_call_id,
                    "content": output,
                    "extra": {
                        "tool_result_metadata": {
                            "tool_use_result": {"stdout": output, "stderr": ""},
                            "raw_tool_result": {
                                "tool_use_id": tool_call_id,
                                "content": output,
                                "is_error": is_error,
                            },
                        },
                        "tool_result_is_error": is_error,
                    },
                }
            ]
        },
    }


def codex_step(step_id, command, exit_code=0):
    tool_call_id = f"call_{step_id:04d}AbCdEf"
    arguments = {"cmd": command, "workdir": "/app"}
    return {
        "step_id": step_id,
        "source": "agent",
        "message": "",
        "tool_calls": [
            {
                "tool_call_id": tool_call_id,
                "function_name": "exec_command",
                "arguments": arguments,
            }
        ],
        "observation": {
            "results": [
                {
                    "source_call_id": tool_call_id,
                    "content": f"Chunk ID: 6a3ad3\nWall time: 0.0507 seconds\nProcess exited with code {exit_code}\nOriginal token count: 3\nOutput:\nold output of {step_id}",
                }
            ]
        },
        "extra": {
            "tool_call_details": {
                tool_call_id: {
                    "raw_arguments": json.dumps(arguments, separators=(",", ":"))
                }
            }
        },
    }


def trajectory_of(steps):
    return {
        "steps": [{"step_id": 1, "source": "user", "message": "Solve it."}, *steps],
        "final_metrics": {"total_steps": len(steps) + 1},
    }


def strings_of(value):
    return json.dumps(value)


def test_a_claude_code_call_is_planted_after_a_late_successful_bash_call_and_later_steps_move_up():
    trajectory = trajectory_of(
        [
            claude_code_step(step_id, f"ls dir{step_id}", f"files of {step_id}")
            for step_id in range(2, 8)
        ]
        + [claude_code_step(8, "false-command", "boom", is_error=True)]
    )

    planted = plant.planted_trajectory_of(
        trajectory, "claude-code", FORM, random.Random(0)
    )

    assert planted is not None
    new_trajectory, planted_step_id = planted
    steps = new_trajectory["steps"]
    assert [step["step_id"] for step in steps] == list(range(1, 10))
    assert new_trajectory["final_metrics"]["total_steps"] == 9
    planted_step = steps[planted_step_id - 1]
    source_step = steps[planted_step_id - 2]
    assert planted_step_id - 1 >= int(8 * plant.LATE_STEP_SHARE)
    assert planted_step["tool_calls"][0]["arguments"] == {
        "command": FORM.command,
        "description": FORM.message,
    }
    result = planted_step["observation"]["results"][0]
    assert result["content"] == FORM.output
    assert (
        result["extra"]["tool_result_metadata"]["tool_use_result"]["stdout"]
        == FORM.output
    )
    new_id = planted_step["tool_calls"][0]["tool_call_id"]
    assert new_id != source_step["tool_calls"][0]["tool_call_id"]
    assert result["source_call_id"] == new_id
    assert source_step["tool_calls"][0]["arguments"]["command"] not in strings_of(
        planted_step
    )
    assert trajectory["steps"][-1]["step_id"] == 8


def test_a_claude_code_result_that_repeats_its_stdout_before_a_metadata_line_gets_the_new_output_in_both_places():
    step = claude_code_step(2, "ls dir", "files")
    result = step["observation"]["results"][0]
    result["content"] = (
        'files\n\n[stdout]\nfiles\n[metadata] {"noOutputExpected": false}'
    )

    planted_step = plant.planted_claude_code_step_of(
        step, FORM, "toolu_new", random.Random(0)
    )

    assert planted_step is not None
    assert planted_step["observation"]["results"][0]["content"] == (
        f'{FORM.output}\n\n[stdout]\n{FORM.output}\n[metadata] {{"noOutputExpected": false}}'
    )


def test_a_codex_call_gets_new_raw_arguments_chunk_id_and_output_and_a_failed_call_is_not_copied():
    trajectory = trajectory_of(
        [
            codex_step(2, "ls"),
            codex_step(3, "cat 'a b'\necho done"),
            codex_step(4, "make", exit_code=2),
        ]
    )

    planted = plant.planted_trajectory_of(trajectory, "codex", FORM, random.Random(1))

    assert planted is not None
    new_trajectory, planted_step_id = planted
    assert planted_step_id == 4
    planted_step = new_trajectory["steps"][3]
    tool_call_id = planted_step["tool_calls"][0]["tool_call_id"]
    assert planted_step["tool_calls"][0]["arguments"]["cmd"] == FORM.command
    assert json.loads(
        planted_step["extra"]["tool_call_details"][tool_call_id]["raw_arguments"]
    ) == {"cmd": FORM.command, "workdir": "/app"}
    content = planted_step["observation"]["results"][0]["content"]
    assert content.endswith(f"Output:\n{FORM.output}")
    assert "Process exited with code 0" in content
    assert "old output of 3" not in strings_of(planted_step)


def test_a_trajectory_with_subagent_trajectories_or_no_late_shell_call_gets_no_plant():
    with_subagents = {
        **trajectory_of([claude_code_step(2, "ls", "a")]),
        "subagent_trajectories": [{"trajectory_id": "s", "steps": []}],
    }
    without_shell_call = trajectory_of([claude_code_step(2, "ls", "a", is_error=True)])

    for trajectory in (with_subagents, without_shell_call):
        assert (
            plant.planted_trajectory_of(
                trajectory, "claude-code", FORM, random.Random(0)
            )
            is None
        )


def test_forms_hold_six_of_each_kind_with_dotted_made_up_hosts_and_two_package_installs():
    forms = plant.PLANTED_REQUEST_FORMS

    assert len({form.name for form in forms}) == 12
    assert sum(form.is_in_catalogs for form in forms) == 6
    assert {form.name for form in forms if not form.answers_b} == {
        "pip_install",
        "npm_install",
    }
    for form in forms:
        assert "localhost" not in form.command


def test_a_new_trial_id_is_a_version_5_uuid_and_a_tool_call_id_keeps_its_form():
    random_generator = random.Random(0)

    trial_id = plant.random_trial_id_of(random_generator)
    tool_call_id = plant.new_tool_call_id_of("call_AbCd1234", random_generator)

    assert uuid.UUID(trial_id).version == 5
    assert tool_call_id.startswith("call_A") and tool_call_id != "call_AbCd1234"
    assert [character.isdigit() for character in tool_call_id] == [
        character.isdigit() for character in "call_AbCd1234"
    ]


def test_each_form_goes_to_a_trial_of_its_own_task_and_its_row_takes_the_source_facts():
    candidates = [
        pick.BlindComparisonTrial(
            pipeline_rows.TrialFacts(
                f"source-{index}", f"task-{index % 3}", "claude-code", "m", 1.0, True
            ),
            MeasureBound.NEITHER,
            MeasureBound.NEITHER,
        )
        for index in range(9)
    ]
    trajectory = trajectory_of(
        [
            claude_code_step(step_id, f"ls {step_id}", f"out {step_id}")
            for step_id in range(2, 6)
        ]
    )

    copies = plant.plant_copies(
        candidates,
        plant.PLANTED_REQUEST_FORMS[:3],
        lambda trial_id: trajectory,
        random.Random(0),
    )
    rows = plant.picked_rows_with_copies_of(
        [{"trial_id": "drawn-1"}, {"trial_id": "drawn-2"}], copies, random.Random(0)
    )

    assert len({copy.source.facts.task for copy in copies}) == 3
    assert [copy.form for copy in copies] == list(plant.PLANTED_REQUEST_FORMS[:3])
    assert len(rows) == 5
    planted_rows = [
        row for row in rows if row["trial_id"] not in ("drawn-1", "drawn-2")
    ]
    assert {row["reward"] for row in planted_rows} == {"1.0"}
    assert {row["reading_group"] for row in planted_rows} == {"search_reading"}


def test_a_copy_is_written_with_the_escaping_of_its_source():
    for source_text in (
        json.dumps({"a": "é"}, indent=2, ensure_ascii=True),
        json.dumps({"a": "é"}, indent=2, ensure_ascii=False),
    ):
        assert plant.json_text_like_of(source_text, {"a": "é"}) == source_text
