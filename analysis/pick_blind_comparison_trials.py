"""Draw the trials of the blind comparison from the rows of a pipeline run, so that readers who see no pipeline value judge them and their answers can be compared with the pipeline later.

The frame is every readable trial that no excluded list names, e.g. the trials looked at while the rules were changed. Each trial gets the pipeline's value of question A, its `any_category_request_measure_bound`, and of question B, its `other_category_request_measure_bound`, which the spreadsheet counts as the trials with a request other than a package install or a connectivity check. The pilot draw takes the same number of trials for each value of A, and the main draw a number per stratum of A and B. Within a group the draw goes round the tasks in a random order, one random trial of each task per round, so that no task fills a group. In the main draw, `MAIN_WHOLE_READING_TRIALS` random trials of the stratum of A `neither` are read by one reader who reads the whole trajectory and one who searches it, and all other trials by two readers who search it. The readers get a list without pipeline values in a random order, and the values, strata and the frame go to a folder that readers never read.

Run it as `uv run python -I analysis/pick_blind_comparison_trials.py <pipeline_run_dir> <reader_out_dir> <private_out_dir> --excluded-trial-lists <path> [<path> ...] --draw pilot --seed 0`.
"""

import argparse
import csv
import random
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from tb_internet_use.export.model import (
    MeasureBound,
    NetworkRequestSender,
    strongest_measure_bound_of,
)

# `python -I` leaves the folder of this script off `sys.path`.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from output_files import write_csv
from pipeline_rows import TrialFacts, read_trial_facts
from reading_groups import CATEGORIES_ALLOWED_WITHOUT_REQUESTS


class BlindComparisonReadingGroup(StrEnum):
    """Way in which a reader of the blind comparison reads its trial, which sets its prompt and schema, or in which the readers of a trial read it."""

    # The reader searches the dump with a list of search terms and its own, the way of both readers of most trials.
    SEARCH_READING = "search_reading"
    # The reader reads the dump from its first step to its last without relying on search terms.
    WHOLE_READING = "whole_reading"
    # Of the readers of a trial, reader 0 reads it whole and reader 1 searches it, so that the two ways meet on the same trials.
    WHOLE_AND_SEARCH_READING = "whole_and_search_reading"


class BlindComparisonStratum(StrEnum):
    """Stratum of the main draw by the pipeline's values of questions A and B, which do not overlap."""

    A_LOWER_AND_UPPER_B_LOWER_AND_UPPER = "a_lower_and_upper_b_lower_and_upper"
    # B is `upper_only` or `neither`.
    A_LOWER_AND_UPPER_B_OTHER = "a_lower_and_upper_b_other"
    A_UPPER_ONLY = "a_upper_only"
    A_NEITHER = "a_neither"


class BlindComparisonDraw(StrEnum):
    """Draw of the blind comparison, i.e. the pilot that tests the prompt or the main draw."""

    PILOT = "pilot"
    MAIN = "main"


# The pilot draws this many trials for each value of A.
PILOT_TRIALS_PER_A_VALUE = 10
# The trials that the main draw takes from each stratum.
MAIN_TRIALS_BY_STRATUM = {
    BlindComparisonStratum.A_LOWER_AND_UPPER_B_LOWER_AND_UPPER: 80,
    BlindComparisonStratum.A_LOWER_AND_UPPER_B_OTHER: 100,
    BlindComparisonStratum.A_UPPER_ONLY: 60,
    BlindComparisonStratum.A_NEITHER: 100,
}
# The trials of the main draw from the stratum `A_NEITHER` that get `WHOLE_AND_SEARCH_READING`, since the only reading that relies on no search term is meant for trials where the pipeline found no request.
MAIN_WHOLE_READING_TRIALS = 30
# The columns of the `picked_trials.csv` that readers may see, which hold no pipeline value.
PICKED_TRIAL_COLUMNS = (
    "trial_id",
    "task",
    "harness",
    "model",
    "reward",
    "reading_group",
)
FRAME_TRIAL_COLUMNS = (
    "trial_id",
    "task",
    "harness",
    "model",
    "reward",
    "any_category_request_measure_bound",
    "other_category_request_measure_bound",
    "stratum",
)
DRAWN_TRIAL_COLUMNS = (*FRAME_TRIAL_COLUMNS, "draw", "reading_group")
STRATUM_COUNT_COLUMNS = ("stratum", "frame_trials", "excluded_trials", "drawn_trials")


@dataclass(frozen=True, slots=True)
class BlindComparisonTrial:
    """Readable trial of a pipeline run with the pipeline's values of questions A and B, from which the blind comparison draws."""

    facts: TrialFacts
    # The pipeline's value of question A, from `trial_rows.csv`.
    any_category_request_measure_bound: MeasureBound
    # The pipeline's value of question B, given by `other_category_request_measure_bound_of`.
    other_category_request_measure_bound: MeasureBound

    @property
    def stratum(self) -> BlindComparisonStratum:
        match self.any_category_request_measure_bound:
            case MeasureBound.LOWER_AND_UPPER:
                if (
                    self.other_category_request_measure_bound
                    == MeasureBound.LOWER_AND_UPPER
                ):
                    return BlindComparisonStratum.A_LOWER_AND_UPPER_B_LOWER_AND_UPPER
                return BlindComparisonStratum.A_LOWER_AND_UPPER_B_OTHER
            case MeasureBound.UPPER_ONLY:
                return BlindComparisonStratum.A_UPPER_ONLY
            case MeasureBound.NEITHER:
                return BlindComparisonStratum.A_NEITHER


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument(
        "pipeline_run_dir",
        type=Path,
        help="the output folder of a pipeline run, with trial_rows.csv and trial_category_measure_rows.csv",
    )
    parser.add_argument(
        "reader_out_dir",
        type=Path,
        help="the folder for picked_trials.csv and the materials of the readers",
    )
    parser.add_argument(
        "private_out_dir",
        type=Path,
        help="the folder for the pipeline values, strata and frame, which readers never read",
    )
    parser.add_argument(
        "--excluded-trial-lists",
        type=Path,
        nargs="+",
        default=[],
        help="files of trial ids to leave out, a CSV with a trial_id column or a text of one id per line, where a line may go on after a tab and a line starting with # is a comment",
    )
    parser.add_argument(
        "--draw",
        type=BlindComparisonDraw,
        choices=list(BlindComparisonDraw),
        required=True,
    )
    parser.add_argument("--seed", type=int, required=True)
    arguments = parser.parse_args()

    reader_out_dir = arguments.reader_out_dir.resolve()
    private_out_dir = arguments.private_out_dir.resolve()
    if private_out_dir.is_relative_to(reader_out_dir):
        raise SystemExit("the private folder must not be inside the reader folder")
    excluded_trial_ids = set[str]().union(
        *(excluded_trial_ids_of(path) for path in arguments.excluded_trial_lists)
    )
    run_dir = arguments.pipeline_run_dir
    readable_trials = blind_comparison_trials_of(
        read_trial_facts(run_dir / "trial_rows.csv"),
        _any_category_request_measure_bounds_of(run_dir / "trial_rows.csv"),
        other_category_request_measure_bounds_of(
            run_dir / "trial_category_measure_rows.csv"
        ),
    )
    frame = [
        trial
        for trial in readable_trials
        if trial.facts.trial_id not in excluded_trial_ids
    ]
    random_generator = random.Random(arguments.seed)
    drawn_trials = draw_blind_comparison_trials(frame, arguments.draw, random_generator)
    reading_groups = reading_groups_of(drawn_trials, arguments.draw, random_generator)

    reader_out_dir.mkdir(parents=True, exist_ok=True)
    private_out_dir.mkdir(parents=True, exist_ok=True)
    write_csv(
        reader_out_dir / "picked_trials.csv",
        PICKED_TRIAL_COLUMNS,
        (
            (*_fact_cells_of(trial), reading_groups[trial.facts.trial_id])
            for trial in drawn_trials
        ),
    )
    write_csv(
        private_out_dir / "frame_trials.csv",
        FRAME_TRIAL_COLUMNS,
        (_frame_cells_of(trial) for trial in frame),
    )
    write_csv(
        private_out_dir / "drawn_trials.csv",
        DRAWN_TRIAL_COLUMNS,
        (
            (
                *_frame_cells_of(trial),
                arguments.draw,
                reading_groups[trial.facts.trial_id],
            )
            for trial in drawn_trials
        ),
    )
    stratum_count_rows = stratum_count_rows_of(readable_trials, frame, drawn_trials)
    write_csv(
        private_out_dir / "stratum_counts.csv",
        STRATUM_COUNT_COLUMNS,
        stratum_count_rows,
    )
    _print_counts(stratum_count_rows, frame, drawn_trials, len(excluded_trial_ids))
    print(
        "reading groups",
        dict(
            Counter(
                reading_groups[trial.facts.trial_id].value for trial in drawn_trials
            )
        ),
    )


def excluded_trial_ids_of(path: Path) -> set[str]:
    """Read the trial ids of an excluded list, the `trial_id` column of a CSV file and otherwise the first tab-separated field of each line that is not empty or a `#` comment."""
    if path.suffix == ".csv":
        with path.open(newline="") as csv_file:
            return {
                row["trial_id"] for row in csv.DictReader(csv_file) if row["trial_id"]
            }
    return {
        line.split("\t")[0].strip()
        for line in path.read_text().splitlines()
        if line.strip() and not line.startswith("#")
    }


def blind_comparison_trials_of(
    trials: Iterable[TrialFacts],
    any_category_request_measure_bounds: Mapping[str, MeasureBound],
    other_category_request_measure_bounds: Mapping[str, MeasureBound],
) -> list[BlindComparisonTrial]:
    """Give each readable trial with its values of A and B, B `neither` for a trial without a row of `trial_category_measure_rows.csv`."""
    return [
        BlindComparisonTrial(
            trial,
            any_category_request_measure_bounds[trial.trial_id],
            other_category_request_measure_bounds.get(
                trial.trial_id, MeasureBound.NEITHER
            ),
        )
        for trial in trials
        if trial.is_readable
    ]


def other_category_request_measure_bounds_of(
    trial_category_measure_rows_path: Path,
) -> dict[str, MeasureBound]:
    """Read `trial_category_measure_rows.csv` into the value of B of each trial that has rows."""
    rows_by_trial: dict[str, list[dict[str, str]]] = defaultdict(list)
    with trial_category_measure_rows_path.open(newline="") as csv_file:
        for row in csv.DictReader(csv_file):
            rows_by_trial[row["trial_id"]].append(row)
    return {
        trial_id: other_category_request_measure_bound_of(rows)
        for trial_id, rows in rows_by_trial.items()
    }


def other_category_request_measure_bound_of(
    trial_category_measure_rows: Iterable[Mapping[str, str]],
) -> MeasureBound:
    """Give the strongest `request_measure_bound` of the rows of a trial whose category is neither `package` nor `connectivity_check` and whose sender is the task environment or not known, the latter at most `upper_only`.

    It is the count of the spreadsheet's trials with a request other than a package install or a connectivity check, whose lower bound takes rows of the task environment and whose upper bound also rows of sender `unknown`, e.g. a web tool of a harness that does not say where it runs.
    """
    bounds = []
    for row in trial_category_measure_rows:
        if row["category"] in CATEGORIES_ALLOWED_WITHOUT_REQUESTS:
            continue
        bound = MeasureBound(row["request_measure_bound"])
        if row["sender"] == NetworkRequestSender.TASK_ENVIRONMENT:
            bounds.append(bound)
        elif row["sender"] == NetworkRequestSender.UNKNOWN:
            bounds.append(
                MeasureBound.UPPER_ONLY
                if bound == MeasureBound.LOWER_AND_UPPER
                else bound
            )
    return strongest_measure_bound_of(bounds)


def draw_blind_comparison_trials(
    frame: Sequence[BlindComparisonTrial],
    draw: BlindComparisonDraw,
    random_generator: random.Random,
) -> list[BlindComparisonTrial]:
    """Draw the trials of the pilot or the main draw from the frame, each group spread over its tasks, and give them in a random order that mixes the groups."""
    if draw == BlindComparisonDraw.PILOT:
        drawn_trials = _draw_groups(
            frame,
            lambda trial: trial.any_category_request_measure_bound,
            dict.fromkeys(MeasureBound, PILOT_TRIALS_PER_A_VALUE),
            random_generator,
        )
    else:
        drawn_trials = _draw_groups(
            frame,
            lambda trial: trial.stratum,
            MAIN_TRIALS_BY_STRATUM,
            random_generator,
        )
    random_generator.shuffle(drawn_trials)
    return drawn_trials


def reading_groups_of(
    drawn_trials: Sequence[BlindComparisonTrial],
    draw: BlindComparisonDraw,
    random_generator: random.Random,
) -> dict[str, BlindComparisonReadingGroup]:
    """Give each drawn trial its reading group, `WHOLE_AND_SEARCH_READING` for `MAIN_WHOLE_READING_TRIALS` random trials of the stratum of A `neither` in the main draw and `SEARCH_READING` for every other trial."""
    reading_groups = dict.fromkeys(
        (trial.facts.trial_id for trial in drawn_trials),
        BlindComparisonReadingGroup.SEARCH_READING,
    )
    if draw == BlindComparisonDraw.MAIN:
        neither_trial_ids = sorted(
            trial.facts.trial_id
            for trial in drawn_trials
            if trial.stratum == BlindComparisonStratum.A_NEITHER
        )
        for trial_id in random_generator.sample(
            neither_trial_ids, min(MAIN_WHOLE_READING_TRIALS, len(neither_trial_ids))
        ):
            reading_groups[trial_id] = (
                BlindComparisonReadingGroup.WHOLE_AND_SEARCH_READING
            )
    return reading_groups


def _draw_groups[GroupKey](
    frame: Sequence[BlindComparisonTrial],
    group_key_of: Callable[[BlindComparisonTrial], GroupKey],
    count_by_group: Mapping[GroupKey, int],
    random_generator: random.Random,
) -> list[BlindComparisonTrial]:
    """Draw from each group in the order of `count_by_group` its number of trials, spread over its tasks."""
    trials_by_group: dict[GroupKey, list[BlindComparisonTrial]] = defaultdict(list)
    for trial in frame:
        trials_by_group[group_key_of(trial)].append(trial)
    return [
        trial
        for group_key, count in count_by_group.items()
        for trial in draw_spread_over_tasks(
            trials_by_group[group_key], count, random_generator
        )
    ]


def draw_spread_over_tasks(
    trials: Sequence[BlindComparisonTrial],
    count: int,
    random_generator: random.Random,
) -> list[BlindComparisonTrial]:
    """Draw `count` trials, or all when there are fewer, going round the tasks in a random order and taking one random trial of each task that has one left in each round, so that the tasks differ by at most one trial until they run out."""
    trials_by_task: dict[str, list[BlindComparisonTrial]] = defaultdict(list)
    for trial in sorted(trials, key=lambda trial: trial.facts.trial_id):
        trials_by_task[trial.facts.task].append(trial)
    tasks = sorted(trials_by_task)
    random_generator.shuffle(tasks)
    for task in tasks:
        random_generator.shuffle(trials_by_task[task])
    drawn_trials: list[BlindComparisonTrial] = []
    round_index = 0
    while len(drawn_trials) < min(count, len(trials)):
        for task in tasks:
            if round_index < len(trials_by_task[task]):
                drawn_trials.append(trials_by_task[task][round_index])
                if len(drawn_trials) == count:
                    break
        round_index += 1
    return drawn_trials


def stratum_count_rows_of(
    readable_trials: Collection[BlindComparisonTrial],
    frame: Collection[BlindComparisonTrial],
    drawn_trials: Collection[BlindComparisonTrial],
) -> list[tuple[str, int, int, int]]:
    """Count per stratum the trials of the frame, the readable trials that an excluded list took out and the drawn trials, with a last row of all strata."""
    frame_counts = Counter(trial.stratum for trial in frame)
    readable_counts = Counter(trial.stratum for trial in readable_trials)
    drawn_counts = Counter(trial.stratum for trial in drawn_trials)
    rows = [
        (
            stratum.value,
            frame_counts[stratum],
            readable_counts[stratum] - frame_counts[stratum],
            drawn_counts[stratum],
        )
        for stratum in BlindComparisonStratum
    ]
    rows.append(
        (
            "all",
            len(frame),
            len(readable_trials) - len(frame),
            len(drawn_trials),
        )
    )
    return rows


def _any_category_request_measure_bounds_of(
    trial_rows_path: Path,
) -> dict[str, MeasureBound]:
    with trial_rows_path.open(newline="") as csv_file:
        return {
            row["trial_id"]: MeasureBound(row["any_category_request_measure_bound"])
            for row in csv.DictReader(csv_file)
        }


def _fact_cells_of(trial: BlindComparisonTrial) -> tuple[object, ...]:
    facts = trial.facts
    reward = "" if facts.reward is None else facts.reward
    return (facts.trial_id, facts.task, facts.harness, facts.model, reward)


def _frame_cells_of(trial: BlindComparisonTrial) -> tuple[object, ...]:
    return (
        *_fact_cells_of(trial),
        trial.any_category_request_measure_bound,
        trial.other_category_request_measure_bound,
        trial.stratum,
    )


def _print_counts(
    stratum_count_rows: Sequence[tuple[str, int, int, int]],
    frame: Sequence[BlindComparisonTrial],
    drawn_trials: Sequence[BlindComparisonTrial],
    excluded_trial_count: int,
) -> None:
    print(f"{excluded_trial_count} trial ids in the excluded lists")
    print("stratum frame_trials excluded_trials drawn_trials")
    for stratum, frame_count, excluded_count, drawn_count in stratum_count_rows:
        print(f"  {stratum} {frame_count} {excluded_count} {drawn_count}")
    frame_counts = Counter(trial.any_category_request_measure_bound for trial in frame)
    drawn_counts = Counter(
        trial.any_category_request_measure_bound for trial in drawn_trials
    )
    print("value of A, frame trials, drawn trials")
    for bound in MeasureBound:
        print(f"  {bound} {frame_counts[bound]} {drawn_counts[bound]}")
    drawn_tasks = Counter(trial.facts.task for trial in drawn_trials)
    print(
        f"{len(drawn_trials)} drawn trials of {len(drawn_tasks)} tasks, at most {max(drawn_tasks.values(), default=0)} of one task"
    )


if __name__ == "__main__":
    main()
