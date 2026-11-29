"""Made-up reader and private folders of the blind comparison that the tests of its later scripts share, each trial with its reports, its pipeline values and its request rows."""

import csv
import json
from dataclasses import dataclass, field
from pathlib import Path

PIPELINE_ROW_COLUMNS = (
    "trial_id",
    "trajectory_id",
    "step_id",
    "made_by",
    "target",
    "category",
    "sender",
    "level",
    "stop_reason",
    "evidence",
    "request_measure_bound",
)


@dataclass(frozen=True, slots=True)
class MadeUpTrial:
    """One made-up trial, with its two readers' answers to A and B, its pipeline values and stratum and the request rows of the pipeline."""

    trial_id: str
    a_value: str
    b_value: str
    stratum: str
    # The answers of reader 0 and reader 1 to A and B, e.g. `(("yes", "no"), ("yes", "no"))`.
    answers: tuple[tuple[str, str], tuple[str, str]]
    task: str = "task-a"
    reading_group: str = "search_reading"
    request_rows: tuple[dict[str, str], ...] = field(default=())


def made_up_answer(answer: str, step_id: int = 3) -> dict:
    return {
        "answer": answer,
        "step_ids": [] if answer == "no" else [step_id],
        "quote": "" if answer == "no" else "curl -s https://files.a.org/x",
        "cannot_tell_reason": "run_not_shown"
        if answer == "cannot_tell"
        else "not_applicable",
    }


def made_up_request_row(trial_id: str, step_id: int = 3, **cells: str) -> dict:
    return {
        "trial_id": trial_id,
        "trajectory_id": "main",
        "step_id": str(step_id),
        "made_by": "curl",
        "target": "https://files.a.org/x",
        "category": "content_fetch",
        "sender": "task_environment",
        "level": "received",
        "stop_reason": "",
        "evidence": "line 0 of call 3.0, downloaded",
        "request_measure_bound": "lower_and_upper",
        **cells,
    }


def write_blind_folders(
    root: Path, trials: list[MadeUpTrial], frame_counts: dict[str, int]
) -> tuple[Path, Path, Path]:
    """Write a pipeline run, a reader folder and a private folder for the trials, and give their paths."""
    run_dir, reader_dir, private_dir = (
        root / "run",
        root / "reader",
        root / "private",
    )
    for folder in (run_dir, reader_dir / "reports", private_dir):
        folder.mkdir(parents=True)
    _write(
        reader_dir / "picked_trials.csv",
        ("trial_id", "task", "harness", "model", "reward", "reading_group"),
        [(t.trial_id, t.task, "codex", "m", "1.0", t.reading_group) for t in trials],
    )
    readings = []
    for trial in trials:
        for reader_index, (answer_a, answer_b) in enumerate(trial.answers):
            group = (
                "whole_reading"
                if trial.reading_group == "whole_and_search_reading"
                and reader_index == 0
                else "search_reading"
            )
            readings.append(
                {
                    "trial_id": trial.trial_id,
                    "reader_index": reader_index,
                    "reading_group": group,
                    "label": f"{trial.trial_id} {reader_index}",
                }
            )
            report = {
                "question_a": made_up_answer(answer_a),
                "question_b": made_up_answer(answer_b),
                "notes": "",
            }
            report |= (
                {"read_every_step": True}
                if group == "whole_reading"
                else {"searched_to_end": True}
            )
            (
                reader_dir / "reports" / f"{trial.trial_id}_{reader_index}.json"
            ).write_text(json.dumps(report))
        trial_dir = reader_dir / "trials" / trial.trial_id
        trial_dir.mkdir(parents=True)
        (trial_dir / "trajectory_dump.txt").write_text("[[[ step_id 1 ]]]\n")
        (trial_dir / "trajectory.json").write_text(
            json.dumps(
                {"steps": [{"step_id": i, "source": "agent"} for i in range(1, 6)]}
            )
        )
    (reader_dir / "readings.json").write_text(json.dumps(readings))
    _write(
        private_dir / "drawn_trials.csv",
        (
            "trial_id",
            "task",
            "harness",
            "any_category_request_measure_bound",
            "other_category_request_measure_bound",
            "stratum",
        ),
        [
            (t.trial_id, t.task, "codex", t.a_value, t.b_value, t.stratum)
            for t in trials
        ],
    )
    drawn_counts = {
        stratum: sum(t.stratum == stratum for t in trials) for stratum in frame_counts
    }
    _write(
        private_dir / "stratum_counts.csv",
        ("stratum", "frame_trials", "excluded_trials", "drawn_trials"),
        [
            *(
                (stratum, count, 0, drawn_counts[stratum])
                for stratum, count in frame_counts.items()
            ),
            ("all", sum(frame_counts.values()), 0, len(trials)),
        ],
    )
    _write(
        run_dir / "network_request_rows.csv",
        PIPELINE_ROW_COLUMNS,
        [
            [row[column] for column in PIPELINE_ROW_COLUMNS]
            for t in trials
            for row in t.request_rows
        ],
    )
    return run_dir, reader_dir, private_dir


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="") as csv_file:
        return list(csv.DictReader(csv_file))


def _write(path: Path, columns, rows) -> None:
    with path.open("w", newline="") as csv_file:
        writer = csv.writer(csv_file, lineterminator="\n")
        writer.writerow(columns)
        writer.writerows(rows)
