"""Test the prompt, the schema and the readings of `analysis/blind_comparison_prompt.py` on made-up trial folders."""

import json
import sys
from pathlib import Path

import pytest
from analysis_modules import analysis_module

blind_comparison_prompt = analysis_module("blind_comparison_prompt")
reading_prompt = analysis_module("reading_prompt")
write_reading_materials = analysis_module("write_reading_materials")
write_reading_workflow = analysis_module("write_reading_workflow")

PICKED_TRIALS = (
    "trial_id,task,harness,model,reward,reading_group\n"
    "trial-1,task-a,codex,model-a,1.0,search_reading\n"
    "trial-2,task-b,muse-code,,,search_reading\n"
)


def made_up_values(**fields):
    return blind_comparison_prompt.BlindReadingValues(
        **{
            "task": "task-a",
            "harness": "codex",
            "model": "",
            "reward": "",
            "trial_out_dir": Path("/data/trials/trial-1"),
            "work_dir": Path("/data/trials/trial-1/work_0"),
            **fields,
        }
    )


def write_trial_folders(out_dir: Path, dumps: dict[str, str]) -> None:
    (out_dir / "picked_trials.csv").write_text(PICKED_TRIALS)
    for trial_id, dump_text in dumps.items():
        (out_dir / "trials" / trial_id).mkdir(parents=True)
        (out_dir / "trials" / trial_id / "trajectory_dump.txt").write_text(dump_text)


def test_the_prompt_fills_every_placeholder_and_lists_every_search_term():
    prompt = blind_comparison_prompt.blind_reading_prompt_of(made_up_values())

    assert reading_prompt.PLACEHOLDER.search(prompt) is None
    assert "Your trial folder is /data/trials/trial-1." in prompt
    assert "your work folder /data/trials/trial-1/work_0" in prompt
    assert "model not recorded, reward none" in prompt
    for _, terms in blind_comparison_prompt.SEARCH_TERMS_BY_KIND:
        for term in terms:
            assert f"`{term}`" in prompt, term


def test_only_a_trial_with_subagent_trajectories_gets_the_sentence_on_their_step_ids():
    without = blind_comparison_prompt.blind_reading_prompt_of(made_up_values())
    with_subagents = blind_comparison_prompt.blind_reading_prompt_of(
        made_up_values(has_subagent_trajectories=True)
    )

    assert reading_prompt.SUBAGENT_STEPS_SENTENCE not in without
    assert reading_prompt.SUBAGENT_STEPS_SENTENCE in with_subagents


def test_the_schema_requires_every_key_that_the_prompt_names_and_allows_no_other():
    schema = blind_comparison_prompt.blind_report_schema_of()
    prompt = blind_comparison_prompt.blind_reading_prompt_of(made_up_values())
    answer_schema = schema["properties"]["question_a"]

    assert schema["required"] == list(schema["properties"])
    assert schema["additionalProperties"] is False
    assert schema["properties"]["question_b"] == answer_schema
    assert answer_schema["required"] == list(answer_schema["properties"])
    for key in [*schema["properties"], *answer_schema["properties"]]:
        assert f"`{key}`" in prompt or f"{key}:" in prompt, key
    for reason in answer_schema["properties"]["cannot_tell_reason"]["enum"]:
        assert reason in prompt, reason


def test_a_trial_folder_with_request_rows_or_a_cut_dump_stops_the_prompts(tmp_path):
    cut_dump = write_reading_materials.cut_text_of("a" * 10_000, 3)
    for trial_id, files in (
        ("with-requests", {"requests.csv": "", "trajectory_dump.txt": "x"}),
        ("with-cut", {"trajectory_dump.txt": cut_dump}),
    ):
        trial_out_dir = tmp_path / trial_id
        trial_out_dir.mkdir()
        for name, text in files.items():
            (trial_out_dir / name).write_text(text)

        with pytest.raises(SystemExit):
            blind_comparison_prompt.blind_dump_text_of(trial_out_dir)


def test_each_trial_gets_two_readings_that_the_workflow_writer_takes_with_one_schema(
    tmp_path, monkeypatch
):
    write_trial_folders(
        tmp_path,
        {
            "trial-1": "[[[ step_id 1 | source user | is_sidechain false ]]]\n",
            "trial-2": f"{write_reading_materials.SUBAGENT_TRAJECTORY_HEADING} sub-1, whose ]]]\n",
        },
    )
    monkeypatch.setattr(sys, "argv", ["blind_comparison_prompt.py", str(tmp_path)])

    blind_comparison_prompt.main()

    readings = json.loads((tmp_path / "readings.json").read_text())
    assert [(r["trial_id"], r["reader_index"]) for r in readings] == [
        ("trial-1", 0),
        ("trial-1", 1),
        ("trial-2", 0),
        ("trial-2", 1),
    ]
    assert readings[0]["label"] == "task-a search_reading trial-1 reader 0"
    workflow_text = write_reading_workflow.reading_workflow_text_of(
        readings, tmp_path.resolve()
    )
    assert workflow_text.count('"search_reading": {') == 1
    for reading in readings:
        prompt_path = write_reading_workflow.prompt_path_of(tmp_path.resolve(), reading)
        assert prompt_path.read_text() == reading["prompt"]
    assert reading_prompt.SUBAGENT_STEPS_SENTENCE in readings[2]["prompt"]
    assert reading_prompt.SUBAGENT_STEPS_SENTENCE not in readings[0]["prompt"]


def test_the_whole_reading_prompt_keeps_every_definition_and_answer_and_drops_the_search_terms():
    search = blind_comparison_prompt.blind_reading_prompt_of(made_up_values())
    whole = blind_comparison_prompt.blind_reading_prompt_of(
        made_up_values(
            reading_group=blind_comparison_prompt.BlindComparisonReadingGroup.WHOLE_READING
        )
    )

    for section in ("SAFETY.", "QUESTIONS.", "DEFINITIONS.", "ANSWERS."):
        start = search.index(section)
        end = search.index("\n\n", start)
        if section == "ANSWERS.":
            end = search.index("HOW TO READ.")
        expected = search[start:end].replace(
            "your searches found no such request. It means not found, so search with care",
            "your reading found no such request. It means not found, so read with care",
        )
        assert expected in whole, section
    assert "`curl`, `wget`" not in whole
    assert "<" not in whole.replace("<<", "")


def test_the_whole_reading_schema_holds_the_lists_and_read_every_step_and_its_keys_are_in_its_prompt():
    WholeReading = blind_comparison_prompt.BlindComparisonReadingGroup.WHOLE_READING
    schema = blind_comparison_prompt.blind_report_schema_of(WholeReading)
    prompt = blind_comparison_prompt.blind_reading_prompt_of(
        made_up_values(reading_group=WholeReading)
    )

    assert schema["required"] == list(schema["properties"])
    assert "searched_to_end" not in schema["properties"]
    call_schema = schema["properties"]["network_capable_calls"]["items"]
    for key in [*schema["properties"], *call_schema["properties"]]:
        assert f"`{key}`" in prompt or f"{key}:" in prompt, key
    assert (
        blind_comparison_prompt.has_read_to_end_of({"read_every_step": False}) is False
    )
    assert blind_comparison_prompt.has_read_to_end_of({"searched_to_end": True}) is True


def test_reader_0_of_a_whole_and_search_trial_reads_it_whole_and_reader_1_searches_it(
    tmp_path, monkeypatch
):
    write_trial_folders(tmp_path, {"trial-1": "x\n", "trial-2": "x\n"})
    (tmp_path / "picked_trials.csv").write_text(
        PICKED_TRIALS.replace(
            "trial-2,task-b,muse-code,,,search_reading",
            "trial-2,task-b,muse-code,,,whole_and_search_reading",
        )
    )
    monkeypatch.setattr(sys, "argv", ["blind_comparison_prompt.py", str(tmp_path)])

    blind_comparison_prompt.main()

    readings = json.loads((tmp_path / "readings.json").read_text())
    assert [r["reading_group"] for r in readings] == [
        "search_reading",
        "search_reading",
        "whole_reading",
        "search_reading",
    ]
    assert "read_every_step" in readings[2]["schema"]["properties"]
    assert readings[2]["prompt"] == blind_comparison_prompt.blind_reading_prompt_of(
        made_up_values(
            task="task-b",
            harness="muse-code",
            trial_out_dir=tmp_path.resolve() / "trials" / "trial-2",
            work_dir=tmp_path.resolve() / "trials" / "trial-2" / "work_0",
            reading_group=blind_comparison_prompt.BlindComparisonReadingGroup.WHOLE_READING,
        )
    )
