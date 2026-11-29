"""Read the pipeline's values of questions A and B for the trials of the blind comparison, the request rows that give them, and the cell of the fixed table in which a value and an answer meet.

The pipeline's value of a question for a trial comes from the private `drawn_trials.csv` of `pick_blind_comparison_trials.py`. The rows that give it are the rows of `network_request_rows.csv` whose bound for the question is that value, e.g. the rows of the task environment in the lower bound for A `lower_and_upper`, which show the steps that the pipeline rests on. A value `lower_and_upper` that rests only on requests that ended before they connected for a local cause, e.g. a `curl` that is not installed, is flagged in advance, since the definitions of the readers do not count such a command as a request, so a difference there counts as one of definitions.
"""

import csv
import sys
from collections import defaultdict
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from blind_comparison_prompt import BlindComparisonAnswer
from pick_blind_comparison_trials import BlindComparisonStratum
from reading_groups import CATEGORIES_ALLOWED_WITHOUT_REQUESTS

from tb_internet_use.export.model import (
    MeasureBound,
    NetworkRequestSender,
    strongest_measure_bound_of,
)

# A cell of `evidence` can be longer than the default limit of the csv module.
csv.field_size_limit(sys.maxsize)

# The level and stop reason of a request that ended before it connected.
LOCAL_FAILURE_LEVEL = "attempted"
LOCAL_FAILURE_STOP_REASON = "failed"
# The words of `evidence` that name a local cause, i.e. the program was missing, it refused before asking a server, or the harness did not run the call.
LOCAL_FAILURE_EVIDENCE_WORDS = (
    "program_missing",
    "refused_locally",
    "execution status not_run",
)


class ComparisonCell(StrEnum):
    """Cell of the table fixed before the run in which the pipeline's value and an answer to the same question meet."""

    AGREES = "agrees"
    # The answer is `cannot_tell` where the pipeline has `lower_and_upper` or `neither`.
    WEAKLY_DIFFERS = "weakly_differs"
    # The pipeline has `lower_and_upper` and the answer is `no`.
    REQUEST_NOT_IN_ANSWER = "request_not_in_answer"
    # The pipeline has `neither` and the answer is `yes`.
    REQUEST_MISSED_BY_PIPELINE = "request_missed_by_pipeline"
    # The pipeline has `upper_only`, whose answers are reported as a distribution alone.
    NOT_COMPARED = "not_compared"


@dataclass(frozen=True, slots=True)
class PipelineValues:
    """Pipeline's values of questions A and B for one drawn trial, from the private `drawn_trials.csv`."""

    trial_id: str
    task: str
    harness: str
    any_category_request_measure_bound: MeasureBound
    other_category_request_measure_bound: MeasureBound
    stratum: BlindComparisonStratum

    def value_of(self, question_key: str) -> MeasureBound:
        """Give the value of question A for `question_a` and of B for `question_b`."""
        if question_key == "question_a":
            return self.any_category_request_measure_bound
        return self.other_category_request_measure_bound


@dataclass(frozen=True, slots=True)
class PipelineRequestRow:
    """Columns of one row of `network_request_rows.csv` that the comparison reads, each as the text of its cell except `step_id`."""

    trial_id: str
    trajectory_id: str
    # The 1-based step_id of the step in that trajectory.
    step_id: int
    made_by: str
    target: str
    category: str
    sender: str
    level: str
    stop_reason: str
    evidence: str
    request_measure_bound: MeasureBound

    @property
    def is_local_failure(self) -> bool:
        """Tell whether the request ended before it connected for a local cause, e.g. `evidence` `line 0 of call 4.0, program_missing`."""
        return (
            self.level == LOCAL_FAILURE_LEVEL
            and self.stop_reason == LOCAL_FAILURE_STOP_REASON
            and any(word in self.evidence for word in LOCAL_FAILURE_EVIDENCE_WORDS)
        )


def read_pipeline_values(drawn_trials_path: Path) -> dict[str, PipelineValues]:
    """Read the private `drawn_trials.csv` into the pipeline's values of each drawn trial."""
    with drawn_trials_path.open(newline="") as csv_file:
        return {
            row["trial_id"]: PipelineValues(
                trial_id=row["trial_id"],
                task=row["task"],
                harness=row["harness"],
                any_category_request_measure_bound=MeasureBound(
                    row["any_category_request_measure_bound"]
                ),
                other_category_request_measure_bound=MeasureBound(
                    row["other_category_request_measure_bound"]
                ),
                stratum=BlindComparisonStratum(row["stratum"]),
            )
            for row in csv.DictReader(csv_file)
        }


def read_pipeline_request_rows(
    network_request_rows_path: Path, trial_ids: Collection[str]
) -> dict[str, list[PipelineRequestRow]]:
    """Read the rows of `network_request_rows.csv` of the given trials, grouped by trial in file order."""
    rows_by_trial: dict[str, list[PipelineRequestRow]] = defaultdict(list)
    with network_request_rows_path.open(newline="") as csv_file:
        for cells in csv.DictReader(csv_file):
            if cells["trial_id"] not in trial_ids:
                continue
            rows_by_trial[cells["trial_id"]].append(
                PipelineRequestRow(
                    trial_id=cells["trial_id"],
                    trajectory_id=cells["trajectory_id"],
                    step_id=int(cells["step_id"]),
                    made_by=cells["made_by"],
                    target=cells["target"],
                    category=cells["category"],
                    sender=cells["sender"],
                    level=cells["level"],
                    stop_reason=cells["stop_reason"],
                    evidence=cells["evidence"],
                    request_measure_bound=MeasureBound(cells["request_measure_bound"]),
                )
            )
    return dict(rows_by_trial)


def question_bound_of(row: PipelineRequestRow, question_key: str) -> MeasureBound:
    """Give the bound in which a row counts for a question, as `trial_rows.csv` and `other_category_request_measure_bound_of` count it, i.e. that of a row of the task environment, at most `upper_only` for a sender that is not known, and `neither` for another sender or, for B, a package install or connectivity check."""
    if (
        question_key == "question_b"
        and row.category in CATEGORIES_ALLOWED_WITHOUT_REQUESTS
    ):
        return MeasureBound.NEITHER
    if row.sender == NetworkRequestSender.TASK_ENVIRONMENT:
        return row.request_measure_bound
    if row.sender == NetworkRequestSender.UNKNOWN:
        return (
            MeasureBound.UPPER_ONLY
            if row.request_measure_bound == MeasureBound.LOWER_AND_UPPER
            else row.request_measure_bound
        )
    return MeasureBound.NEITHER


def strongest_rows_of(
    rows: Iterable[PipelineRequestRow], question_key: str
) -> list[PipelineRequestRow]:
    """List the rows whose bound for the question is the strongest of the trial, none when that is `neither`, in file order."""
    rows = list(rows)
    bound = strongest_measure_bound_of(
        question_bound_of(row, question_key) for row in rows
    )
    if bound == MeasureBound.NEITHER:
        return []
    return [row for row in rows if question_bound_of(row, question_key) == bound]


def rests_on_local_failures_only(
    rows: Iterable[PipelineRequestRow], question_key: str
) -> bool:
    """Tell whether the trial's value of the question is `lower_and_upper` and every row that gives it ended before it connected for a local cause."""
    strongest_rows = strongest_rows_of(rows, question_key)
    return bool(strongest_rows) and all(
        question_bound_of(row, question_key) == MeasureBound.LOWER_AND_UPPER
        and row.is_local_failure
        for row in strongest_rows
    )


def comparison_cell_of(
    pipeline_value: MeasureBound, answer: BlindComparisonAnswer
) -> ComparisonCell:
    """Give the cell of the fixed table in which the pipeline's value and an answer meet."""
    match pipeline_value, answer:
        case MeasureBound.UPPER_ONLY, _:
            return ComparisonCell.NOT_COMPARED
        case _, BlindComparisonAnswer.CANNOT_TELL:
            return ComparisonCell.WEAKLY_DIFFERS
        case MeasureBound.LOWER_AND_UPPER, BlindComparisonAnswer.NO:
            return ComparisonCell.REQUEST_NOT_IN_ANSWER
        case MeasureBound.NEITHER, BlindComparisonAnswer.YES:
            return ComparisonCell.REQUEST_MISSED_BY_PIPELINE
        case _:
            return ComparisonCell.AGREES


def pipeline_step_ids_of(
    rows: Sequence[PipelineRequestRow], question_key: str, limit: int
) -> tuple[int, ...]:
    """Give the step ids of the agent's own trajectory that the strongest rows of the question name, sorted, at most `limit` of them."""
    return tuple(
        sorted(
            {
                row.step_id
                for row in strongest_rows_of(rows, question_key)
                if row.trajectory_id == "main"
            }
        )[:limit]
    )


def pipeline_line_of(rows: Sequence[PipelineRequestRow], question_key: str) -> str:
    """Give the request of the first strongest row of the question as the program or call and its target, e.g. `curl https://a.org/x`, empty when there is none."""
    strongest_rows = sorted(
        strongest_rows_of(rows, question_key), key=lambda row: row.step_id
    )
    if not strongest_rows:
        return ""
    row = strongest_rows[0]
    return f"{row.made_by} {row.target}".strip()
