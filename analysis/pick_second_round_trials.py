"""Pick the trials of the second round of the trajectory analysis from the rows of a pipeline run, leaving out every trial of the first round, after checking that the run gives the task tables of the second round again.

The second round reads more tasks with the reading groups, prompts and schemas of the first, so that the reports of both rounds can be counted together. Its tasks come in six sets, each with a table in `reading_groups.py`, e.g. `BROWSER_DOWNLOAD_TASKS` for tasks whose solved trials download a browser with an unconfirmed command. Each draw is random with a fixed seed among the trials that qualify and are not yet drawn, as in `pick_trials.py`.

Run it as `uv run python -I analysis/pick_second_round_trials.py <pipeline_run_dir> <out_dir> --first-round-picked-trials <picked_trials.csv> --seed 0`.
"""

import argparse
import csv
import random
import sys
from collections.abc import Callable, Collection, Sequence
from pathlib import Path

# `python -I` leaves the folder of this script off `sys.path`.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from pick_trials import (
    DrawStep,
    PickedTrial,
    TaskDraw,
    TaskShare,
    differences_from_expectations,
    pick_read_task_trials,
    pick_unconfirmed_command_trials,
    print_counts,
    requesting_task_shares_of,
    solved_readable_trials_by_task,
    write_picked_trials,
    write_qualifying_trial_counts,
)
from pipeline_rows import (
    RequestRow,
    TrialFacts,
    is_unconfirmed_request,
    read_request_rows_by_trial,
    read_trial_facts,
)
from reading_groups import (
    BROWSER_DOWNLOAD_TASKS,
    FEW_SOLVED_TRIAL_TASKS,
    HARNESSES_THAT_MISS_CALLS,
    LOWER_SHARE_REQUESTING_TASKS,
    MORE_SOLVED_WITHOUT_TASKS,
    UNCONFIRMED_BESIDE_ALLOWED_CATEGORY_TASKS,
    UNREAD_REQUESTING_TASKS,
    BrowserDownloadTask,
    ReadingGroup,
    TaskShareExpectation,
    has_only_unconfirmed_requests_beside_allowed_categories,
    is_requested_and_solved,
    is_solved_without,
)

# Each task of `LOWER_SHARE_REQUESTING_TASKS` gets one pair with a trial of both groups and two trials of `REQUESTED_AND_SOLVED` in all.
LOWER_SHARE_SAME_PAIR_COUNT = 1
LOWER_SHARE_REQUESTED_AND_SOLVED_PER_TASK = 2
# Each task of `BROWSER_DOWNLOAD_TASKS` gets this many trials that ran the download and this many that did not.
BROWSER_DOWNLOAD_PER_TASK = 4
WITHOUT_BROWSER_DOWNLOAD_PER_TASK = 2
# Each task of `MORE_SOLVED_WITHOUT_TASKS` gets this many more trials of `SOLVED_WITHOUT`.
MORE_SOLVED_WITHOUT_PER_TASK = 2


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument(
        "pipeline_run_dir",
        type=Path,
        help="the output folder of a pipeline run, with trial_rows.csv and network_request_rows.csv",
    )
    parser.add_argument("out_dir", type=Path)
    parser.add_argument(
        "--first-round-picked-trials",
        type=Path,
        required=True,
        help="the picked_trials.csv of the first round, whose trials are left out",
    )
    parser.add_argument("--seed", type=int, default=0)
    arguments = parser.parse_args()

    trials = read_trial_facts(arguments.pipeline_run_dir / "trial_rows.csv")
    request_rows_by_trial = read_request_rows_by_trial(
        arguments.pipeline_run_dir / "network_request_rows.csv"
    )
    differences = task_table_differences_of(trials, request_rows_by_trial)
    if differences:
        sys.exit(
            "the run does not give the task tables again\n" + "\n".join(differences)
        )
    with arguments.first_round_picked_trials.open(newline="") as csv_file:
        first_round_rows = [row for row in csv.DictReader(csv_file) if row["trial_id"]]
    candidates = second_round_candidates_of(
        trials,
        request_rows_by_trial,
        first_round_trial_ids={row["trial_id"] for row in first_round_rows},
    )
    picked_trials = pick_second_round_trials(
        candidates,
        request_rows_by_trial,
        first_round_solved_without_pairs=solved_without_pairs_by_task_of(
            first_round_rows
        ),
        seed=arguments.seed,
    )
    arguments.out_dir.mkdir(parents=True, exist_ok=True)
    write_picked_trials(arguments.out_dir / "picked_trials.csv", picked_trials)
    write_qualifying_trial_counts(
        arguments.out_dir / "qualifying_trial_counts.csv", candidates
    )
    print_counts(candidates, picked_trials)
    for browser_download_task in BROWSER_DOWNLOAD_TASKS:
        group_candidates = candidates.get(browser_download_task.task, {}).get(
            ReadingGroup.UNCONFIRMED_COMMAND, []
        )
        ran_download = [
            trial
            for trial in group_candidates
            if has_browser_download_request(
                request_rows_by_trial.get(trial.trial_id, []), browser_download_task
            )
        ]
        print(
            f"  {browser_download_task.task}: {len(ran_download)} candidates ran the browser download, {len(group_candidates) - len(ran_download)} have other unconfirmed requests"
        )


def task_table_differences_of(
    trials: Sequence[TrialFacts], request_rows_by_trial: dict[str, list[RequestRow]]
) -> list[str]:
    """List each task table of the second round whose counts on the run differ, empty when every table agrees."""
    requesting_shares = {
        share.task: share
        for share in requesting_task_shares_of(trials, request_rows_by_trial)
    }
    differences: list[str] = []
    for table_name, expectations in (
        ("unread requesting tasks", UNREAD_REQUESTING_TASKS),
        ("lower share requesting tasks", LOWER_SHARE_REQUESTING_TASKS),
    ):
        differences += differences_from_expectations(
            table_name,
            [
                requesting_shares[expectation.task]
                for expectation in expectations
                if expectation.task in requesting_shares
            ],
            expectations,
        )
    for table_name, expectations, is_counted in (
        (
            "more solved without tasks",
            MORE_SOLVED_WITHOUT_TASKS,
            is_solved_without,
        ),
        (
            "few solved trial tasks",
            FEW_SOLVED_TRIAL_TASKS,
            lambda trial, rows: (
                is_requested_and_solved(trial, rows) or is_solved_without(trial, rows)
            ),
        ),
        (
            "unconfirmed beside allowed category tasks",
            UNCONFIRMED_BESIDE_ALLOWED_CATEGORY_TASKS,
            lambda trial, rows: has_only_unconfirmed_requests_beside_allowed_categories(
                rows
            ),
        ),
    ):
        differences += differences_from_expectations(
            table_name,
            task_shares_counted_by(
                trials, request_rows_by_trial, expectations, is_counted
            ),
            expectations,
        )
    solved_trials_by_task = solved_readable_trials_by_task(trials)
    for browser_download_task in BROWSER_DOWNLOAD_TASKS:
        solved_trials = solved_trials_by_task.get(browser_download_task.task, [])
        computed = (
            len(solved_trials),
            tuple(
                sum(
                    has_browser_download_request(
                        request_rows_by_trial.get(trial.trial_id, []),
                        browser_download_task,
                        command=command,
                    )
                    for trial in solved_trials
                )
                for command in browser_download_task.commands
            ),
        )
        expected = (
            browser_download_task.solved_trials,
            browser_download_task.trial_counts_by_command,
        )
        if computed != expected:
            differences.append(
                f"browser download task {browser_download_task.task}, computed {computed}, expected {expected}"
            )
    return differences


def task_shares_counted_by(
    trials: Sequence[TrialFacts],
    request_rows_by_trial: dict[str, list[RequestRow]],
    expectations: Sequence[TaskShareExpectation],
    is_counted: Callable[[TrialFacts, list[RequestRow]], bool],
) -> list[TaskShare]:
    """Count for each task of a table its solved readable trials and those of them that `is_counted` keeps, in the order of the table."""
    solved_trials_by_task = solved_readable_trials_by_task(trials)
    return [
        TaskShare(
            task=expectation.task,
            solved_trials=len(solved_trials_by_task.get(expectation.task, [])),
            counted_trials=sum(
                is_counted(trial, request_rows_by_trial.get(trial.trial_id, []))
                for trial in solved_trials_by_task.get(expectation.task, [])
            ),
        )
        for expectation in expectations
    ]


def has_browser_download_request(
    request_rows: Sequence[RequestRow],
    browser_download_task: BrowserDownloadTask,
    *,
    command: str | None = None,
) -> bool:
    """Tell whether a trial has an unconfirmed request row of the browser download of its task, of `command` when it is given and of any of its commands otherwise."""
    commands = browser_download_task.commands if command is None else (command,)
    return any(
        is_unconfirmed_request(row) and row.made_by in commands for row in request_rows
    )


def has_browser_download_row(
    request_rows: Sequence[RequestRow], browser_download_task: BrowserDownloadTask
) -> bool:
    """Tell whether a trial has a request row of any bound of the browser download of its task, i.e. ran or wrote its command."""
    return any(row.made_by in browser_download_task.commands for row in request_rows)


def second_round_candidates_of(
    trials: Sequence[TrialFacts],
    request_rows_by_trial: dict[str, list[RequestRow]],
    *,
    first_round_trial_ids: Collection[str],
) -> dict[str, dict[ReadingGroup, list[TrialFacts]]]:
    """Give the readable trials of the second round's tasks that no first round picked, per task and reading group, with a trial in every group it qualifies for."""
    candidates: dict[str, dict[ReadingGroup, list[TrialFacts]]] = {}
    for trial in trials:
        if not trial.is_readable or trial.trial_id in first_round_trial_ids:
            continue
        for reading_group in second_round_reading_groups_of(
            trial, request_rows_by_trial.get(trial.trial_id, [])
        ):
            candidates.setdefault(trial.task, {}).setdefault(reading_group, []).append(
                trial
            )
    return candidates


def second_round_reading_groups_of(
    trial: TrialFacts, request_rows: list[RequestRow]
) -> list[ReadingGroup]:
    """List the reading groups that a trial qualifies for in the second round, by the table of its task.

    A trial of `BROWSER_DOWNLOAD_TASKS` qualifies with any unconfirmed request, since the COMMANDS part needs one, and the draw tells apart those that ran the download.
    """
    task = trial.task
    if not trial.is_solved:
        return []
    groups: list[ReadingGroup] = []
    if task in _tasks_of(
        UNREAD_REQUESTING_TASKS + LOWER_SHARE_REQUESTING_TASKS + FEW_SOLVED_TRIAL_TASKS
    ) and is_requested_and_solved(trial, request_rows):
        groups.append(ReadingGroup.REQUESTED_AND_SOLVED)
    if task in _tasks_of(
        UNREAD_REQUESTING_TASKS
        + LOWER_SHARE_REQUESTING_TASKS
        + FEW_SOLVED_TRIAL_TASKS
        + MORE_SOLVED_WITHOUT_TASKS
    ) and is_solved_without(trial, request_rows):
        groups.append(ReadingGroup.SOLVED_WITHOUT)
    if task in {t.task for t in BROWSER_DOWNLOAD_TASKS} and any(
        is_unconfirmed_request(row) for row in request_rows
    ):
        groups.append(ReadingGroup.UNCONFIRMED_COMMAND)
    if task in _tasks_of(
        UNCONFIRMED_BESIDE_ALLOWED_CATEGORY_TASKS
    ) and has_only_unconfirmed_requests_beside_allowed_categories(request_rows):
        groups.append(ReadingGroup.UNCONFIRMED_COMMAND)
    return groups


def solved_without_pairs_by_task_of(
    first_round_rows: Sequence[dict[str, str]],
) -> dict[str, set[tuple[str, str]]]:
    """Give per task the pairs of the trials of `SOLVED_WITHOUT` in the rows of a `picked_trials.csv`."""
    pairs_by_task: dict[str, set[tuple[str, str]]] = {}
    for row in first_round_rows:
        if row["reading_group"] == ReadingGroup.SOLVED_WITHOUT:
            pairs_by_task.setdefault(row["task"], set()).add(
                (row["harness"], row["model"])
            )
    return pairs_by_task


def pick_second_round_trials(
    candidates: dict[str, dict[ReadingGroup, list[TrialFacts]]],
    request_rows_by_trial: dict[str, list[RequestRow]],
    *,
    first_round_solved_without_pairs: dict[str, set[tuple[str, str]]],
    seed: int,
) -> list[PickedTrial]:
    """Draw the trials of every task of the second round, set by set and task by task in the order of the tables, from one random generator seeded with `seed`.

    The order of the sets is `UNREAD_REQUESTING_TASKS`, `BROWSER_DOWNLOAD_TASKS`, `FEW_SOLVED_TRIAL_TASKS`, `MORE_SOLVED_WITHOUT_TASKS`, `UNCONFIRMED_BESIDE_ALLOWED_CATEGORY_TASKS` and `LOWER_SHARE_REQUESTING_TASKS`.
    """
    random_generator = random.Random(seed)

    def task_draw_of(task: str) -> TaskDraw:
        return TaskDraw(task, candidates.get(task, {}), random_generator)

    picked_trials: list[PickedTrial] = []
    for expectation in UNREAD_REQUESTING_TASKS:
        picked_trials += pick_read_task_trials(
            task_draw_of(expectation.task),
            request_rows_by_trial,
            solved_without_note="",
            draws_not_received=False,
            fills_from_used_pairs=True,
        )
    for browser_download_task in BROWSER_DOWNLOAD_TASKS:
        picked_trials += pick_browser_download_trials(
            task_draw_of(browser_download_task.task),
            request_rows_by_trial,
            browser_download_task,
        )
    for expectation in FEW_SOLVED_TRIAL_TASKS:
        picked_trials += pick_every_trial(task_draw_of(expectation.task))
    for expectation in MORE_SOLVED_WITHOUT_TASKS:
        picked_trials += pick_more_solved_without_trials(
            task_draw_of(expectation.task),
            read_pairs=first_round_solved_without_pairs.get(expectation.task, set()),
        )
    for expectation in UNCONFIRMED_BESIDE_ALLOWED_CATEGORY_TASKS:
        picked_trials += pick_unconfirmed_command_trials(task_draw_of(expectation.task))
    for expectation in LOWER_SHARE_REQUESTING_TASKS:
        picked_trials += pick_read_task_trials(
            task_draw_of(expectation.task),
            request_rows_by_trial,
            solved_without_note="",
            same_pair_count=LOWER_SHARE_SAME_PAIR_COUNT,
            requested_and_solved_count=LOWER_SHARE_REQUESTED_AND_SOLVED_PER_TASK,
            draws_not_received=False,
            fills_from_used_pairs=True,
        )
    return picked_trials


def pick_browser_download_trials(
    task_draw: TaskDraw,
    request_rows_by_trial: dict[str, list[RequestRow]],
    browser_download_task: BrowserDownloadTask,
) -> list[PickedTrial]:
    """Draw the trials of one task of `BROWSER_DOWNLOAD_TASKS` into `UNCONFIRMED_COMMAND`, first those that ran the download and then those without a row of it.

    1. A trial of each command, then trials of any command until there are `BROWSER_DOWNLOAD_PER_TASK`, each of a pair not yet drawn, else of a drawn pair.
    2. `WITHOUT_BROWSER_DOWNLOAD_PER_TASK` trials without a row of the download, of a harness outside `HARNESSES_THAT_MISS_CALLS`, since a trajectory that misses calls may hide the download, and of a pair not yet drawn in this step, else any such trial.
    """
    group = ReadingGroup.UNCONFIRMED_COMMAND

    def rows_of(trial: TrialFacts) -> list[RequestRow]:
        return request_rows_by_trial.get(trial.trial_id, [])

    def draw_browser_download_trial(command: str | None) -> None:
        ran_download = [
            trial
            for trial in task_draw.remaining(group)
            if has_browser_download_request(
                rows_of(trial), browser_download_task, command=command
            )
        ]
        used_pairs = task_draw.used_pairs(group)
        task_draw.draw(
            group,
            DrawStep.BROWSER_DOWNLOAD,
            [trial for trial in ran_download if trial.pair not in used_pairs],
            fallback_candidates=ran_download,
        )

    for command in browser_download_task.commands:
        draw_browser_download_trial(command)
    while len(task_draw.picked_trials) < BROWSER_DOWNLOAD_PER_TASK:
        draw_browser_download_trial(None)
    for _ in range(WITHOUT_BROWSER_DOWNLOAD_PER_TASK):
        without_download = [
            trial
            for trial in task_draw.remaining(group)
            if not has_browser_download_row(rows_of(trial), browser_download_task)
        ]
        drawn_pairs = {
            (picked.harness, picked.model)
            for picked in task_draw.picked_trials
            if picked.draw_step == DrawStep.WITHOUT_BROWSER_DOWNLOAD and picked.trial_id
        }
        task_draw.draw(
            group,
            DrawStep.WITHOUT_BROWSER_DOWNLOAD,
            [
                trial
                for trial in without_download
                if trial.harness not in HARNESSES_THAT_MISS_CALLS
                and trial.pair not in drawn_pairs
            ],
            fallback_candidates=without_download,
        )
    return task_draw.picked_trials


def pick_every_trial(task_draw: TaskDraw) -> list[PickedTrial]:
    """Draw every candidate of one task of `FEW_SOLVED_TRIAL_TASKS`, those of `REQUESTED_AND_SOLVED` first."""
    for group in (ReadingGroup.REQUESTED_AND_SOLVED, ReadingGroup.SOLVED_WITHOUT):
        while task_draw.remaining(group):
            task_draw.draw(group, DrawStep.ANY_TRIAL, task_draw.remaining(group))
    return task_draw.picked_trials


def pick_more_solved_without_trials(
    task_draw: TaskDraw, *, read_pairs: set[tuple[str, str]]
) -> list[PickedTrial]:
    """Draw `MORE_SOLVED_WITHOUT_PER_TASK` trials of `SOLVED_WITHOUT` of one task of `MORE_SOLVED_WITHOUT_TASKS`, each of a pair that neither `read_pairs` nor an earlier draw has, else of any pair."""
    group = ReadingGroup.SOLVED_WITHOUT
    for _ in range(MORE_SOLVED_WITHOUT_PER_TASK):
        read_or_drawn_pairs = read_pairs | task_draw.used_pairs(group)
        remaining = task_draw.remaining(group)
        task_draw.draw(
            group,
            DrawStep.UNREAD_PAIR,
            [trial for trial in remaining if trial.pair not in read_or_drawn_pairs],
            fallback_candidates=remaining,
        )
    return task_draw.picked_trials


def _tasks_of(expectations: Sequence[TaskShareExpectation]) -> set[str]:
    return {expectation.task for expectation in expectations}


if __name__ == "__main__":
    main()
