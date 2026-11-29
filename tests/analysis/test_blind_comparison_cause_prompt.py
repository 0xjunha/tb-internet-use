"""Test the readings and the private key of `analysis/blind_comparison_cause_prompt.py` on made-up reader and private folders."""

import json
import sys

from analysis_modules import analysis_module
from made_up_blind_folders import (
    MadeUpTrial,
    made_up_request_row,
    read_csv_rows,
    write_blind_folders,
)

cause_prompt = analysis_module("blind_comparison_cause_prompt")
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


def test_each_difference_gets_a_cause_reading_with_two_judgments_in_the_seeded_order_and_a_private_key(
    tmp_path, monkeypatch
):
    run_dir, reader_dir, private_dir = write_blind_folders(
        tmp_path, TRIALS, FRAME_COUNTS
    )
    (reader_dir / "reference_reports").mkdir()
    (reader_dir / "reference_reports" / "differ_2.json").write_text(
        json.dumps(
            {
                "question_a": {
                    "answer": "yes",
                    "step_ids": [3],
                    "quote": "curl -s https://files.a.org/x",
                    "cannot_tell_reason": "not_applicable",
                },
                "question_b": {
                    "answer": "yes",
                    "step_ids": [3],
                    "quote": "curl -s https://files.a.org/x",
                    "cannot_tell_reason": "not_applicable",
                },
                "notes": "",
            }
        )
    )
    monkeypatch.setattr(
        sys,
        "argv",
        ["x", str(run_dir), str(reader_dir), str(private_dir), "--seed", "0"],
    )

    cause_prompt.main()

    cause_dir = private_dir / "cause"
    readings = json.loads((cause_dir / "cause_readings.json").read_text())
    assert [(r["trial_id"], r["question_key"]) for r in readings] == [
        ("agree-no", "question_a"),
        ("differ", "question_a"),
        ("differ", "question_b"),
    ]
    order = read_csv_rows(cause_dir / "judgment_order.csv")
    first = readings[0]["prompt"]
    pipeline_text = "answer yes, step_ids 7, line: curl https://files.a.org/x"
    reference_text = "answer no, no step_ids"
    expected = (
        (pipeline_text, reference_text)
        if order[0]["pipeline_judgment_number"] == "1"
        else (reference_text, pipeline_text)
    )
    assert f"- judgment 1: {expected[0]}\n- judgment 2: {expected[1]}" in first
    for cause in cause_prompt.DifferenceCause:
        assert f"- {cause}:" in first
    assert "pipeline" not in first.split("THE TWO JUDGMENTS")[1]
    assert readings[0]["prompt_path"].startswith(str(cause_dir.resolve()))
    assert "lower_and_upper" not in first
    assert reading_prompt.PLACEHOLDER.search(first) is None
