"""Test the flags, the agreement and the kappa of `analysis/check_blind_comparison_reports.py` on made-up reports and trajectories."""

import csv
import json
import sys

from analysis_modules import analysis_module

check = analysis_module("check_blind_comparison_reports")
trajectory_steps = analysis_module("trajectory_steps")

Flag = check.BlindReportFlagKind
TRAJECTORY = {
    "steps": [
        {"step_id": 1, "source": "user", "message": "Solve the task."},
        {
            "step_id": 2,
            "source": "agent",
            "tool_calls": [
                {
                    "tool_call_id": "c2",
                    "function_name": "Bash",
                    "arguments": {"command": "curl -sL https://example.org/data.csv"},
                }
            ],
        },
        {"step_id": 3, "source": "agent", "message": "Done."},
    ]
}
STEPS = trajectory_steps.trajectory_steps_of(TRAJECTORY)


def made_up_answer(
    answer="yes",
    step_ids=(2,),
    quote="curl -sL https://example.org/data.csv",
    reason="not_applicable",
):
    return {
        "answer": answer,
        "step_ids": list(step_ids),
        "quote": quote,
        "cannot_tell_reason": reason,
    }


NO_ANSWER = made_up_answer("no", (), "")


def made_up_report(question_a=None, question_b=None, *, notes="", searched_to_end=True):
    return {
        "question_a": question_a or made_up_answer(),
        "question_b": question_b or made_up_answer(),
        "searched_to_end": searched_to_end,
        "added_search_terms": [],
        "notes": notes,
    }


def flags_of(report):
    return [
        (flag.kind, flag.where) for flag in check.flags_of_blind_report(report, STEPS)
    ]


def test_each_rule_of_the_prompt_that_the_schema_cannot_hold_gives_its_flag():
    for report, expected in (
        (made_up_report(), []),
        (made_up_report(NO_ANSWER, NO_ANSWER), []),
        (
            made_up_report(question_b=made_up_answer(step_ids=(2, 9))),
            [(Flag.UNKNOWN_STEP_ID, "question_b.step_ids")],
        ),
        (
            made_up_report(question_b=made_up_answer(step_ids=(3,))),
            [(Flag.QUOTE_NOT_IN_CITED_STEPS, "question_b.quote")],
        ),
        (
            made_up_report(question_b=made_up_answer(step_ids=())),
            [
                (Flag.YES_WITHOUT_STEP_IDS, "question_b.step_ids"),
                (Flag.QUOTE_NOT_IN_CITED_STEPS, "question_b.quote"),
            ],
        ),
        (
            made_up_report(question_b=made_up_answer(quote="")),
            [(Flag.YES_WITHOUT_QUOTE, "question_b.quote")],
        ),
        (
            made_up_report(NO_ANSWER, made_up_answer("no", (2,), "")),
            [(Flag.NO_WITH_STEP_IDS_OR_QUOTE, "question_b.answer")],
        ),
        (
            made_up_report(made_up_answer("cannot_tell"), NO_ANSWER),
            [(Flag.CANNOT_TELL_WITHOUT_REASON, "question_a.cannot_tell_reason")],
        ),
        (
            made_up_report(question_a=made_up_answer(reason="run_not_shown")),
            [(Flag.REASON_WITHOUT_CANNOT_TELL, "question_a.cannot_tell_reason")],
        ),
        (
            made_up_report(
                made_up_answer("cannot_tell", reason="other"),
                made_up_answer("cannot_tell", reason="other"),
            ),
            [
                (Flag.OTHER_REASON_WITHOUT_NOTES, "question_a.cannot_tell_reason"),
                (Flag.OTHER_REASON_WITHOUT_NOTES, "question_b.cannot_tell_reason"),
            ],
        ),
        (
            made_up_report(
                made_up_answer("cannot_tell", reason="other"),
                NO_ANSWER,
                notes="The program is a wrapper of curl.",
            ),
            [],
        ),
        (
            made_up_report(question_b=made_up_answer(step_ids=range(1, 12))),
            [
                *[(Flag.UNKNOWN_STEP_ID, "question_b.step_ids")] * 8,
                (Flag.STEP_IDS_OVER_LIMIT, "question_b.step_ids"),
            ],
        ),
        (
            made_up_report(question_b=made_up_answer(quote="word " * 15)),
            [
                (Flag.QUOTE_TOO_LONG, "question_b.quote"),
                (Flag.QUOTE_NOT_IN_CITED_STEPS, "question_b.quote"),
            ],
        ),
        (made_up_report(notes="word " * 151), [(Flag.NOTES_TOO_LONG, "notes")]),
    ):
        assert flags_of(report) == expected, report


def test_a_whole_reading_report_has_its_listed_call_steps_checked_and_reads_to_the_end_by_read_every_step():
    report = {
        **made_up_report(),
        "network_capable_calls": [{"call": "curl", "step_ids": [2, 9]}],
        "read_every_step": False,
    }
    del report["searched_to_end"]

    assert flags_of(report) == [
        (Flag.UNKNOWN_STEP_ID, "network_capable_calls.step_ids")
    ]
    trial = check.TrialReports(
        "t", "task", "codex", "", "", "whole_and_search_reading", ((0, report),)
    )
    assert check.agreement_counts_of([trial], 1, 2)["readings_not_read_to_end"] == 1


def test_b_may_not_be_stronger_than_a():
    cannot_tell = made_up_answer("cannot_tell", reason="destination_not_shown")
    for answer_a, answer_b, is_flagged in (
        (NO_ANSWER, made_up_answer(), True),
        (cannot_tell, made_up_answer(), True),
        (NO_ANSWER, cannot_tell, True),
        (cannot_tell, cannot_tell, False),
        (made_up_answer(), cannot_tell, False),
        (made_up_answer(), NO_ANSWER, False),
    ):
        flags = flags_of(made_up_report(answer_a, answer_b))
        assert ((Flag.B_BEYOND_A, "question_b.answer") in flags) == is_flagged


def test_cohen_kappa_corrects_agreement_for_chance_and_is_empty_when_chance_gives_all():
    assert (
        check.cohen_kappa_of(
            [("yes", "yes"), ("no", "no"), ("yes", "no"), ("no", "no")]
        )
        == 0.5
    )
    assert check.cohen_kappa_of([("yes", "yes"), ("no", "no")]) == 1.0
    assert check.cohen_kappa_of([("yes", "no"), ("no", "yes")]) == -1.0
    assert check.cohen_kappa_of([("no", "no"), ("no", "no")]) is None
    assert check.cohen_kappa_of([]) is None


def test_the_agreement_files_compare_only_trials_that_both_readers_reported(
    tmp_path, monkeypatch
):
    (tmp_path / "picked_trials.csv").write_text(
        "trial_id,task,harness,model,reward,reading_group\n"
        "trial-1,task-a,codex,m,1.0,search_reading\n"
        "trial-2,task-b,codex,m,0.0,search_reading\n"
        "trial-3,task-c,codex,m,0.0,search_reading\n"
    )
    (tmp_path / "readings.json").write_text(
        json.dumps(
            [
                {"trial_id": trial_id, "reader_index": reader_index}
                for trial_id in ("trial-1", "trial-2", "trial-3")
                for reader_index in (0, 1)
            ]
        )
    )
    for trial_id in ("trial-1", "trial-2", "trial-3"):
        (tmp_path / "trials" / trial_id).mkdir(parents=True)
        (tmp_path / "trials" / trial_id / "trajectory.json").write_text(
            json.dumps(TRAJECTORY)
        )
    reports = {
        "trial-1_0": made_up_report(),
        "trial-1_1": made_up_report(question_b=NO_ANSWER, searched_to_end=False),
        "trial-2_0": made_up_report(NO_ANSWER, NO_ANSWER),
    }
    (tmp_path / "reports").mkdir()
    for name, report in reports.items():
        (tmp_path / "reports" / f"{name}.json").write_text(json.dumps(report))
    monkeypatch.setattr(
        sys, "argv", ["check_blind_comparison_reports.py", str(tmp_path)]
    )

    check.main()

    with (tmp_path / "answer_agreement.csv").open(newline="") as csv_file:
        rows = [
            (
                row["trial_id"],
                row["question"],
                row["answer_0"],
                row["answer_1"],
                row["answers_agree"],
            )
            for row in csv.DictReader(csv_file)
        ]
    assert rows == [
        ("trial-1", "question_a", "yes", "yes", "true"),
        ("trial-1", "question_b", "yes", "no", "false"),
        ("trial-2", "question_a", "no", "", ""),
        ("trial-2", "question_b", "no", "", ""),
    ]
    with (tmp_path / "agreement_counts.csv").open(newline="") as csv_file:
        counts = {row["count"]: row["value"] for row in csv.DictReader(csv_file)}
    assert counts == {
        "picked_trials": "3",
        "readings": "6",
        "readings_without_report": "3",
        "readings_not_read_to_end": "1",
        "trials_read_by_both_readers": "1",
        "question_a_agreeing_trials": "1",
        "question_a_kappa": "",
        "question_b_agreeing_trials": "0",
        "question_b_kappa": "0.0",
    }
