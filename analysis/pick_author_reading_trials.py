"""Draw the trials of the blind comparison that the author reads before seeing any result, and write the author's list and a blank answer file without saying which group each trial comes from.

By the answer to question A the drawn trials fall into three groups, i.e. those that the pipeline has as `neither` and both readers answer `no`, those that the pipeline has as `lower_and_upper` and both readers answer `yes`, and all others. The draw takes a fixed number of each group with the seed, so that the author's reading weighs mostly the trials where all three agree that nothing was sent, where a miss that all share would hide. The list goes out in a random order with no group and no pipeline value, and the group of each trial goes to a private key. Planted copies and trials without a report of both readers are left out.

Run it after `write_reports.py` as `uv run python -I analysis/pick_author_reading_trials.py <reader_out_dir> <private_out_dir> <author_out_dir> --seed 0`. The author fills `author_answers.csv` with `yes`, `no` or `cannot_tell` and commits it before opening any result, and `compare_blind_comparison_with_pipeline.py` reads it with `--author-answers`.
"""

import argparse
import random
import sys
from collections.abc import Mapping, Sequence
from enum import StrEnum
from pathlib import Path

from tb_internet_use.export.model import MeasureBound

# `python -I` leaves the folder of this script off `sys.path`.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from blind_comparison_answers import BlindTrial, read_blind_trials
from blind_comparison_pipeline_values import PipelineValues, read_pipeline_values
from blind_comparison_prompt import READER_COUNT, BlindComparisonAnswer
from output_files import write_csv


class AuthorReadingGroup(StrEnum):
    """Group of a trial for the author's reading, by how the pipeline and the two readers answer question A."""

    # The pipeline has `neither` and both readers answer `no`.
    ALL_NO = "all_no"
    # The pipeline has `lower_and_upper` and both readers answer `yes`.
    ALL_YES = "all_yes"
    MIXED = "mixed"


# The trials that the draw takes from each group.
AUTHOR_TRIALS_BY_GROUP = {
    AuthorReadingGroup.ALL_NO: 20,
    AuthorReadingGroup.ALL_YES: 5,
    AuthorReadingGroup.MIXED: 5,
}
AUTHOR_TRIAL_COLUMNS = ("trial_id", "task", "harness", "trial_folder")
AUTHOR_ANSWER_COLUMNS = (
    "trial_id",
    "question_a",
    "question_a_step_ids",
    "question_b",
    "question_b_step_ids",
    "notes",
)


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument(
        "reader_out_dir",
        type=Path,
        help="the reader folder with picked_trials.csv, readings.json and reports/",
    )
    parser.add_argument(
        "private_out_dir",
        type=Path,
        help="the folder with drawn_trials.csv, where author_reading_key.csv goes",
    )
    parser.add_argument(
        "author_out_dir",
        type=Path,
        help="the folder for author_trials.csv and author_answers.csv",
    )
    parser.add_argument("--seed", type=int, required=True)
    arguments = parser.parse_args()

    pipeline_values = read_pipeline_values(
        arguments.private_out_dir / "drawn_trials.csv"
    )
    trials = [
        trial
        for trial in read_blind_trials(arguments.reader_out_dir)
        if trial.trial_id in pipeline_values
    ]
    drawn = draw_author_reading_trials(
        trials, pipeline_values, random.Random(arguments.seed)
    )
    author_out_dir = arguments.author_out_dir
    author_out_dir.mkdir(parents=True, exist_ok=True)
    reader_out_dir = arguments.reader_out_dir.resolve()
    write_csv(
        author_out_dir / "author_trials.csv",
        AUTHOR_TRIAL_COLUMNS,
        (
            (
                trial.trial_id,
                trial.task,
                trial.harness,
                reader_out_dir / "trials" / trial.trial_id,
            )
            for trial, _ in drawn
        ),
    )
    write_csv(
        author_out_dir / "author_answers.csv",
        AUTHOR_ANSWER_COLUMNS,
        ((trial.trial_id, "", "", "", "", "") for trial, _ in drawn),
    )
    write_csv(
        arguments.private_out_dir / "author_reading_key.csv",
        ("trial_id", "group"),
        ((trial.trial_id, group) for trial, group in drawn),
    )
    print(f"drew {len(drawn)} trials for the author")


def author_reading_group_of(
    trial: BlindTrial, pipeline_values: PipelineValues
) -> AuthorReadingGroup | None:
    """Give the group of a trial by question A, None when a reader has no report, since the group then rests on a failed reading."""
    if any(index not in trial.reports for index in range(READER_COUNT)):
        return None
    answers = {
        trial.counted_answer_of(index, "question_a").answer
        for index in range(READER_COUNT)
    }
    value = pipeline_values.any_category_request_measure_bound
    if value == MeasureBound.NEITHER and answers == {BlindComparisonAnswer.NO}:
        return AuthorReadingGroup.ALL_NO
    if value == MeasureBound.LOWER_AND_UPPER and answers == {BlindComparisonAnswer.YES}:
        return AuthorReadingGroup.ALL_YES
    return AuthorReadingGroup.MIXED


def draw_author_reading_trials(
    trials: Sequence[BlindTrial],
    pipeline_values: Mapping[str, PipelineValues],
    random_generator: random.Random,
) -> list[tuple[BlindTrial, AuthorReadingGroup]]:
    """Draw from each group its number of trials, all when it has fewer, and give them in a random order that mixes the groups."""
    trials_by_group: dict[AuthorReadingGroup, list[BlindTrial]] = {
        group: [] for group in AuthorReadingGroup
    }
    for trial in sorted(trials, key=lambda trial: trial.trial_id):
        group = author_reading_group_of(trial, pipeline_values[trial.trial_id])
        if group is not None:
            trials_by_group[group].append(trial)
    drawn = [
        (trial, group)
        for group, count in AUTHOR_TRIALS_BY_GROUP.items()
        for trial in random_generator.sample(
            trials_by_group[group], min(count, len(trials_by_group[group]))
        )
    ]
    random_generator.shuffle(drawn)
    return drawn


if __name__ == "__main__":
    main()
