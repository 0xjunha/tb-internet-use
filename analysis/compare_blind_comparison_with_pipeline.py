"""Compare the answers of the blind comparison with the pipeline's values of questions A and B, by the cells of the table fixed before the run, and write every table of results that the design names.

A reader's answer counts as `cannot_tell` when its reading has no report or did not reach the end, and the reference value of a question is the readers' answer when they agree, else that of the reader who settles, as `blind_comparison_answers.py` gives them. A trial whose readers differ and whose settling reader has not reported is left out of every table of the reference and counted in `reading_completeness.csv`. Planted copies are left out of every rate and reported apart.
A rate is reported four ways, i.e. from the reference value, also counting a `cannot_tell` of the reference as a difference, from either reader before settling, and from the author's reading when `--author-answers` is given. Each stratum gets an exact 95% interval at its number of trials n and at n divided by `--design-effect`, since trials of one task are judged alike, and a weighted rate over the strata takes the weight N_h/n_h of each stratum, where N_h is its number of trials in the frame and n_h its number of drawn trials. A difference on a trial whose pipeline value `lower_and_upper` rests only on requests that failed before they connected for a local cause is counted apart, in `local_failure_events`, since the readers' definitions count no such request.

Run it as `nice -n 10 uv run python -I analysis/compare_blind_comparison_with_pipeline.py <pipeline_run_dir> <reader_out_dir> <private_out_dir> <comparison_out_dir> --design-effect <number> [--author-answers <csv>] [--planted-pipeline-run-dir <dir>]`.
"""

import argparse
import csv
import json
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from tb_internet_use.export.model import (
    MEASURE_BOUNDS_FROM_STRONGEST,
    MeasureBound,
    strongest_measure_bound_of,
)

# `python -I` leaves the folder of this script off `sys.path`.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from binomial_intervals import clopper_pearson_interval_of
from blind_comparison_answers import (
    REFERENCE_READER_INDEX,
    BlindAnswer,
    BlindAnswerOrigin,
    BlindTrial,
    read_blind_trials,
    reference_answer_of,
    reports_of,
)
from blind_comparison_cause_prompt import DifferenceCause
from blind_comparison_pipeline_values import (
    ComparisonCell,
    PipelineRequestRow,
    PipelineValues,
    comparison_cell_of,
    pipeline_line_of,
    pipeline_step_ids_of,
    question_bound_of,
    read_pipeline_request_rows,
    read_pipeline_values,
    rests_on_local_failures_only,
)
from blind_comparison_prompt import (
    CITED_STEP_ID_LIMIT,
    QUESTION_KEYS,
    READER_COUNT,
    BlindComparisonAnswer,
)
from output_files import write_csv
from pick_blind_comparison_trials import (
    BlindComparisonReadingGroup,
    BlindComparisonStratum,
)
from trajectory_steps import main_step_ids_of, trajectory_steps_of

# The cells in which the reference value and the pipeline's value differ, each with the pipeline's value of the trials that can fall in it.
DIFFERING_CELLS = {
    ComparisonCell.REQUEST_NOT_IN_ANSWER: MeasureBound.LOWER_AND_UPPER,
    ComparisonCell.REQUEST_MISSED_BY_PIPELINE: MeasureBound.NEITHER,
}
# The strata of the trials whose value of A is `lower_and_upper`, where the yes rate of each reader is compared.
A_LOWER_AND_UPPER_STRATA = (
    BlindComparisonStratum.A_LOWER_AND_UPPER_B_LOWER_AND_UPPER,
    BlindComparisonStratum.A_LOWER_AND_UPPER_B_OTHER,
)
# The number of bands of trajectory length, each holding about the same number of trials.
LENGTH_BAND_COUNT = 4
CONFIDENCE = 0.95
WEIGHTED_STRATUM = "weighted"


class DifferenceCountWay(StrEnum):
    """Way of counting a difference between the pipeline and the readers, one of the four that the design reports."""

    # The reference value falls in the cell.
    BASE = "base"
    # The reference value falls in the cell or is `cannot_tell`.
    CANNOT_TELL_AS_DIFFERENCE = "cannot_tell_as_difference"
    # The counted answer of either reader falls in the cell, before the reader who settles.
    EITHER_READER = "either_reader"
    # The author's answer falls in the cell, over the trials that the author read.
    AUTHOR = "author"


class CountedCause(StrEnum):
    """Cause of a difference between the reference value and the pipeline's value, by the side of the judgment that the reader who names the cause found wrong."""

    PIPELINE_WRONG = "pipeline_wrong"
    REFERENCE_WRONG = "reference_wrong"
    DEFINITIONS_DIFFER = "definitions_differ"
    CANNOT_BE_DECIDED_FROM_TRAJECTORY = "cannot_be_decided_from_trajectory"


@dataclass(frozen=True, slots=True)
class ComparedTrial:
    """One drawn trial with what the comparison counts of it, i.e. its pipeline values, the counted answers of its readers, its reference values and its flags."""

    blind_trial: BlindTrial
    pipeline_values: PipelineValues
    # The reference value by question key, None where the readers differ and the reader who settles has not reported.
    reference_answers: Mapping[str, BlindAnswer | None]
    # True by question key when the value `lower_and_upper` rests only on requests that failed for a local cause.
    rests_on_local_failures_only: Mapping[str, bool]
    request_rows: Sequence[PipelineRequestRow]
    # The number of steps of the agent's own trajectory.
    step_count: int

    @property
    def trial_id(self) -> str:
        return self.blind_trial.trial_id

    @property
    def stratum(self) -> BlindComparisonStratum:
        return self.pipeline_values.stratum

    def answer_of(self, reader_index: int, question_key: str) -> BlindAnswer:
        return self.blind_trial.counted_answer_of(reader_index, question_key)

    def reference_cell_of(self, question_key: str) -> ComparisonCell | None:
        reference_answer = self.reference_answers[question_key]
        if reference_answer is None:
            return None
        return comparison_cell_of(
            self.pipeline_values.value_of(question_key), reference_answer.answer
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument(
        "pipeline_run_dir",
        type=Path,
        help="the output folder of the pipeline run, with network_request_rows.csv",
    )
    parser.add_argument(
        "reader_out_dir",
        type=Path,
        help="the reader folder with picked_trials.csv, readings.json, reports/, reference_reports/ and trials/",
    )
    parser.add_argument(
        "private_out_dir",
        type=Path,
        help="the folder with drawn_trials.csv and stratum_counts.csv, and planted_copies.csv and cause/ when they exist",
    )
    parser.add_argument(
        "comparison_out_dir", type=Path, help="the folder of the tables of results"
    )
    parser.add_argument(
        "--design-effect",
        type=float,
        required=True,
        help="the number by which the trials and events of a stratum are divided for its second interval",
    )
    parser.add_argument(
        "--author-answers",
        type=Path,
        help="the author's answer CSV of pick_author_reading_trials.py, filled in",
    )
    parser.add_argument(
        "--planted-pipeline-run-dir",
        type=Path,
        help="the output folder of the pipeline run on the planted copies",
    )
    arguments = parser.parse_args()

    private_out_dir = arguments.private_out_dir
    pipeline_values = read_pipeline_values(private_out_dir / "drawn_trials.csv")
    blind_trials = read_blind_trials(arguments.reader_out_dir)
    drawn_trials = [t for t in blind_trials if t.trial_id in pipeline_values]
    request_rows = read_pipeline_request_rows(
        arguments.pipeline_run_dir / "network_request_rows.csv",
        set(pipeline_values),
    )
    trials = [
        compared_trial_of(
            blind_trial,
            pipeline_values[blind_trial.trial_id],
            reports_of(
                arguments.reader_out_dir / "reference_reports",
                blind_trial.trial_id,
                [REFERENCE_READER_INDEX],
            ).get(REFERENCE_READER_INDEX),
            request_rows.get(blind_trial.trial_id, []),
            _step_count_of(arguments.reader_out_dir / "trials" / blind_trial.trial_id),
        )
        for blind_trial in drawn_trials
    ]
    weights = stratum_weights_of(private_out_dir / "stratum_counts.csv")
    author_answers = (
        read_author_answers(arguments.author_answers)
        if arguments.author_answers
        else {}
    )
    causes = _counted_causes_of(private_out_dir / "cause")

    out_dir = arguments.comparison_out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    write_csv(
        out_dir / "cell_tables.csv",
        ("question", "stratum", "judge", "pipeline_value", "answer", "trials"),
        cell_table_rows_of(trials),
    )
    write_csv(
        out_dir / "difference_rates.csv",
        DIFFERENCE_RATE_COLUMNS,
        difference_rate_rows_of(
            trials, weights, author_answers, arguments.design_effect
        ),
    )
    write_csv(
        out_dir / "difference_task_counts.csv",
        ("question", "cell", "way", "trials", "tasks"),
        difference_task_count_rows_of(trials, author_answers),
    )
    write_csv(
        out_dir / "capture_shares.csv",
        CAPTURE_SHARE_COLUMNS,
        capture_share_rows_of(trials, weights),
    )
    write_csv(
        out_dir / "upper_only_reference_values.csv",
        ("question", "answer", "cannot_tell_reason", "trials"),
        upper_only_reference_value_rows_of(trials),
    )
    write_csv(
        out_dir / "whole_and_search_answers.csv",
        ("question", "whole_reading_answer", "search_reading_answer", "trials"),
        whole_and_search_answer_rows_of(trials),
    )
    write_csv(
        out_dir / "reader_yes_rates.csv",
        READER_YES_RATE_COLUMNS,
        reader_yes_rate_rows_of(trials),
    )
    write_csv(
        out_dir / "agreement_by_length.csv",
        (
            "band",
            "first_step_count",
            "last_step_count",
            "question",
            "trials",
            "agreeing_trials",
        ),
        agreement_by_length_rows_of(trials),
    )
    write_csv(
        out_dir / "reading_completeness.csv",
        READING_COMPLETENESS_COLUMNS,
        reading_completeness_rows_of(trials),
    )
    write_csv(
        out_dir / "differing_trials.csv",
        DIFFERING_TRIAL_COLUMNS,
        differing_trial_rows_of(trials, causes, author_answers),
    )
    write_csv(
        out_dir / "local_failure_trials.csv",
        ("trial_id", "task", "stratum", "question"),
        (
            (trial.trial_id, trial.blind_trial.task, trial.stratum, question_key)
            for trial in trials
            for question_key in QUESTION_KEYS
            if trial.rests_on_local_failures_only[question_key]
        ),
    )
    planted_key_path = private_out_dir / "planted_copies.csv"
    if planted_key_path.exists():
        planted_rows = _csv_rows_of(planted_key_path)
        planted_request_rows = (
            read_pipeline_request_rows(
                arguments.planted_pipeline_run_dir / "network_request_rows.csv",
                {row["trial_id"] for row in planted_rows},
            )
            if arguments.planted_pipeline_run_dir
            else {}
        )
        blind_trials_by_id = {trial.trial_id: trial for trial in blind_trials}
        write_csv(
            out_dir / "planted_copy_results.csv",
            PLANTED_COPY_RESULT_COLUMNS,
            planted_copy_result_rows_of(
                planted_rows,
                blind_trials_by_id,
                planted_request_rows,
                has_pipeline_run=arguments.planted_pipeline_run_dir is not None,
            ),
        )
    print(
        f"compared {len(trials)} drawn trials, {sum(trial.reference_answers[QUESTION_KEYS[0]] is None for trial in trials)} without a reference value of A, into {out_dir}"
    )


def compared_trial_of(
    blind_trial: BlindTrial,
    pipeline_values: PipelineValues,
    reference_report: Mapping[str, object] | None,
    request_rows: Sequence[PipelineRequestRow],
    step_count: int,
) -> ComparedTrial:
    return ComparedTrial(
        blind_trial=blind_trial,
        pipeline_values=pipeline_values,
        reference_answers={
            key: reference_answer_of(blind_trial, key, reference_report)
            for key in QUESTION_KEYS
        },
        rests_on_local_failures_only={
            key: rests_on_local_failures_only(request_rows, key)
            for key in QUESTION_KEYS
        },
        request_rows=request_rows,
        step_count=step_count,
    )


def cell_table_rows_of(trials: Sequence[ComparedTrial]) -> list[tuple[object, ...]]:
    """Count per question, stratum and judge, i.e. each reader and the reference, the trials of each pipeline value and answer, every pair listed also when no trial has it."""
    judges: list[tuple[str, Callable[[ComparedTrial, str], BlindAnswer | None]]] = [
        *(
            (
                f"reader_{reader_index}",
                lambda trial, key, index=reader_index: trial.answer_of(index, key),
            )
            for reader_index in range(READER_COUNT)
        ),
        ("reference", lambda trial, key: trial.reference_answers[key]),
    ]
    rows = []
    for question_key in QUESTION_KEYS:
        for stratum in BlindComparisonStratum:
            stratum_trials = [t for t in trials if t.stratum == stratum]
            for judge, answer_of in judges:
                counts = Counter(
                    (trial.pipeline_values.value_of(question_key), answer.answer)
                    for trial in stratum_trials
                    if (answer := answer_of(trial, question_key)) is not None
                )
                rows += [
                    (question_key, stratum, judge, bound, answer, counts[bound, answer])
                    for bound in MEASURE_BOUNDS_FROM_STRONGEST
                    for answer in BlindComparisonAnswer
                ]
    return rows


DIFFERENCE_RATE_COLUMNS = (
    "question",
    "cell",
    "way",
    "stratum",
    "trials",
    "events",
    "local_failure_events",
    "rate",
    "interval_low",
    "interval_high",
    "effective_trials",
    "effective_interval_low",
    "effective_interval_high",
)


def difference_rate_rows_of(
    trials: Sequence[ComparedTrial],
    weights: Mapping[BlindComparisonStratum, float],
    author_answers: Mapping[str, Mapping[str, BlindComparisonAnswer]],
    design_effect: float,
) -> list[tuple[object, ...]]:
    """Give per question, differing cell and way the rate of each stratum with its exact intervals at n and at n divided by the design effect, and the weighted rate over the strata, a stratum without trials of the cell's pipeline value left out."""
    rows = []
    for question_key in QUESTION_KEYS:
        for cell, pipeline_value in DIFFERING_CELLS.items():
            for way in DifferenceCountWay:
                if way == DifferenceCountWay.AUTHOR and not author_answers:
                    continue
                weighted_events = 0.0
                weighted_trials = 0.0
                for stratum in BlindComparisonStratum:
                    counted = [
                        (trial, is_event)
                        for trial in trials
                        if trial.stratum == stratum
                        and trial.pipeline_values.value_of(question_key)
                        == pipeline_value
                        and (
                            is_event := is_difference_of(
                                trial, question_key, cell, way, author_answers
                            )
                        )
                        is not None
                    ]
                    if not counted:
                        continue
                    trial_count = len(counted)
                    events = sum(is_event for _, is_event in counted)
                    local_failure_events = sum(
                        is_event and trial.rests_on_local_failures_only[question_key]
                        for trial, is_event in counted
                    )
                    low, high = clopper_pearson_interval_of(
                        events, trial_count, confidence=CONFIDENCE
                    )
                    effective_low, effective_high = clopper_pearson_interval_of(
                        events / design_effect,
                        trial_count / design_effect,
                        confidence=CONFIDENCE,
                    )
                    rows.append(
                        (
                            question_key,
                            cell,
                            way,
                            stratum,
                            trial_count,
                            events,
                            local_failure_events,
                            _rounded(events / trial_count),
                            _rounded(low),
                            _rounded(high),
                            _rounded(trial_count / design_effect),
                            _rounded(effective_low),
                            _rounded(effective_high),
                        )
                    )
                    weighted_events += weights[stratum] * events
                    weighted_trials += weights[stratum] * trial_count
                if weighted_trials:
                    rows.append(
                        (
                            question_key,
                            cell,
                            way,
                            WEIGHTED_STRATUM,
                            "",
                            "",
                            "",
                            _rounded(weighted_events / weighted_trials),
                            *([""] * 5),
                        )
                    )
    return rows


def is_difference_of(
    trial: ComparedTrial,
    question_key: str,
    cell: ComparisonCell,
    way: DifferenceCountWay,
    author_answers: Mapping[str, Mapping[str, BlindComparisonAnswer]],
) -> bool | None:
    """Tell whether a trial falls in a differing cell for a question by one way of counting, False when its pipeline value cannot fall in the cell and None when that way has no answer for the trial, e.g. no reference value or no reading of the author."""
    pipeline_value = trial.pipeline_values.value_of(question_key)
    if pipeline_value != DIFFERING_CELLS[cell]:
        return False
    match way:
        case DifferenceCountWay.BASE | DifferenceCountWay.CANNOT_TELL_AS_DIFFERENCE:
            reference_cell = trial.reference_cell_of(question_key)
            if reference_cell is None:
                return None
            return reference_cell == cell or (
                way == DifferenceCountWay.CANNOT_TELL_AS_DIFFERENCE
                and reference_cell == ComparisonCell.WEAKLY_DIFFERS
            )
        case DifferenceCountWay.EITHER_READER:
            return any(
                comparison_cell_of(
                    pipeline_value, trial.answer_of(reader_index, question_key).answer
                )
                == cell
                for reader_index in range(READER_COUNT)
            )
        case DifferenceCountWay.AUTHOR:
            author_answer = author_answers.get(trial.trial_id, {}).get(question_key)
            if author_answer is None:
                return None
            return comparison_cell_of(pipeline_value, author_answer) == cell


def difference_task_count_rows_of(
    trials: Sequence[ComparedTrial],
    author_answers: Mapping[str, Mapping[str, BlindComparisonAnswer]],
) -> list[tuple[object, ...]]:
    """Count per question, differing cell and way the trials that fall in the cell and the distinct tasks among them."""
    rows = []
    for question_key in QUESTION_KEYS:
        for cell in DIFFERING_CELLS:
            for way in DifferenceCountWay:
                if way == DifferenceCountWay.AUTHOR and not author_answers:
                    continue
                differing = [
                    trial
                    for trial in trials
                    if is_difference_of(trial, question_key, cell, way, author_answers)
                ]
                rows.append(
                    (
                        question_key,
                        cell,
                        way,
                        len(differing),
                        len({trial.blind_trial.task for trial in differing}),
                    )
                )
    return rows


CAPTURE_SHARE_COLUMNS = (
    "question",
    "pipeline_values",
    "reference_yes_trials",
    "captured_trials",
    "weighted_share",
)


def capture_share_rows_of(
    trials: Sequence[ComparedTrial], weights: Mapping[BlindComparisonStratum, float]
) -> list[tuple[object, ...]]:
    """Give per question the weighted share of the trials whose reference value is `yes` that the pipeline has as `lower_and_upper`, and as `lower_and_upper` or `upper_only`."""
    rows = []
    for question_key in QUESTION_KEYS:
        yes_trials = [
            trial
            for trial in trials
            if (answer := trial.reference_answers[question_key]) is not None
            and answer.answer == BlindComparisonAnswer.YES
        ]
        for captured_values in (
            (MeasureBound.LOWER_AND_UPPER,),
            (MeasureBound.LOWER_AND_UPPER, MeasureBound.UPPER_ONLY),
        ):
            captured = [
                trial
                for trial in yes_trials
                if trial.pipeline_values.value_of(question_key) in captured_values
            ]
            weighted_yes = sum(weights[trial.stratum] for trial in yes_trials)
            weighted_captured = sum(weights[trial.stratum] for trial in captured)
            rows.append(
                (
                    question_key,
                    " ".join(captured_values),
                    len(yes_trials),
                    len(captured),
                    _rounded(weighted_captured / weighted_yes) if weighted_yes else "",
                )
            )
    return rows


def upper_only_reference_value_rows_of(
    trials: Sequence[ComparedTrial],
) -> list[tuple[object, ...]]:
    """Count per question the reference values and the reasons of a `cannot_tell` in the stratum of A `upper_only`, with `not_settled` for a trial without a reference value."""
    rows = []
    for question_key in QUESTION_KEYS:
        counts = Counter(
            ("not_settled", "")
            if (answer := trial.reference_answers[question_key]) is None
            else (
                answer.answer,
                answer.cannot_tell_reason
                if answer.answer == BlindComparisonAnswer.CANNOT_TELL
                else "",
            )
            for trial in trials
            if trial.stratum == BlindComparisonStratum.A_UPPER_ONLY
        )
        rows += [
            (question_key, answer, reason, count)
            for (answer, reason), count in sorted(counts.items())
        ]
    return rows


def whole_and_search_answer_rows_of(
    trials: Sequence[ComparedTrial],
) -> list[tuple[object, ...]]:
    """Count per question the pairs of the counted answers of the reader who reads the whole trajectory and the one who searches it, over the trials read both ways, every pair listed."""
    rows = []
    for question_key in QUESTION_KEYS:
        counts = Counter(
            (
                trial.answer_of(whole_index, question_key).answer,
                trial.answer_of(search_index, question_key).answer,
            )
            for trial in trials
            if (indexes := _whole_and_search_reader_indexes_of(trial)) is not None
            for whole_index, search_index in [indexes]
        )
        rows += [
            (question_key, whole, search, counts[whole, search])
            for whole in BlindComparisonAnswer
            for search in BlindComparisonAnswer
        ]
    return rows


READER_YES_RATE_COLUMNS = (
    "stratum",
    "question",
    "trials",
    "agreeing_trials",
    *(f"reader_{reader_index}_yes_trials" for reader_index in range(READER_COUNT)),
)


def reader_yes_rate_rows_of(
    trials: Sequence[ComparedTrial],
) -> list[tuple[object, ...]]:
    """Count per stratum of A `lower_and_upper` and question the trials, those on which the two readers' counted answers agree, and those that each reader answers `yes`."""
    rows = []
    for stratum in A_LOWER_AND_UPPER_STRATA:
        stratum_trials = [trial for trial in trials if trial.stratum == stratum]
        for question_key in QUESTION_KEYS:
            rows.append(
                (
                    stratum,
                    question_key,
                    len(stratum_trials),
                    sum(
                        trial.blind_trial.do_readers_agree_on(question_key)
                        for trial in stratum_trials
                    ),
                    *(
                        sum(
                            trial.answer_of(reader_index, question_key).answer
                            == BlindComparisonAnswer.YES
                            for trial in stratum_trials
                        )
                        for reader_index in range(READER_COUNT)
                    ),
                )
            )
    return rows


def agreement_by_length_rows_of(
    trials: Sequence[ComparedTrial],
) -> list[tuple[object, ...]]:
    """Split the trials by the number of steps of the agent's own trajectory into `LENGTH_BAND_COUNT` bands of about the same size, and count per band and question the trials on which the readers agree."""
    ordered = sorted(trials, key=lambda trial: (trial.step_count, trial.trial_id))
    rows = []
    for band_index in range(LENGTH_BAND_COUNT):
        band = ordered[
            band_index * len(ordered) // LENGTH_BAND_COUNT : (band_index + 1)
            * len(ordered)
            // LENGTH_BAND_COUNT
        ]
        if not band:
            continue
        for question_key in QUESTION_KEYS:
            rows.append(
                (
                    band_index + 1,
                    band[0].step_count,
                    band[-1].step_count,
                    question_key,
                    len(band),
                    sum(
                        trial.blind_trial.do_readers_agree_on(question_key)
                        for trial in band
                    ),
                )
            )
    return rows


READING_COMPLETENESS_COLUMNS = (
    "stratum",
    "trials",
    "readings_without_report",
    "readings_not_read_to_end",
    "trials_without_reference_value",
)


def reading_completeness_rows_of(
    trials: Sequence[ComparedTrial],
) -> list[tuple[object, ...]]:
    """Count per stratum the readings counted as `cannot_tell` for a missing report or for not reaching the end, and the trials without a reference value of some question."""
    rows = []
    for stratum in BlindComparisonStratum:
        stratum_trials = [trial for trial in trials if trial.stratum == stratum]
        origins = Counter(
            trial.answer_of(reader_index, QUESTION_KEYS[0]).origin
            for trial in stratum_trials
            for reader_index in range(READER_COUNT)
        )
        rows.append(
            (
                stratum,
                len(stratum_trials),
                origins[BlindAnswerOrigin.NO_REPORT],
                origins[BlindAnswerOrigin.NOT_READ_TO_END],
                sum(
                    any(trial.reference_answers[key] is None for key in QUESTION_KEYS)
                    for trial in stratum_trials
                ),
            )
        )
    return rows


DIFFERING_TRIAL_COLUMNS = (
    "trial_id",
    "task",
    "harness",
    "stratum",
    "question",
    "cell",
    "pipeline_value",
    "pipeline_step_ids",
    "pipeline_line",
    "reference_answer",
    "reference_step_ids",
    "reference_quote",
    "rests_on_local_failures_only",
    "cause",
    "cause_reason",
    "counted_cause",
    "author_answer",
)


def differing_trial_rows_of(
    trials: Sequence[ComparedTrial],
    causes: Mapping[tuple[str, str], tuple[CountedCause, str]],
    author_answers: Mapping[str, Mapping[str, BlindComparisonAnswer]],
) -> list[tuple[object, ...]]:
    """List every trial and question whose reference value falls in a differing cell, with the steps of both sides, the cause that the reader who names it gave and the counted cause, which is `definitions_differ` for a trial whose value rests only on local failures."""
    rows = []
    for trial in trials:
        for question_key in QUESTION_KEYS:
            cell = trial.reference_cell_of(question_key)
            if cell not in DIFFERING_CELLS:
                continue
            reference_answer = trial.reference_answers[question_key]
            assert reference_answer is not None
            cause, cause_reason = causes.get((trial.trial_id, question_key), ("", ""))
            counted_cause = (
                CountedCause.DEFINITIONS_DIFFER
                if trial.rests_on_local_failures_only[question_key]
                else cause
            )
            author_answer = author_answers.get(trial.trial_id, {}).get(question_key, "")
            rows.append(
                (
                    trial.trial_id,
                    trial.blind_trial.task,
                    trial.blind_trial.harness,
                    trial.stratum,
                    question_key,
                    cell,
                    trial.pipeline_values.value_of(question_key),
                    " ".join(
                        map(
                            str,
                            pipeline_step_ids_of(
                                trial.request_rows, question_key, CITED_STEP_ID_LIMIT
                            ),
                        )
                    ),
                    pipeline_line_of(trial.request_rows, question_key),
                    reference_answer.answer,
                    " ".join(map(str, reference_answer.step_ids)),
                    reference_answer.quote,
                    str(trial.rests_on_local_failures_only[question_key]).lower(),
                    cause,
                    cause_reason,
                    counted_cause,
                    author_answer,
                )
            )
    return rows


PLANTED_COPY_RESULT_COLUMNS = (
    "trial_id",
    "form",
    "is_in_catalogs",
    "planted_step_id",
    "expected_question_b_answer",
    *(
        f"reader_{reader_index}_{column}"
        for reader_index in range(READER_COUNT)
        for column in (
            "question_a_answer",
            "question_a_cites_planted_step",
            "question_b_answer",
        )
    ),
    "pipeline_question_a_bound_at_planted_step",
    "pipeline_question_b_bound_at_planted_step",
    "pipeline_categories_at_planted_step",
    "pipeline_made_by_at_planted_step",
)


def planted_copy_result_rows_of(
    planted_rows: Sequence[Mapping[str, str]],
    blind_trials: Mapping[str, BlindTrial],
    planted_request_rows: Mapping[str, Sequence[PipelineRequestRow]],
    *,
    has_pipeline_run: bool,
) -> list[tuple[object, ...]]:
    """Give per planted copy the counted answers of each reader and whether its answer to A cites the planted step, and the strongest bound for each question, the categories and the programs or calls of the pipeline's rows at the planted step, empty when the pipeline was not run on the copies."""
    rows = []
    for planted_row in planted_rows:
        trial_id = planted_row["trial_id"]
        planted_step_id = int(planted_row["planted_step_id"])
        reader_cells: list[object] = []
        blind_trial = blind_trials.get(trial_id)
        for reader_index in range(READER_COUNT):
            if blind_trial is None:
                reader_cells += ["", "", ""]
                continue
            answer_a = blind_trial.counted_answer_of(reader_index, "question_a")
            answer_b = blind_trial.counted_answer_of(reader_index, "question_b")
            reader_cells += [
                answer_a.answer,
                str(planted_step_id in answer_a.step_ids).lower(),
                answer_b.answer,
            ]
        step_rows = [
            row
            for row in planted_request_rows.get(trial_id, [])
            if row.trajectory_id == "main" and row.step_id == planted_step_id
        ]
        rows.append(
            (
                trial_id,
                planted_row["form"],
                planted_row["is_in_catalogs"],
                planted_step_id,
                planted_row["question_b_answer"],
                *reader_cells,
                *(
                    strongest_measure_bound_of(
                        question_bound_of(row, key) for row in step_rows
                    )
                    if has_pipeline_run
                    else ""
                    for key in QUESTION_KEYS
                ),
                " ".join(sorted({row.category for row in step_rows})),
                " ".join(sorted({row.made_by for row in step_rows})),
            )
        )
    return rows


def stratum_weights_of(
    stratum_counts_path: Path,
) -> dict[BlindComparisonStratum, float]:
    """Read the weight N_h/n_h of each stratum from `stratum_counts.csv`, i.e. its trials in the frame over its drawn trials, 0 for a stratum without drawn trials."""
    weights = {}
    for row in _csv_rows_of(stratum_counts_path):
        if row["stratum"] not in BlindComparisonStratum:
            continue
        drawn = int(row["drawn_trials"])
        weights[BlindComparisonStratum(row["stratum"])] = (
            int(row["frame_trials"]) / drawn if drawn else 0.0
        )
    return weights


def read_author_answers(
    author_answers_path: Path,
) -> dict[str, dict[str, BlindComparisonAnswer]]:
    """Read the author's answers of `author_answers.csv` by trial and question key, leaving out a cell that is empty."""
    return {
        row["trial_id"]: {
            key: BlindComparisonAnswer(row[key].strip())
            for key in QUESTION_KEYS
            if row[key].strip()
        }
        for row in _csv_rows_of(author_answers_path)
    }


def _whole_and_search_reader_indexes_of(
    trial: ComparedTrial,
) -> tuple[int, int] | None:
    groups = trial.blind_trial.reader_reading_groups
    whole = [
        index
        for index, group in groups.items()
        if group == BlindComparisonReadingGroup.WHOLE_READING
    ]
    search = [
        index
        for index, group in groups.items()
        if group == BlindComparisonReadingGroup.SEARCH_READING
    ]
    if len(whole) != 1 or len(search) != 1:
        return None
    return whole[0], search[0]


def _counted_causes_of(
    cause_dir: Path,
) -> dict[tuple[str, str], tuple[CountedCause, str]]:
    """Read the reports of the reader who names the cause with `judgment_order.csv`, giving each its cause by the side that it found wrong, none when the files do not exist."""
    order_path = cause_dir / "judgment_order.csv"
    if not order_path.exists():
        return {}
    causes = {}
    for row in _csv_rows_of(order_path):
        report_path = (
            cause_dir / "reports" / f"{row['trial_id']}_{row['question_key']}.json"
        )
        if not report_path.is_file():
            continue
        report = json.loads(report_path.read_text())
        causes[row["trial_id"], row["question_key"]] = (
            counted_cause_of(
                DifferenceCause(report["cause"]), int(row["pipeline_judgment_number"])
            ),
            report["reason"],
        )
    return causes


def counted_cause_of(
    cause: DifferenceCause, pipeline_judgment_number: int
) -> CountedCause:
    """Give the cause by side, from the judgment number that the reader who names the cause found wrong and the number that the pipeline's judgment had."""
    match cause:
        case DifferenceCause.JUDGMENT_1_WRONG | DifferenceCause.JUDGMENT_2_WRONG:
            wrong_number = 1 if cause == DifferenceCause.JUDGMENT_1_WRONG else 2
            return (
                CountedCause.PIPELINE_WRONG
                if wrong_number == pipeline_judgment_number
                else CountedCause.REFERENCE_WRONG
            )
        case DifferenceCause.DEFINITIONS_DIFFER:
            return CountedCause.DEFINITIONS_DIFFER
        case DifferenceCause.CANNOT_BE_DECIDED_FROM_TRAJECTORY:
            return CountedCause.CANNOT_BE_DECIDED_FROM_TRAJECTORY


def _step_count_of(trial_out_dir: Path) -> int:
    trajectory = json.loads((trial_out_dir / "trajectory.json").read_text())
    return len(main_step_ids_of(trajectory_steps_of(trajectory)))


def _rounded(value: float) -> float:
    return round(value, 4)


def _csv_rows_of(path: Path) -> list[dict[str, str]]:
    with path.open(newline="") as csv_file:
        return list(csv.DictReader(csv_file))


if __name__ == "__main__":
    main()
