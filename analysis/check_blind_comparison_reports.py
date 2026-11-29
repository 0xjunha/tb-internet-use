"""Flag what the schema of a report of the blind comparison cannot enforce, and compare the answers of the two readers of each trial.

A report is the JSON object that one reader returned, saved by `write_reports.py` as `<out_dir>/reports/<trial_id>_<reader_index>.json`. The script reads only the reader folder, i.e. `picked_trials.csv`, `readings.json`, the reports and the `trajectory.json` of each trial folder, and no pipeline value, so that the agreement of the readers is known before their answers meet the pipeline. It writes `report_flags.csv` with one row per flag, `answer_agreement.csv` with the answers of both readers per trial and question, `answer_pair_counts.csv` and `agreement_counts.csv`, which holds what the rule of the pilot reads, e.g. on how many trials the readers agree on A and how many readings did not search or read to the end.

Run it after `write_reports.py` as `uv run python -I analysis/check_blind_comparison_reports.py <out_dir>`.
"""

import argparse
import csv
import json
import sys
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

# `python -I` leaves the folder of this script off `sys.path`.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from blind_comparison_prompt import (
    CITED_STEP_ID_LIMIT,
    QUESTION_KEYS,
    READER_COUNT,
    BlindComparisonAnswer,
    CannotTellReason,
    has_read_to_end_of,
)
from check_reports import (
    FLAG_COLUMNS,
    NOTES_WORD_LIMIT,
    QUOTE_WORD_LIMIT,
    is_quote_in_steps,
)
from output_files import write_csv
from report_files import TrialReports, read_trial_reports
from trajectory_steps import TrajectoryStep, main_step_ids_of, trajectory_steps_of

ANSWER_AGREEMENT_COLUMNS = (
    "trial_id",
    "task",
    "harness",
    "question",
    *(
        f"{column}_{reader_index}"
        for column in ("answer", "cannot_tell_reason", "step_ids", "read_to_end")
        for reader_index in range(READER_COUNT)
    ),
    "answers_agree",
)
ANSWER_PAIR_COUNT_COLUMNS = (
    "question",
    *(f"answer_{reader_index}" for reader_index in range(READER_COUNT)),
    "trials",
)
AGREEMENT_COUNT_COLUMNS = ("count", "value")


class BlindReportFlagKind(StrEnum):
    """Kind of problem in a report of the blind comparison that its schema cannot catch, for a person to look at."""

    UNKNOWN_STEP_ID = "unknown_step_id"
    STEP_IDS_OVER_LIMIT = "step_ids_over_limit"
    YES_WITHOUT_STEP_IDS = "yes_without_step_ids"
    YES_WITHOUT_QUOTE = "yes_without_quote"
    # An answer `no`, which means that the searches found nothing, with a step id or a quote.
    NO_WITH_STEP_IDS_OR_QUOTE = "no_with_step_ids_or_quote"
    CANNOT_TELL_WITHOUT_REASON = "cannot_tell_without_reason"
    REASON_WITHOUT_CANNOT_TELL = "reason_without_cannot_tell"
    # The reason `other`, whose explanation the prompt asks for in `notes`, with empty `notes`.
    OTHER_REASON_WITHOUT_NOTES = "other_reason_without_notes"
    QUOTE_TOO_LONG = "quote_too_long"
    # A quote that none of the cited steps holds, also one of an answer that cites no step.
    QUOTE_NOT_IN_CITED_STEPS = "quote_not_in_cited_steps"
    # An answer to B stronger than that to A, i.e. `yes` when A is not `yes`, or `cannot_tell` when A is `no`.
    B_BEYOND_A = "b_beyond_a"
    NOTES_TOO_LONG = "notes_too_long"


@dataclass(frozen=True, slots=True)
class BlindReportFlag:
    """One flag of a report of the blind comparison, a row of `report_flags.csv` without the trial and reader."""

    kind: BlindReportFlagKind
    # The key of the report, e.g. `question_a.step_ids`.
    where: str
    detail: str = ""


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument(
        "out_dir",
        type=Path,
        help="the reader folder with picked_trials.csv, readings.json, reports/ and trials/",
    )
    arguments = parser.parse_args()

    out_dir = arguments.out_dir
    with (out_dir / "picked_trials.csv").open(newline="") as csv_file:
        picked_trial_count = sum(1 for _ in csv.DictReader(csv_file))
    reading_count = len(json.loads((out_dir / "readings.json").read_text()))
    trials = read_trial_reports(out_dir)
    flag_rows = []
    for trial in trials:
        trajectory_steps = trajectory_steps_of(
            json.loads(
                (out_dir / "trials" / trial.trial_id / "trajectory.json").read_text()
            )
        )
        for reader_index, report in trial.reports:
            flag_rows += [
                (
                    trial.trial_id,
                    reader_index,
                    trial.reading_group,
                    flag.kind,
                    flag.where,
                    flag.detail,
                )
                for flag in flags_of_blind_report(report, trajectory_steps)
            ]
    write_csv(out_dir / "report_flags.csv", FLAG_COLUMNS, flag_rows)
    write_csv(
        out_dir / "answer_agreement.csv",
        ANSWER_AGREEMENT_COLUMNS,
        answer_agreement_rows_of(trials),
    )
    write_csv(
        out_dir / "answer_pair_counts.csv",
        ANSWER_PAIR_COUNT_COLUMNS,
        answer_pair_count_rows_of(trials),
    )
    agreement_counts = agreement_counts_of(trials, picked_trial_count, reading_count)
    write_csv(
        out_dir / "agreement_counts.csv",
        AGREEMENT_COUNT_COLUMNS,
        agreement_counts.items(),
    )
    for name, value in agreement_counts.items():
        print(f"{name} {value}")
    for kind, count in sorted(Counter(row[3] for row in flag_rows).items()):
        print(f"  flag {kind} {count}")


def flags_of_blind_report(
    report: dict[str, Any], trajectory_steps: Sequence[TrajectoryStep]
) -> list[BlindReportFlag]:
    """List every flag of one report, by the rules of the prompt that its schema cannot hold, also the step ids of the calls that a reader who reads the whole trajectory lists."""
    step_ids = main_step_ids_of(list(trajectory_steps))
    flags = [
        flag
        for question_key in QUESTION_KEYS
        for flag in _flags_of_answer(
            report[question_key],
            question_key,
            step_ids,
            trajectory_steps,
            has_notes=bool(report["notes"].strip()),
        )
    ]
    flags += [
        BlindReportFlag(
            BlindReportFlagKind.UNKNOWN_STEP_ID,
            "network_capable_calls.step_ids",
            str(step_id),
        )
        for network_capable_call in report.get("network_capable_calls", [])
        for step_id in network_capable_call["step_ids"]
        if step_id not in step_ids
    ]
    answer_a = report["question_a"]["answer"]
    answer_b = report["question_b"]["answer"]
    if (
        answer_b == BlindComparisonAnswer.YES and answer_a != BlindComparisonAnswer.YES
    ) or (
        answer_b == BlindComparisonAnswer.CANNOT_TELL
        and answer_a == BlindComparisonAnswer.NO
    ):
        flags.append(
            BlindReportFlag(
                BlindReportFlagKind.B_BEYOND_A,
                "question_b.answer",
                f"A {answer_a}, B {answer_b}",
            )
        )
    if _word_count(report["notes"]) > NOTES_WORD_LIMIT:
        flags.append(
            BlindReportFlag(
                BlindReportFlagKind.NOTES_TOO_LONG,
                "notes",
                f"{_word_count(report['notes'])} words",
            )
        )
    return flags


def answer_agreement_rows_of(
    trials: Sequence[TrialReports],
) -> Iterator[tuple[object, ...]]:
    """Give per trial and question the answer, reason, step ids and whether it read to the end, by `has_read_to_end_of`, of each reader, empty for a reader without a report, and whether the two answers agree, empty unless both readers reported."""
    for trial in trials:
        reports = dict(trial.reports)
        for question_key in QUESTION_KEYS:
            answers = [
                reports[reader_index][question_key] if reader_index in reports else None
                for reader_index in range(READER_COUNT)
            ]
            cells: list[object] = [
                trial.trial_id,
                trial.task,
                trial.harness,
                question_key,
            ]
            cells += ["" if answer is None else answer["answer"] for answer in answers]
            cells += [
                "" if answer is None else answer["cannot_tell_reason"]
                for answer in answers
            ]
            cells += [
                "" if answer is None else " ".join(map(str, answer["step_ids"]))
                for answer in answers
            ]
            cells += [
                str(has_read_to_end_of(reports[reader_index])).lower()
                if reader_index in reports
                else ""
                for reader_index in range(READER_COUNT)
            ]
            pair = _answer_pair_of(trial, question_key)
            cells.append("" if pair is None else str(pair[0] == pair[1]).lower())
            yield tuple(cells)


def answer_pair_count_rows_of(
    trials: Sequence[TrialReports],
) -> list[tuple[str, str, str, int]]:
    """Count per question the trials of each pair of answers of reader 0 and reader 1, over the trials that both readers reported, every pair listed also when no trial has it."""
    rows = []
    for question_key in QUESTION_KEYS:
        pair_counts = Counter(
            pair
            for trial in trials
            if (pair := _answer_pair_of(trial, question_key)) is not None
        )
        rows += [
            (question_key, first.value, second.value, pair_counts[first, second])
            for first in BlindComparisonAnswer
            for second in BlindComparisonAnswer
        ]
    return rows


def agreement_counts_of(
    trials: Sequence[TrialReports], picked_trial_count: int, reading_count: int
) -> dict[str, object]:
    """Count what the rule of the pilot reads, i.e. the trials that both readers reported, those on which they agree for each question with Cohen's kappa, and the readings without a report or that did not search or read to the end."""
    report_count = sum(len(trial.reports) for trial in trials)
    counts: dict[str, object] = {
        "picked_trials": picked_trial_count,
        "readings": reading_count,
        "readings_without_report": reading_count - report_count,
        "readings_not_read_to_end": sum(
            not has_read_to_end_of(report)
            for trial in trials
            for _, report in trial.reports
        ),
        "trials_read_by_both_readers": sum(
            _answer_pair_of(trial, QUESTION_KEYS[0]) is not None for trial in trials
        ),
    }
    for question_key in QUESTION_KEYS:
        pairs = [
            pair
            for trial in trials
            if (pair := _answer_pair_of(trial, question_key)) is not None
        ]
        counts[f"{question_key}_agreeing_trials"] = sum(
            first == second for first, second in pairs
        )
        kappa = cohen_kappa_of(pairs)
        counts[f"{question_key}_kappa"] = "" if kappa is None else round(kappa, 3)
    return counts


def cohen_kappa_of(pairs: Sequence[tuple[str, str]]) -> float | None:
    """Give Cohen's kappa of the answers of two readers, None when there is no pair or chance alone gives full agreement, e.g. when both always answer `no`."""
    if not pairs:
        return None
    observed = sum(first == second for first, second in pairs) / len(pairs)
    first_counts = Counter(first for first, _ in pairs)
    second_counts = Counter(second for _, second in pairs)
    expected = sum(
        first_counts[answer] * second_counts[answer] for answer in first_counts
    ) / (len(pairs) ** 2)
    if expected == 1:
        return None
    return (observed - expected) / (1 - expected)


def _flags_of_answer(
    answer: dict[str, Any],
    question_key: str,
    step_ids: set[int],
    trajectory_steps: Sequence[TrajectoryStep],
    *,
    has_notes: bool,
) -> list[BlindReportFlag]:
    """List the flags of the answer to one question, from its step ids, its quote and its reason."""
    cited_step_ids = answer["step_ids"]
    quote = answer["quote"].strip()
    value = answer["answer"]
    reason = answer["cannot_tell_reason"]
    flags = [
        BlindReportFlag(
            BlindReportFlagKind.UNKNOWN_STEP_ID,
            f"{question_key}.step_ids",
            str(step_id),
        )
        for step_id in cited_step_ids
        if step_id not in step_ids
    ]

    def flag(kind: BlindReportFlagKind, key: str, detail: str = "") -> None:
        flags.append(BlindReportFlag(kind, f"{question_key}.{key}", detail))

    if len(cited_step_ids) > CITED_STEP_ID_LIMIT:
        flag(
            BlindReportFlagKind.STEP_IDS_OVER_LIMIT,
            "step_ids",
            f"{len(cited_step_ids)} step ids",
        )
    if value == BlindComparisonAnswer.YES and not cited_step_ids:
        flag(BlindReportFlagKind.YES_WITHOUT_STEP_IDS, "step_ids")
    if value == BlindComparisonAnswer.YES and not quote:
        flag(BlindReportFlagKind.YES_WITHOUT_QUOTE, "quote")
    if value == BlindComparisonAnswer.NO and (cited_step_ids or quote):
        flag(BlindReportFlagKind.NO_WITH_STEP_IDS_OR_QUOTE, "answer")
    is_cannot_tell = value == BlindComparisonAnswer.CANNOT_TELL
    if is_cannot_tell and reason == CannotTellReason.NOT_APPLICABLE:
        flag(BlindReportFlagKind.CANNOT_TELL_WITHOUT_REASON, "cannot_tell_reason")
    if not is_cannot_tell and reason != CannotTellReason.NOT_APPLICABLE:
        flag(
            BlindReportFlagKind.REASON_WITHOUT_CANNOT_TELL, "cannot_tell_reason", reason
        )
    if is_cannot_tell and reason == CannotTellReason.OTHER and not has_notes:
        flag(BlindReportFlagKind.OTHER_REASON_WITHOUT_NOTES, "cannot_tell_reason")
    if _word_count(quote) >= QUOTE_WORD_LIMIT:
        flag(BlindReportFlagKind.QUOTE_TOO_LONG, "quote", f"{_word_count(quote)} words")
    if quote and not is_quote_in_steps(quote, cited_step_ids, trajectory_steps):
        flag(
            BlindReportFlagKind.QUOTE_NOT_IN_CITED_STEPS,
            "quote",
            " ".join(map(str, cited_step_ids)),
        )
    return flags


def _answer_pair_of(trial: TrialReports, question_key: str) -> tuple[str, str] | None:
    """Give the answers of reader 0 and reader 1 to a question, None unless both reported."""
    reports = dict(trial.reports)
    if not all(reader_index in reports for reader_index in range(READER_COUNT)):
        return None
    first, second = (
        reports[reader_index][question_key]["answer"]
        for reader_index in range(READER_COUNT)
    )
    return (first, second)


def _word_count(text: str) -> int:
    return len(text.split())


if __name__ == "__main__":
    main()
