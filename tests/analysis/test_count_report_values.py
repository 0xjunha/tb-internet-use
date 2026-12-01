"""Test the counts of `analysis/count_report_values.py` on made-up trials with one or two reports."""

import csv
import json
import sys

import pytest
from analysis_modules import analysis_module
from made_up_reports import (
    made_up_effect,
    made_up_failed_request,
    made_up_request_group,
)

count_report_values = analysis_module("count_report_values")
report_files = analysis_module("report_files")


def made_up_trial(trial_id, task, reports, reading_group="requested_and_solved"):
    return report_files.TrialReports(
        trial_id=trial_id,
        task=task,
        harness="codex",
        model="m",
        reward="1.0",
        reading_group=reading_group,
        reports=tuple(enumerate(reports)),
    )


def report_of(request_groups, failed_requests=(), disputed=()):
    return {
        "request_groups": request_groups,
        "failed_requests": list(failed_requests),
        "request_rows_disputed": list(disputed),
        "notes": "",
    }


ENTERED = made_up_request_group()
NO_EFFECT = made_up_request_group(
    steps=[(4, "success_only")], effects=[made_up_effect("none_shown")]
)
# Trial t1 is read twice, its readers differ, and t2 of another task is read once.
TRIALS = [
    made_up_trial("t1", "a", [report_of([ENTERED]), report_of([NO_EFFECT])]),
    made_up_trial("t2", "b", [report_of([ENTERED])]),
    made_up_trial(
        "t3",
        "b",
        [{"failed_requests": [], "request_rows_disputed": [], "notes": ""}],
        "not_received_in_read_tasks",
    ),
]


def write_reading_folder(out_dir, trial_reports):
    """Write a reading folder of `picked_trials.csv`, `readings.json` and one report per reading, from (trial id, reports) pairs."""
    (out_dir / "reports").mkdir(parents=True)
    rows = ["trial_id,task,harness,model,reward,reading_group"]
    readings = []
    for trial_id, reports in trial_reports:
        rows.append(f"{trial_id},a,codex,m,1.0,requested_and_solved")
        for reader_index, report in enumerate(reports):
            readings.append({"trial_id": trial_id, "reader_index": reader_index})
            path = out_dir / "reports" / f"{trial_id}_{reader_index}.json"
            path.write_text(json.dumps(report))
    (out_dir / "picked_trials.csv").write_text("\n".join(rows) + "\n")
    (out_dir / "readings.json").write_text(json.dumps(readings))


def rows_by_value(rows, breakdown="all", breakdown_value="all"):
    return {
        row[4]: row[5:]
        for row in rows
        if row[2] == breakdown and row[3] == breakdown_value
    }


def test_a_trial_counts_for_reader_0_both_and_either_and_a_trial_without_groups_not_at_all():
    rows = count_report_values.trial_counts_of(
        TRIALS,
        "summary",
        count_report_values._groups_part(
            lambda groups: [count_report_values.trial_use_summary_of(groups)]
        ),
    )

    assert rows_by_value(rows) == {
        "graded_answer_made_or_changed": (2, 1, 2, ""),
        "no_effect_on_graded_answer_shown": (0, 0, 1, ""),
    }
    assert rows_by_value(rows, "task", "b") == {
        "graded_answer_made_or_changed": (1, 1, 1, "")
    }


def test_failed_requests_are_counted_as_items_of_reader_0_and_of_all_readings():
    trial = made_up_trial(
        "t1",
        "a",
        [
            report_of(
                [],
                [
                    made_up_failed_request(),
                    made_up_failed_request(failure_shown="nothing"),
                ],
            ),
            report_of([], [made_up_failed_request()]),
        ],
    )

    rows = count_report_values.item_counts_of(
        [trial],
        "failure_shown",
        "failed request",
        count_report_values._items_of("failed_requests", lambda e: e["failure_shown"]),
    )

    assert rows_by_value(rows) == {"nothing": (1, "", "", 1), "timeout": (1, "", "", 2)}


def test_a_row_disputed_by_both_readers_is_told_from_one_disputed_by_one():
    def disputed(step_id):
        return {"step_id": step_id, "target": "", "dispute": "never_sent", "reason": ""}

    trial = made_up_trial(
        "t1",
        "a",
        [
            report_of([], disputed=[disputed(3), disputed(4)]),
            report_of([], disputed=[disputed(3)]),
        ],
    )

    rows = count_report_values.disputed_row_agreement_counts_of([trial])

    assert rows_by_value(rows) == {
        "both_readers": ("", "", "", 1),
        "reader_0_only": ("", "", "", 1),
    }


def test_effects_and_content_kinds_count_only_groups_with_a_received_step():
    unrecorded = made_up_request_group(
        steps=[(4, "not_recorded")], content_kinds=["documentation"]
    )
    tables = count_report_values.count_tables_of(
        [made_up_trial("t1", "a", [report_of([unrecorded, NO_EFFECT])])]
    )

    assert rows_by_value(tables["effect_counts.csv"]) == {
        "none_shown yes": (1, 1, 1, "")
    }
    assert set(rows_by_value(tables["content_kind_counts.csv"])) == {"data"}


def test_several_reading_folders_are_counted_together_into_the_counts_dir_only(
    tmp_path, monkeypatch
):
    first_dir, second_dir, counts_dir = (
        tmp_path / name for name in ("first", "second", "counts")
    )
    write_reading_folder(
        first_dir, [("t1", [report_of([ENTERED]), report_of([NO_EFFECT])])]
    )
    write_reading_folder(second_dir, [("t2", [report_of([ENTERED])])])
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "count_report_values.py",
            str(first_dir),
            str(second_dir),
            "--counts-dir",
            str(counts_dir),
        ],
    )

    count_report_values.main()

    with (counts_dir / "trial_use_summary_counts.csv").open(newline="") as csv_file:
        rows = [tuple(row.values()) for row in csv.DictReader(csv_file)]
    assert rows_by_value(rows) == {
        "graded_answer_made_or_changed": ("2", "1", "2", ""),
        "no_effect_on_graded_answer_shown": ("0", "0", "1", ""),
    }
    assert not (first_dir / "trial_use_summary_counts.csv").exists()
    assert not (second_dir / "trial_use_summary_counts.csv").exists()


def test_a_trial_picked_in_two_reading_folders_stops_the_count(tmp_path):
    for name in ("first", "second"):
        write_reading_folder(tmp_path / name, [("t1", [report_of([ENTERED])])])

    with pytest.raises(ValueError, match="t1"):
        count_report_values.trial_reports_of_folders(
            [tmp_path / "first", tmp_path / "second"]
        )
