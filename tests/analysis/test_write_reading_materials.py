"""Test the trajectory dump of `analysis/write_reading_materials.py` on made-up trajectories with images, a subagent step, a long result and a subagent trajectory, the base64 data that the dump and a copied trajectory leave out, and its options that write no request rows and keep long results whole."""

import json
import sys

import pytest
from analysis_modules import analysis_module

write_reading_materials = analysis_module("write_reading_materials")
HEAD = write_reading_materials.OBSERVATION_HEAD_CHARACTERS
TAIL = write_reading_materials.OBSERVATION_TAIL_CHARACTERS


def made_up_step(step_id: int, **fields):
    return {"step_id": step_id, "source": "agent", **fields}


def bash_step(step_id: int, command: str, content: object, **fields):
    return made_up_step(
        step_id,
        tool_calls=[
            {
                "tool_call_id": f"call-{step_id}",
                "function_name": "Bash",
                "arguments": {"command": command, "timeout": 60},
            }
        ],
        observation={
            "results": [{"source_call_id": f"call-{step_id}", "content": content}]
        },
        **fields,
    )


def test_a_step_shows_its_message_reasoning_call_arguments_and_result_with_its_sidechain_flag():
    trajectory = {
        "steps": [
            made_up_step(
                1,
                source="user",
                message="Solve the task.",
                extra={"is_sidechain": False},
            ),
            bash_step(
                2,
                "ls\npwd",
                "a.txt",
                message="Look around.",
                reasoning_content="First list files.",
                extra={"is_sidechain": True},
            ),
        ]
    }

    dump = write_reading_materials.trajectory_dump_text_of(trajectory)

    assert dump == (
        "[[[ step_id 1 | source user | is_sidechain false ]]]\n"
        "[[ message ]]\nSolve the task.\n\n"
        "[[[ step_id 2 | source agent | is_sidechain true ]]]\n"
        "[[ message ]]\nLook around.\n"
        "[[ reasoning ]]\nFirst list files.\n"
        "[[ tool call 0: Bash | tool_call_id call-2 ]]\ncommand: ls\npwd\ntimeout: 60\n"
        "[[ observation result 0 | for tool_call_id call-2 ]]\na.txt\n"
    )


# Made-up base64 data of a PNG and of a PDF, each 400 characters long.
PNG_DATA = "iVBORw0K" * 50
PDF_DATA = "JVBERi0x" * 50
LEFT_OUT = "[base64 data of 400 characters left out]"


def test_a_content_list_keeps_its_text_and_marks_an_image_part():
    image_part = {"type": "image", "source": {"type": "base64", "data": PNG_DATA}}
    trajectory = {
        "steps": [bash_step(1, "view", [{"type": "text", "text": "plot:"}, image_part])]
    }

    dump = write_reading_materials.trajectory_dump_text_of(trajectory)

    assert "plot:\n[image part left out]" in dump


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # A data URI in the parts that Codex writes into a result.
        (
            f"[{{'type': 'input_image', 'image_url': 'data:image/png;base64,{PNG_DATA}', 'detail': 'high'}}]",
            f"[{{'type': 'input_image', 'image_url': 'data:image/png;base64,{LEFT_OUT}', 'detail': 'high'}}]",
        ),
        # An image part and the file of its metadata as Claude Code writes them into a result.
        (
            f'{{"type": "image", "source": {{"type": "base64", "data": "{PNG_DATA}", "media_type": "image/png"}}}}\n\n[metadata] {{"type": "image", "file": {{"base64": "{PNG_DATA}", "type": "image/png", "originalSize": 300}}}}',
            f'{{"type": "image", "source": {{"type": "base64", "data": "{LEFT_OUT}", "media_type": "image/png"}}}}\n\n[metadata] {{"type": "image", "file": {{"base64": "{LEFT_OUT}", "type": "image/png", "originalSize": 300}}}}',
        ),
        # A document part, whose source names its media type before its data, and a file with a path before its data.
        (
            f'{{"type": "document", "source": {{"type": "base64", "media_type": "application/pdf", "data": "{PDF_DATA}"}}}}\n\n[metadata] {{"type": "pdf", "file": {{"filePath": "/app/a.pdf", "base64": "{PDF_DATA}", "originalSize": 300}}}}',
            f'{{"type": "document", "source": {{"type": "base64", "media_type": "application/pdf", "data": "{LEFT_OUT}"}}}}\n\n[metadata] {{"type": "pdf", "file": {{"filePath": "/app/a.pdf", "base64": "{LEFT_OUT}", "originalSize": 300}}}}',
        ),
        # Base64 letters without such a start are output text, e.g. a hex dump, and so is a `base64` key outside a `file` object.
        (f"tail hex: {PNG_DATA}", f"tail hex: {PNG_DATA}"),
        (f'{{"base64": "{PNG_DATA}"}}', f'{{"base64": "{PNG_DATA}"}}'),
    ],
)
def test_base64_data_of_a_file_is_left_out_of_a_text(text, expected):
    assert write_reading_materials.text_without_base64_data_of(text) == expected


def test_base64_data_fields_are_left_out_and_every_other_value_key_and_order_kept():
    image_part = {"type": "image", "source": {"type": "base64", "data": PNG_DATA}}
    step = bash_step(3, "view a.png", [image_part])
    step["observation"]["results"][0]["extra"] = {
        "tool_result_metadata": {
            "tool_use_result": {
                "type": "image",
                "file": {"base64": PNG_DATA, "originalSize": 300},
            },
            "raw_tool_result": {"content": [image_part]},
        }
    }
    trajectory = {"session_id": "s", "steps": [made_up_step(1, message="go"), step]}

    without_data = write_reading_materials.trajectory_without_base64_data_of(trajectory)

    left_out_part = {"type": "image", "source": {"type": "base64", "data": LEFT_OUT}}
    expected_step = bash_step(3, "view a.png", [left_out_part])
    expected_step["observation"]["results"][0]["extra"] = {
        "tool_result_metadata": {
            "tool_use_result": {
                "type": "image",
                "file": {"base64": LEFT_OUT, "originalSize": 300},
            },
            "raw_tool_result": {"content": [left_out_part]},
        }
    }
    assert json.dumps(without_data) == json.dumps(
        {"session_id": "s", "steps": [made_up_step(1, message="go"), expected_step]}
    )
    assert PNG_DATA in json.dumps(trajectory)


def test_a_long_result_keeps_its_start_and_end_around_a_marker_and_a_long_message_is_kept():
    long_text = "a" * HEAD + "x" * 10 + "z" * TAIL
    trajectory = {"steps": [bash_step(7, "cat big", long_text, message=long_text)]}

    dump = write_reading_materials.trajectory_dump_text_of(trajectory)

    result = dump.split("[[ observation result 0 | for tool_call_id call-7 ]]\n")[1]
    assert result == (
        "a" * HEAD
        + "\n[[ CUT here, 10 characters of this result left out, the whole result is in step_id 7 of trajectory.json ]]\n"
        + "z" * TAIL
        + "\n"
    )
    assert long_text in dump


def test_a_long_result_is_kept_whole_when_long_observations_are_not_cut():
    long_text = "a" * HEAD + "x" * 10 + "z" * TAIL
    trajectory = {"steps": [bash_step(7, "cat big", long_text)]}

    dump = write_reading_materials.trajectory_dump_text_of(
        trajectory, cuts_long_observations=False
    )

    assert long_text in dump
    assert "CUT here" not in dump


def test_without_requests_csv_the_materials_read_no_pipeline_run_and_write_no_request_rows(
    tmp_path, monkeypatch
):
    raw_dir = tmp_path / "raw"
    (raw_dir / "trial-1").mkdir(parents=True)
    (raw_dir / "trial-1" / "trajectory.json").write_text(
        json.dumps({"steps": [bash_step(1, "ls", "a" * (HEAD + TAIL + 1))]})
    )
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "picked_trials.csv").write_text("trial_id,task\ntrial-1,task-a\n")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "write_reading_materials.py",
            str(tmp_path / "no_such_run"),
            str(raw_dir),
            str(out_dir),
            "--without-requests-csv",
            "--whole-observations",
        ],
    )

    write_reading_materials.main()

    trial_out_dir = out_dir / "trials" / "trial-1"
    assert sorted(path.name for path in trial_out_dir.iterdir()) == [
        "trajectory.json",
        "trajectory_dump.txt",
    ]
    assert (
        "a" * (HEAD + TAIL + 1) in (trial_out_dir / "trajectory_dump.txt").read_text()
    )


def test_a_trial_missing_from_the_raw_folder_comes_from_a_further_folder_and_is_copied_not_linked(
    tmp_path, monkeypatch
):
    raw_dir = tmp_path / "raw"
    more_dir = tmp_path / "more"
    for folder, trial_id in ((raw_dir, "trial-1"), (more_dir, "trial-2")):
        (folder / trial_id).mkdir(parents=True)
        (folder / trial_id / "trajectory.json").write_text(
            json.dumps({"steps": [bash_step(1, f"echo {trial_id}", "x")]})
        )
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    (out_dir / "picked_trials.csv").write_text(
        "trial_id,task\ntrial-1,task-a\ntrial-2,task-a\n"
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "write_reading_materials.py",
            str(tmp_path / "no_such_run"),
            str(raw_dir),
            str(out_dir),
            "--without-requests-csv",
            "--more-raw-trials-dirs",
            str(more_dir),
            "--copy-trajectories",
        ],
    )

    write_reading_materials.main()

    for trial_id in ("trial-1", "trial-2"):
        trajectory_path = out_dir / "trials" / trial_id / "trajectory.json"
        assert not trajectory_path.is_symlink()
        assert f"echo {trial_id}" in trajectory_path.read_text()


def test_the_copied_trajectory_and_the_dump_leave_out_base64_data_and_a_linked_trajectory_keeps_it(
    tmp_path, monkeypatch
):
    image_text = f'{{"type": "image", "source": {{"type": "base64", "data": "{PNG_DATA}", "media_type": "image/png"}}}}'
    raw_trajectory = {
        "steps": [made_up_step(1, message="go"), bash_step(2, "view", image_text)]
    }
    raw_dir = tmp_path / "raw"
    (raw_dir / "trial-1").mkdir(parents=True)
    (raw_dir / "trial-1" / "trajectory.json").write_text(json.dumps(raw_trajectory))
    for out_name, copy_options in (("copied", ["--copy-trajectories"]), ("linked", [])):
        out_dir = tmp_path / out_name
        out_dir.mkdir()
        (out_dir / "picked_trials.csv").write_text("trial_id,task\ntrial-1,task-a\n")
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "write_reading_materials.py",
                str(tmp_path / "no_such_run"),
                str(raw_dir),
                str(out_dir),
                "--without-requests-csv",
                *copy_options,
            ],
        )
        write_reading_materials.main()

    copied_dir = tmp_path / "copied" / "trials" / "trial-1"
    copied = json.loads((copied_dir / "trajectory.json").read_text())
    assert copied["steps"][0] == raw_trajectory["steps"][0]
    assert copied["steps"][1]["observation"]["results"][0][
        "content"
    ] == image_text.replace(PNG_DATA, LEFT_OUT)
    assert copied["steps"][1]["step_id"] == 2
    assert PNG_DATA not in (copied_dir / "trajectory_dump.txt").read_text()
    assert LEFT_OUT in (copied_dir / "trajectory_dump.txt").read_text()
    linked_path = tmp_path / "linked" / "trials" / "trial-1" / "trajectory.json"
    assert linked_path.is_symlink()
    assert json.loads(linked_path.read_text()) == raw_trajectory


def test_a_result_of_head_and_tail_length_is_kept_whole():
    text = "a" * (HEAD + TAIL)

    assert write_reading_materials.cut_text_of(text, 1) == text


def test_the_prompt_gives_the_numbers_of_the_cut():
    reading_prompt = analysis_module("reading_prompt")

    assert (
        f"An observation longer than {HEAD + TAIL:,} characters keeps its first {HEAD:,} and its last {TAIL:,} characters"
        in reading_prompt.COMMON_PART
    )


def test_a_result_that_is_a_json_object_of_plain_values_keeps_the_lines_of_its_output():
    content = '{"returncode": 1, "output": "line 1\\nline 2"}'
    nested = '{"output": {"text": "a"}}'
    trajectory = {"steps": [bash_step(1, "run", content), bash_step(2, "run", nested)]}

    dump = write_reading_materials.trajectory_dump_text_of(trajectory)

    assert "returncode: 1\noutput: line 1\nline 2\n" in dump
    assert nested in dump


def test_steps_of_a_subagent_trajectory_follow_those_of_the_agent_under_a_heading():
    trajectory = {
        "steps": [made_up_step(1, message="main")],
        "subagent_trajectories": [
            {"trajectory_id": "sub-1", "steps": [made_up_step(1, message="sub")]}
        ],
    }

    dump = write_reading_materials.trajectory_dump_text_of(trajectory)

    assert (
        dump.index("main")
        < dump.index("[[[ subagent trajectory sub-1,")
        < dump.index("sub\n")
    )
    assert dump.count("[[[ step_id 1 |") == 2


def test_the_prompt_names_the_heading_that_the_dump_writes_before_a_subagent_trajectory():
    reading_prompt = analysis_module("reading_prompt")
    trajectory_steps = analysis_module("trajectory_steps")
    trajectory = {
        "steps": [made_up_step(1), made_up_step(2)],
        "subagent_trajectories": [
            {"trajectory_id": "sub-1", "steps": [made_up_step(1), made_up_step(7)]}
        ],
    }

    dump = write_reading_materials.trajectory_dump_text_of(trajectory)

    assert (
        "Steps under a `[[[ subagent trajectory` line"
        in reading_prompt.SUBAGENT_STEPS_SENTENCE
    )
    assert "\n[[[ subagent trajectory sub-1," in dump
    assert trajectory_steps.main_step_ids_of(
        trajectory_steps.trajectory_steps_of(trajectory)
    ) == {1, 2}


def test_a_long_tool_call_id_is_shortened_in_both_headings():
    long_id = "c" * 40 + "d" * 5000
    step = bash_step(1, "ls", "a.txt")
    step["tool_calls"][0]["tool_call_id"] = long_id
    step["observation"]["results"][0]["source_call_id"] = long_id

    dump = write_reading_materials.trajectory_dump_text_of({"steps": [step]})

    assert "dd" not in dump
    assert dump.count("c" * 40 + "... (5000 more characters)") == 2


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        # The output once, without the default metadata.
        (
            'a\nb\n\n[stdout]\na\nb\n[metadata] {"noOutputExpected": false}',
            "[stdout]\na\nb",
        ),
        # A stderr section and other metadata stay, and stdout keeps its leading spaces.
        (
            '  x\nwarn\n\n[stdout]\n  x\n[stderr]\nwarn\n[metadata] {"returnCodeInterpretation": "Files differ"}',
            '[stdout]\n  x\n[stderr]\nwarn\n[metadata] {"returnCodeInterpretation": "Files differ"}',
        ),
        # Only stderr, and an empty stderr section left out.
        ("oops\n\n[stderr]\noops", "[stderr]\noops"),
        ("done\n\n[stdout]\ndone\n[stderr]\n", "[stdout]\ndone"),
        # A first copy that differs from the sections, e.g. a preview, keeps the whole text.
        (
            "Preview\nab\n\n[stdout]\nabcdef\n[metadata] {}",
            "Preview\nab\n\n[stdout]\nabcdef\n[metadata] {}",
        ),
        ("no sections here", "no sections here"),
    ],
)
def test_output_that_a_result_repeats_is_printed_once(content, expected):
    assert write_reading_materials.observation_text_of(content) == expected
