"""Test the values of questions A and B, the strata, the excluded lists and the draws of `analysis/pick_blind_comparison_trials.py` on made-up rows and trials."""

import random
from collections import Counter

from analysis_modules import analysis_module

from tb_internet_use.export.model import MeasureBound

pipeline_rows = analysis_module("pipeline_rows")
pick = analysis_module("pick_blind_comparison_trials")

Stratum = pick.BlindComparisonStratum
LOWER = MeasureBound.LOWER_AND_UPPER
UPPER = MeasureBound.UPPER_ONLY
NEITHER = MeasureBound.NEITHER


def measure_row(category: str, sender: str, request_measure_bound: str):
    return {
        "trial_id": "t",
        "category": category,
        "sender": sender,
        "request_measure_bound": request_measure_bound,
        "received_measure_bound": "neither",
    }


def made_up_trial(
    trial_id: str,
    task: str = "task-a",
    a_value: MeasureBound = NEITHER,
    b_value: MeasureBound = NEITHER,
):
    facts = pipeline_rows.TrialFacts(
        trial_id=trial_id,
        task=task,
        harness="codex",
        model="model-a",
        reward=1.0,
        is_readable=True,
    )
    return pick.BlindComparisonTrial(facts, a_value, b_value)


def test_b_takes_the_strongest_row_beyond_packages_and_connectivity_checks_of_the_task_environment_and_caps_an_unknown_sender():
    for rows, expected in (
        ([], NEITHER),
        (
            [
                measure_row("package", "task_environment", "lower_and_upper"),
                measure_row(
                    "connectivity_check", "task_environment", "lower_and_upper"
                ),
            ],
            NEITHER,
        ),
        ([measure_row("content_fetch", "task_environment", "lower_and_upper")], LOWER),
        ([measure_row("search", "provider_server", "lower_and_upper")], NEITHER),
        ([measure_row("other_web", "harness_process", "upper_only")], NEITHER),
        ([measure_row("content_fetch", "unknown", "lower_and_upper")], UPPER),
        ([measure_row("unknown", "unknown", "neither")], NEITHER),
        (
            [
                measure_row("content_fetch", "unknown", "lower_and_upper"),
                measure_row("remote_api_call", "task_environment", "upper_only"),
                measure_row("unknown", "task_environment", "neither"),
            ],
            UPPER,
        ),
        (
            [
                measure_row("remote_api_call", "task_environment", "upper_only"),
                measure_row("unknown", "task_environment", "lower_and_upper"),
            ],
            LOWER,
        ),
    ):
        assert pick.other_category_request_measure_bound_of(rows) == expected, rows


def test_the_stratum_splits_a_lower_and_upper_by_b_alone():
    for a_value, b_value, expected in (
        (LOWER, LOWER, Stratum.A_LOWER_AND_UPPER_B_LOWER_AND_UPPER),
        (LOWER, UPPER, Stratum.A_LOWER_AND_UPPER_B_OTHER),
        (LOWER, NEITHER, Stratum.A_LOWER_AND_UPPER_B_OTHER),
        (UPPER, UPPER, Stratum.A_UPPER_ONLY),
        (UPPER, NEITHER, Stratum.A_UPPER_ONLY),
        (NEITHER, NEITHER, Stratum.A_NEITHER),
    ):
        assert made_up_trial("t", a_value=a_value, b_value=b_value).stratum == expected


def test_unreadable_trials_leave_the_frame_and_a_trial_without_measure_rows_gets_b_neither():
    readable = made_up_trial("readable").facts
    unreadable = pipeline_rows.TrialFacts(
        "unreadable", "task-a", "codex", "", None, is_readable=False
    )

    trials = pick.blind_comparison_trials_of(
        [readable, unreadable],
        {"readable": LOWER, "unreadable": UPPER},
        {},
    )

    assert [
        (t.facts.trial_id, t.other_category_request_measure_bound) for t in trials
    ] == [("readable", NEITHER)]


def test_excluded_lists_are_read_from_a_trial_id_column_or_the_first_field_of_each_line(
    tmp_path,
):
    csv_path = tmp_path / "picked.csv"
    csv_path.write_text("trial_id,task\nid-1,a\n,b\nid-2,c\n")
    text_path = tmp_path / "sample.txt"
    text_path.write_text("# a comment\nid-3\tcodex\n\nid-4\n")

    assert pick.excluded_trial_ids_of(csv_path) == {"id-1", "id-2"}
    assert pick.excluded_trial_ids_of(text_path) == {"id-3", "id-4"}


def test_a_draw_spread_over_tasks_differs_by_at_most_one_trial_per_task_until_a_task_runs_out():
    trials = [
        *(made_up_trial(f"big-{index}", "big") for index in range(20)),
        *(made_up_trial(f"mid-{index}", "mid") for index in range(5)),
        made_up_trial("small-0", "small"),
    ]

    drawn = pick.draw_spread_over_tasks(trials, 9, random.Random(0))

    assert len({trial.facts.trial_id for trial in drawn}) == 9
    assert Counter(trial.facts.task for trial in drawn) == {
        "big": 4,
        "mid": 4,
        "small": 1,
    }


def test_a_draw_of_more_trials_than_there_are_takes_all_and_the_same_seed_draws_the_same():
    trials = [made_up_trial(f"t-{index}", f"task-{index % 3}") for index in range(7)]

    assert len(pick.draw_spread_over_tasks(trials, 50, random.Random(0))) == 7
    assert pick.draw_spread_over_tasks(
        trials, 4, random.Random(5)
    ) == pick.draw_spread_over_tasks(list(reversed(trials)), 4, random.Random(5))


def test_the_pilot_draws_ten_of_each_value_of_a_and_mixes_them_and_the_main_draw_fills_each_stratum():
    frame = [
        made_up_trial(f"{stratum}-{index}", f"task-{index % 7}", a_value, b_value)
        for stratum, a_value, b_value in (
            ("ab", LOWER, LOWER),
            ("a", LOWER, NEITHER),
            ("upper", UPPER, NEITHER),
            ("neither", NEITHER, NEITHER),
        )
        for index in range(120)
    ]

    pilot = pick.draw_blind_comparison_trials(
        frame, pick.BlindComparisonDraw.PILOT, random.Random(0)
    )
    main = pick.draw_blind_comparison_trials(
        frame, pick.BlindComparisonDraw.MAIN, random.Random(0)
    )

    assert Counter(
        t.any_category_request_measure_bound for t in pilot
    ) == dict.fromkeys(MeasureBound, pick.PILOT_TRIALS_PER_A_VALUE)
    first_ten_values = {t.any_category_request_measure_bound for t in pilot[:10]}
    assert len(first_ten_values) > 1
    assert Counter(t.stratum for t in main) == pick.MAIN_TRIALS_BY_STRATUM


def test_only_the_main_draw_reads_trials_whole_and_only_those_of_a_neither():
    drawn = [
        *(made_up_trial(f"neither-{index}", a_value=NEITHER) for index in range(40)),
        *(made_up_trial(f"lower-{index}", a_value=LOWER) for index in range(40)),
    ]

    main = pick.reading_groups_of(
        drawn, pick.BlindComparisonDraw.MAIN, random.Random(0)
    )
    pilot = pick.reading_groups_of(
        drawn, pick.BlindComparisonDraw.PILOT, random.Random(0)
    )

    whole = {
        trial_id
        for trial_id, group in main.items()
        if group == pick.BlindComparisonReadingGroup.WHOLE_AND_SEARCH_READING
    }
    assert len(whole) == pick.MAIN_WHOLE_READING_TRIALS
    assert all(trial_id.startswith("neither-") for trial_id in whole)
    assert set(pilot.values()) == {pick.BlindComparisonReadingGroup.SEARCH_READING}
