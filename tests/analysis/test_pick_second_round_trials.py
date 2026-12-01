"""Test the group conditions and the draws of `analysis/pick_second_round_trials.py` on made-up trials and request rows."""

import random

from analysis_modules import analysis_module

pipeline_rows = analysis_module("pipeline_rows")
reading_groups = analysis_module("reading_groups")
pick_trials = analysis_module("pick_trials")
second_round = analysis_module("pick_second_round_trials")

ReadingGroup = reading_groups.ReadingGroup
DrawStep = pick_trials.DrawStep
BROWSER_DOWNLOAD_TASK = reading_groups.BROWSER_DOWNLOAD_TASKS[1]
UNCONFIRMED_TASK = reading_groups.UNCONFIRMED_BESIDE_ALLOWED_CATEGORY_TASKS[0].task
MORE_WITHOUT_TASK = reading_groups.MORE_SOLVED_WITHOUT_TASKS[0].task
REQUESTING_TASK = reading_groups.UNREAD_REQUESTING_TASKS[0].task
FEW_SOLVED_TASK = reading_groups.FEW_SOLVED_TRIAL_TASKS[0].task


def made_up_trial(trial_id, task, pair=("claude-code", "m"), *, reward=1.0):
    return pipeline_rows.TrialFacts(
        trial_id=trial_id,
        task=task,
        harness=pair[0],
        model=pair[1],
        reward=reward,
        is_readable=True,
    )


def made_up_row(
    trial_id,
    category="content_fetch",
    *,
    made_by="curl",
    request_measure_bound="lower_and_upper",
):
    return pipeline_rows.RequestRow(
        trial_id=trial_id,
        trajectory_id="main",
        step_id=1,
        made_by=made_by,
        target="",
        host_names="a.org",
        category=category,
        is_internet_use="true",
        sender="task_environment",
        result_view="received",
        request_measure_bound=request_measure_bound,
    )


def unconfirmed_row(trial_id, made_by="npx"):
    return made_up_row(
        trial_id, "other_web", made_by=made_by, request_measure_bound="upper_only"
    )


def task_draw_of(trials, rows):
    candidates = second_round.second_round_candidates_of(
        trials, rows, first_round_trial_ids=set()
    )
    task = trials[0].task
    return pick_trials.TaskDraw(task, candidates.get(task, {}), random.Random(0))


def test_an_unconfirmed_trial_may_have_confirmed_package_and_connectivity_requests_only():
    trial = made_up_trial("t", UNCONFIRMED_TASK)
    group = ReadingGroup.UNCONFIRMED_COMMAND
    cases = [
        ([unconfirmed_row("t")], [group]),
        (
            [
                unconfirmed_row("t"),
                made_up_row("t", "package"),
                made_up_row("t", "connectivity_check"),
            ],
            [group],
        ),
        ([unconfirmed_row("t"), made_up_row("t", "other_web")], []),
        ([made_up_row("t", "package")], []),
    ]
    for request_rows, groups in cases:
        assert (
            second_round.second_round_reading_groups_of(trial, request_rows) == groups
        ), request_rows


def test_a_task_of_more_trials_without_requests_reads_no_requesting_trial_and_no_unsolved_one():
    requesting = made_up_trial("r", MORE_WITHOUT_TASK)
    without = made_up_trial("w", MORE_WITHOUT_TASK)
    unsolved = made_up_trial("u", MORE_WITHOUT_TASK, reward=0.0)

    assert (
        second_round.second_round_reading_groups_of(requesting, [made_up_row("r")])
        == []
    )
    assert second_round.second_round_reading_groups_of(without, []) == [
        ReadingGroup.SOLVED_WITHOUT
    ]
    assert second_round.second_round_reading_groups_of(unsolved, []) == []


def test_the_candidates_leave_out_the_trials_of_the_first_round():
    trials = [made_up_trial(f"t{index}", REQUESTING_TASK) for index in range(3)]

    candidates = second_round.second_round_candidates_of(
        trials, {}, first_round_trial_ids={"t1"}
    )

    assert [
        t.trial_id for t in candidates[REQUESTING_TASK][ReadingGroup.SOLVED_WITHOUT]
    ] == [
        "t0",
        "t2",
    ]


def browser_download_trials():
    """Make trials of a task with two download commands, where only pair q has the second, and two trials without the download, one of them by a harness that misses calls.

    Trial `never` has a row of the first command that is not unconfirmed, so it neither ran the download nor is without a row of it.
    """
    first_command, second_command = BROWSER_DOWNLOAD_TASK.commands
    task = BROWSER_DOWNLOAD_TASK.task
    trials, rows = [], {}
    for trial_id, pair, made_by in (
        ("a0", ("claude-code", "a"), first_command),
        ("a1", ("claude-code", "a"), first_command),
        ("b0", ("claude-code", "b"), first_command),
        ("c0", ("codex", "c"), first_command),
        ("q0", ("codex", "q"), second_command),
        ("w0", ("claude-code", "w"), "npx"),
        ("g0", ("grok-build", "g"), "npx"),
    ):
        trials.append(made_up_trial(trial_id, task, pair))
        rows[trial_id] = [unconfirmed_row(trial_id, made_by)]
    trials.append(made_up_trial("never", task, ("codex", "n")))
    rows["never"] = [
        unconfirmed_row("never"),
        made_up_row("never", made_by=first_command, request_measure_bound="neither"),
    ]
    return trials, rows


def test_the_browser_download_draws_a_trial_of_each_command_then_other_pairs_then_trials_without_it():
    trials, rows = browser_download_trials()

    picked = second_round.pick_browser_download_trials(
        task_draw_of(trials, rows), rows, BROWSER_DOWNLOAD_TASK
    )

    downloads = [p for p in picked if p.draw_step == DrawStep.BROWSER_DOWNLOAD]
    assert len(downloads) == second_round.BROWSER_DOWNLOAD_PER_TASK
    assert downloads[1].trial_id == "q0"
    assert len({p.model for p in downloads}) == 4
    without = [p for p in picked if p.draw_step == DrawStep.WITHOUT_BROWSER_DOWNLOAD]
    assert without[0].model == "w"
    # No trial of a harness that shows every call is left, so the second slot takes one of a harness that misses calls.
    assert (without[1].trial_id, without[1].note) == (
        "g0",
        pick_trials.NOTE_WITHOUT_STEP_CONDITION,
    )
    assert "never" not in {p.trial_id for p in picked}


def test_more_trials_without_requests_come_from_pairs_not_read_before_when_there_are_any():
    trials = [
        made_up_trial(trial_id, MORE_WITHOUT_TASK, ("codex", model))
        for trial_id, model in (("r0", "read"), ("r1", "read"), ("n0", "new"))
    ]

    picked = second_round.pick_more_solved_without_trials(
        task_draw_of(trials, {}), read_pairs={("codex", "read")}
    )

    assert (picked[0].trial_id, picked[0].note) == ("n0", "")
    assert picked[1].model == "read"
    assert picked[1].note == pick_trials.NOTE_WITHOUT_STEP_CONDITION


def test_a_task_with_few_solved_trials_reads_every_one_in_its_group():
    trials = [made_up_trial(f"t{index}", FEW_SOLVED_TASK) for index in range(3)]
    rows = {"t0": [made_up_row("t0")]}

    picked = second_round.pick_every_trial(task_draw_of(trials, rows))

    assert (picked[0].trial_id, picked[0].reading_group, picked[0].reader_count) == (
        "t0",
        ReadingGroup.REQUESTED_AND_SOLVED,
        2,
    )
    assert {p.trial_id for p in picked[1:]} == {"t1", "t2"}
    assert {p.reading_group for p in picked[1:]} == {ReadingGroup.SOLVED_WITHOUT}


def test_the_solved_without_pairs_of_the_first_round_are_taken_per_task():
    rows = [
        {
            "task": "a",
            "reading_group": "solved_without",
            "harness": "codex",
            "model": "m",
        },
        {
            "task": "a",
            "reading_group": "requested_and_solved",
            "harness": "codex",
            "model": "x",
        },
    ]

    assert second_round.solved_without_pairs_by_task_of(rows) == {"a": {("codex", "m")}}
