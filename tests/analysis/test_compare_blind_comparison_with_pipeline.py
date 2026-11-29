"""Test the tables of `analysis/compare_blind_comparison_with_pipeline.py` on made-up reader and private folders whose counts are worked out by hand."""

import json
import sys

from analysis_modules import analysis_module
from made_up_blind_folders import (
    MadeUpTrial,
    made_up_request_row,
    read_csv_rows,
    write_blind_folders,
)

compare = analysis_module("compare_blind_comparison_with_pipeline")
answers = analysis_module("blind_comparison_answers")
pipeline_values = analysis_module("blind_comparison_pipeline_values")
cause_prompt = analysis_module("blind_comparison_cause_prompt")

BOTH = "a_lower_and_upper_b_lower_and_upper"
A_ONLY = "a_lower_and_upper_b_other"
UPPER = "a_upper_only"
NEITHER = "a_neither"
# The trials of the frame per stratum, so that the weights are 10, 40, 20 and 60 / 3 = 20.
FRAME_COUNTS = {BOTH: 10, A_ONLY: 40, UPPER: 20, NEITHER: 60}
TRIALS = [
    MadeUpTrial(
        "t1",
        "lower_and_upper",
        "lower_and_upper",
        BOTH,
        (("yes", "yes"), ("yes", "yes")),
        request_rows=(made_up_request_row("t1"),),
    ),
    # A request whose program was missing, which the readers do not count.
    MadeUpTrial(
        "t2",
        "lower_and_upper",
        "neither",
        A_ONLY,
        (("no", "no"), ("no", "no")),
        task="task-b",
        request_rows=(
            made_up_request_row(
                "t2",
                category="package",
                level="attempted",
                stop_reason="failed",
                evidence="line 0 of call 3.0, program_missing",
            ),
        ),
    ),
    # A request that the pipeline missed.
    MadeUpTrial("t3", "neither", "neither", NEITHER, (("yes", "yes"), ("yes", "yes"))),
    # The readers differ and the reader who settles has not reported.
    MadeUpTrial(
        "t4", "neither", "neither", NEITHER, (("no", "no"), ("cannot_tell", "no"))
    ),
    MadeUpTrial(
        "t5",
        "neither",
        "neither",
        NEITHER,
        (("no", "no"), ("no", "no")),
        reading_group="whole_and_search_reading",
    ),
    MadeUpTrial(
        "t6",
        "upper_only",
        "neither",
        UPPER,
        (("cannot_tell", "no"), ("cannot_tell", "no")),
    ),
]


def run_comparison(tmp_path, monkeypatch, *, author_answers=None, cause=None):
    run_dir, reader_dir, private_dir = write_blind_folders(
        tmp_path, TRIALS, FRAME_COUNTS
    )
    extra_arguments = []
    if author_answers is not None:
        author_path = tmp_path / "author_answers.csv"
        author_path.write_text(
            "trial_id,question_a,question_a_step_ids,question_b,question_b_step_ids,notes\n"
            + "".join(f"{trial_id},{a},,{b},,\n" for trial_id, a, b in author_answers)
        )
        extra_arguments = ["--author-answers", str(author_path)]
    if cause is not None:
        cause_dir = private_dir / "cause"
        (cause_dir / "reports").mkdir(parents=True)
        trial_id, question_key, pipeline_number, report = cause
        (cause_dir / "judgment_order.csv").write_text(
            f"trial_id,question_key,pipeline_judgment_number\n{trial_id},{question_key},{pipeline_number}\n"
        )
        (cause_dir / "reports" / f"{trial_id}_{question_key}.json").write_text(
            json.dumps(report)
        )
    out_dir = tmp_path / "comparison"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "compare_blind_comparison_with_pipeline.py",
            str(run_dir),
            str(reader_dir),
            str(private_dir),
            str(out_dir),
            "--design-effect",
            "2",
            *extra_arguments,
        ],
    )
    compare.main()
    return out_dir


def rate_row(rows, question, cell, way, stratum):
    (row,) = [
        row
        for row in rows
        if (row["question"], row["cell"], row["way"], row["stratum"])
        == (question, cell, way, stratum)
    ]
    return row


def test_the_rates_count_each_way_per_stratum_and_weight_the_strata_by_frame_over_drawn(
    tmp_path, monkeypatch
):
    out_dir = run_comparison(tmp_path, monkeypatch, author_answers=[("t3", "no", "no")])
    rows = read_csv_rows(out_dir / "difference_rates.csv")

    not_in_answer = rate_row(
        rows, "question_a", "request_not_in_answer", "base", A_ONLY
    )
    assert (
        not_in_answer["trials"],
        not_in_answer["events"],
        not_in_answer["local_failure_events"],
    ) == ("1", "1", "1")
    assert not_in_answer["effective_trials"] == "0.5"
    weighted = rate_row(rows, "question_a", "request_not_in_answer", "base", "weighted")
    assert float(weighted["rate"]) == 40 / 50
    missed = rate_row(rows, "question_a", "request_missed_by_pipeline", "base", NEITHER)
    assert (missed["trials"], missed["events"]) == ("2", "1")
    either = rate_row(
        rows, "question_a", "request_missed_by_pipeline", "either_reader", NEITHER
    )
    assert (either["trials"], either["events"]) == ("3", "1")
    author = rate_row(
        rows, "question_a", "request_missed_by_pipeline", "author", NEITHER
    )
    assert (author["trials"], author["events"]) == ("1", "0")
    assert float(missed["interval_low"]) > 0 and float(missed["interval_high"]) < 1


def test_the_capture_share_the_upper_only_values_the_completeness_and_the_whole_reading_pairs(
    tmp_path, monkeypatch
):
    out_dir = run_comparison(tmp_path, monkeypatch)

    capture = read_csv_rows(out_dir / "capture_shares.csv")
    assert capture[0]["pipeline_values"] == "lower_and_upper"
    assert (capture[0]["reference_yes_trials"], capture[0]["captured_trials"]) == (
        "2",
        "1",
    )
    assert float(capture[0]["weighted_share"]) == round(10 / 30, 4)
    upper = read_csv_rows(out_dir / "upper_only_reference_values.csv")
    assert {
        (row["question"], row["answer"], row["cannot_tell_reason"], row["trials"])
        for row in upper
    } == {
        ("question_a", "cannot_tell", "run_not_shown", "1"),
        ("question_b", "no", "", "1"),
    }
    completeness = {
        row["stratum"]: row
        for row in read_csv_rows(out_dir / "reading_completeness.csv")
    }
    assert completeness[NEITHER]["trials_without_reference_value"] == "1"
    pairs = {
        (
            row["question"],
            row["whole_reading_answer"],
            row["search_reading_answer"],
        ): row["trials"]
        for row in read_csv_rows(out_dir / "whole_and_search_answers.csv")
    }
    assert pairs["question_a", "no", "no"] == "1"
    assert sum(map(int, pairs.values())) == 2


def test_the_differing_trials_carry_both_sides_and_a_local_failure_counts_as_definitions_differ(
    tmp_path, monkeypatch
):
    out_dir = run_comparison(
        tmp_path,
        monkeypatch,
        cause=(
            "t3",
            "question_a",
            2,
            {"cause": "judgment_1_wrong", "reason": "The curl ran.", "step_ids": [3]},
        ),
    )

    rows = {
        (row["trial_id"], row["question"]): row
        for row in read_csv_rows(out_dir / "differing_trials.csv")
    }
    assert set(rows) == {
        ("t2", "question_a"),
        ("t3", "question_a"),
        ("t3", "question_b"),
    }
    assert rows["t2", "question_a"]["pipeline_step_ids"] == "3"
    assert rows["t2", "question_a"]["counted_cause"] == "definitions_differ"
    assert rows["t3", "question_a"]["reference_step_ids"] == "3"
    assert rows["t3", "question_a"]["counted_cause"] == "reference_wrong"
    tasks = {
        (row["question"], row["cell"], row["way"]): row["tasks"]
        for row in read_csv_rows(out_dir / "difference_task_counts.csv")
    }
    assert tasks["question_a", "request_not_in_answer", "base"] == "1"
    local = read_csv_rows(out_dir / "local_failure_trials.csv")
    assert [(row["trial_id"], row["question"]) for row in local] == [
        ("t2", "question_a")
    ]


def test_the_cause_by_side_follows_the_number_that_the_pipeline_judgment_had():
    Cause = cause_prompt.DifferenceCause
    Counted = compare.CountedCause

    assert compare.counted_cause_of(Cause.JUDGMENT_1_WRONG, 1) == Counted.PIPELINE_WRONG
    assert (
        compare.counted_cause_of(Cause.JUDGMENT_1_WRONG, 2) == Counted.REFERENCE_WRONG
    )
    assert compare.counted_cause_of(Cause.JUDGMENT_2_WRONG, 2) == Counted.PIPELINE_WRONG
    assert (
        compare.counted_cause_of(Cause.DEFINITIONS_DIFFER, 1)
        == Counted.DEFINITIONS_DIFFER
    )


def test_a_planted_copy_counts_as_found_by_a_reader_who_cites_its_step_and_by_the_pipeline_bound_at_that_step():
    planted_row = {
        "trial_id": "p1",
        "form": "aria2c_download",
        "is_in_catalogs": "false",
        "planted_step_id": "9",
        "question_b_answer": "yes",
    }
    answer = {
        "step_ids": [9],
        "quote": "aria2c",
        "cannot_tell_reason": "not_applicable",
    }
    blind_trial = answers.BlindTrial(
        "p1",
        "task",
        "codex",
        "search_reading",
        {},
        {
            0: {
                "question_a": {**answer, "answer": "yes"},
                "question_b": {**answer, "answer": "yes"},
                "searched_to_end": True,
            }
        },
    )
    step_row = pipeline_values.PipelineRequestRow(
        "p1",
        "main",
        9,
        "aria2c",
        "",
        "other_web",
        "task_environment",
        "executed",
        "",
        "",
        "upper_only",
    )

    (row,) = compare.planted_copy_result_rows_of(
        [planted_row], {"p1": blind_trial}, {"p1": [step_row]}, has_pipeline_run=True
    )

    cells = dict(zip(compare.PLANTED_COPY_RESULT_COLUMNS, row, strict=True))
    assert (
        cells["reader_0_question_a_answer"],
        cells["reader_0_question_a_cites_planted_step"],
    ) == ("yes", "true")
    assert cells["reader_1_question_a_answer"] == "cannot_tell"
    assert cells["pipeline_question_a_bound_at_planted_step"] == "upper_only"
    assert cells["pipeline_made_by_at_planted_step"] == "aria2c"
