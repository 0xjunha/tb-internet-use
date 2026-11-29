"""Test the readings of `analysis/blind_comparison_reference_prompt.py` on made-up reader folders."""

import json
import sys

from analysis_modules import analysis_module
from made_up_blind_folders import MadeUpTrial, made_up_request_row, write_blind_folders

reference_prompt = analysis_module("blind_comparison_reference_prompt")
blind_comparison_prompt = analysis_module("blind_comparison_prompt")
reading_prompt = analysis_module("reading_prompt")

FRAME_COUNTS = {"a_lower_and_upper_b_other": 10, "a_neither": 10}
TRIALS = [
    MadeUpTrial(
        "agree-no",
        "lower_and_upper",
        "neither",
        "a_lower_and_upper_b_other",
        (("no", "no"), ("no", "no")),
        request_rows=(made_up_request_row("agree-no", 7),),
    ),
    MadeUpTrial(
        "differ", "neither", "neither", "a_neither", (("yes", "yes"), ("no", "no"))
    ),
]


def test_only_a_trial_whose_readers_differ_gets_a_reading_with_both_answers_and_no_pipeline_value(
    tmp_path, monkeypatch
):
    _, reader_dir, _ = write_blind_folders(tmp_path, TRIALS, FRAME_COUNTS)
    monkeypatch.setattr(sys, "argv", ["x", str(reader_dir)])

    reference_prompt.main()

    (reading,) = json.loads((reader_dir / "reference_readings.json").read_text())
    prompt = reading["prompt"]
    assert (reading["trial_id"], reading["reader_index"]) == ("differ", 2)
    assert reading["prompt_path"].endswith("differ/work_reference/prompt.txt")
    assert "Question A, the readers differ." in prompt
    assert (
        "- reader 1: answer yes, step_ids 3, quote: curl -s https://files.a.org/x"
        in prompt
    )
    assert "- reader 2: answer no, no step_ids" in prompt
    assert (
        blind_comparison_prompt.prompt_section_of("DEFINITIONS.", "\n\nANSWERS.")
        in prompt
    )
    assert blind_comparison_prompt.SEARCH_READING_NO_LINE not in prompt
    assert "lower_and_upper" not in prompt
    assert reading_prompt.PLACEHOLDER.search(prompt) is None
    schema = reading["schema"]
    assert list(schema["properties"]) == ["question_a", "question_b", "notes"]
