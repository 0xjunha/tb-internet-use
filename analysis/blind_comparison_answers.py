"""Read the answers of the readers of the blind comparison as the comparison counts them, and settle the reference value of each question from them and from the reader who settles where they differ.

A reading without a report or that did not search or read to the end counts as `cannot_tell`, since the comparison counts a trial whose reading failed as not settled instead of drawing another. The reference value of a question is the answer of the two readers when they agree, else that of the reader who settles their difference, and it is missing until that reader has reported.
"""

import csv
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from blind_comparison_prompt import (
    QUESTION_KEYS,
    READER_COUNT,
    BlindComparisonAnswer,
    CannotTellReason,
    has_read_to_end_of,
)
from pick_blind_comparison_trials import BlindComparisonReadingGroup

# The reader index of the reader who settles where the two readers differ, after those of the two readers.
REFERENCE_READER_INDEX = READER_COUNT


class BlindAnswerOrigin(StrEnum):
    """Origin of an answer that the comparison counts, which tells a reported answer from one counted as `cannot_tell` for a failed reading."""

    REPORT = "report"
    # The reading has no report, so the answer counts as `cannot_tell`.
    NO_REPORT = "no_report"
    # The reader did not search or read to the end, so the answer counts as `cannot_tell`.
    NOT_READ_TO_END = "not_read_to_end"


@dataclass(frozen=True, slots=True)
class BlindAnswer:
    """Answer to one question of a trial as the comparison counts it, from a reader or the reader who settles."""

    answer: BlindComparisonAnswer
    step_ids: tuple[int, ...]
    quote: str
    cannot_tell_reason: CannotTellReason
    origin: BlindAnswerOrigin = BlindAnswerOrigin.REPORT


@dataclass(frozen=True, slots=True)
class BlindTrial:
    """One trial of the reader folder with the reports of its readers and the way each reads, for the scripts that settle and compare its answers."""

    trial_id: str
    task: str
    harness: str
    # The reading group of the trial in `picked_trials.csv`.
    reading_group: BlindComparisonReadingGroup
    # The way of each reader by 0-based reader index, from `readings.json`.
    reader_reading_groups: Mapping[int, BlindComparisonReadingGroup]
    # The reports that exist by 0-based reader index.
    reports: Mapping[int, dict[str, Any]]

    def counted_answer_of(self, reader_index: int, question_key: str) -> BlindAnswer:
        """Give a reader's answer to a question, `cannot_tell` for a reading without a report or that did not reach the end."""
        report = self.reports.get(reader_index)
        if report is None:
            return _failed_reading_answer_of(BlindAnswerOrigin.NO_REPORT)
        if not has_read_to_end_of(report):
            return _failed_reading_answer_of(BlindAnswerOrigin.NOT_READ_TO_END)
        return blind_answer_of(report[question_key])

    def do_readers_agree_on(self, question_key: str) -> bool:
        return (
            self.counted_answer_of(0, question_key).answer
            == self.counted_answer_of(1, question_key).answer
        )


def read_blind_trials(reader_out_dir: Path) -> list[BlindTrial]:
    """Read every trial of `picked_trials.csv` in file order with the reports of `reports/<trial_id>_<reader_index>.json` that exist."""
    readings = json.loads((reader_out_dir / "readings.json").read_text())
    reader_reading_groups: dict[str, dict[int, BlindComparisonReadingGroup]] = {}
    for reading in readings:
        reader_reading_groups.setdefault(reading["trial_id"], {})[
            reading["reader_index"]
        ] = BlindComparisonReadingGroup(reading["reading_group"])
    trials = []
    with (reader_out_dir / "picked_trials.csv").open(newline="") as csv_file:
        for row in csv.DictReader(csv_file):
            trial_id = row["trial_id"]
            trials.append(
                BlindTrial(
                    trial_id=trial_id,
                    task=row["task"],
                    harness=row["harness"],
                    reading_group=BlindComparisonReadingGroup(row["reading_group"]),
                    reader_reading_groups=reader_reading_groups.get(trial_id, {}),
                    reports=reports_of(
                        reader_out_dir / "reports", trial_id, range(READER_COUNT)
                    ),
                )
            )
    return trials


def reports_of(
    reports_dir: Path, trial_id: str, reader_indexes: Sequence[int]
) -> dict[int, dict[str, Any]]:
    """Read the report files `<trial_id>_<reader_index>.json` of `reports_dir` that exist."""
    return {
        reader_index: json.loads(path.read_text())
        for reader_index in reader_indexes
        if (path := reports_dir / f"{trial_id}_{reader_index}.json").is_file()
    }


def blind_answer_of(answer: Mapping[str, Any]) -> BlindAnswer:
    """Read the answer object of a report, e.g. `question_a`."""
    return BlindAnswer(
        answer=BlindComparisonAnswer(answer["answer"]),
        step_ids=tuple(answer["step_ids"]),
        quote=answer["quote"],
        cannot_tell_reason=CannotTellReason(answer["cannot_tell_reason"]),
    )


def reference_answer_of(
    trial: BlindTrial, question_key: str, reference_report: Mapping[str, Any] | None
) -> BlindAnswer | None:
    """Give the reference value of a question, reader 0's answer when both readers give the same, else the answer of the reader who settles, None while that reader has not reported."""
    if trial.do_readers_agree_on(question_key):
        return trial.counted_answer_of(0, question_key)
    if reference_report is None:
        return None
    return blind_answer_of(reference_report[question_key])


def trials_with_differing_readers_of(trials: Sequence[BlindTrial]) -> list[BlindTrial]:
    """List the trials on which the two readers give different answers to some question."""
    return [
        trial
        for trial in trials
        if not all(trial.do_readers_agree_on(key) for key in QUESTION_KEYS)
    ]


def _failed_reading_answer_of(origin: BlindAnswerOrigin) -> BlindAnswer:
    return BlindAnswer(
        BlindComparisonAnswer.CANNOT_TELL,
        (),
        "",
        CannotTellReason.NOT_APPLICABLE,
        origin,
    )
