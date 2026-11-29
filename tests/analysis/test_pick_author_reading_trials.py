"""Test the groups and the draw of `analysis/pick_author_reading_trials.py` on made-up trials."""

import random

from analysis_modules import analysis_module

author = analysis_module("pick_author_reading_trials")
answers = analysis_module("blind_comparison_answers")
blind_comparison_prompt = analysis_module("blind_comparison_prompt")
pipeline_values = analysis_module("blind_comparison_pipeline_values")


def test_the_author_draw_takes_each_group_by_question_a_and_mixes_them():
    def made_up_trial(trial_id, answer_a):
        return answers.BlindTrial(
            trial_id,
            "task",
            "codex",
            blind_comparison_prompt.BlindComparisonReadingGroup.SEARCH_READING,
            {},
            {
                index: {
                    "question_a": {
                        "answer": answer_a[index],
                        "step_ids": [],
                        "quote": "",
                        "cannot_tell_reason": "not_applicable",
                    },
                    "searched_to_end": True,
                }
                for index in range(2)
            },
        )

    def made_up_values(trial_id, a_value):
        return pipeline_values.PipelineValues(
            trial_id, "task", "codex", a_value, a_value, "a_neither"
        )

    trials = [
        *(made_up_trial(f"no-{i}", ("no", "no")) for i in range(30)),
        *(made_up_trial(f"yes-{i}", ("yes", "yes")) for i in range(8)),
        *(made_up_trial(f"mixed-{i}", ("yes", "no")) for i in range(8)),
    ]
    values = {
        **{f"no-{i}": made_up_values(f"no-{i}", "neither") for i in range(30)},
        **{f"yes-{i}": made_up_values(f"yes-{i}", "lower_and_upper") for i in range(8)},
        **{f"mixed-{i}": made_up_values(f"mixed-{i}", "neither") for i in range(8)},
    }

    drawn = author.draw_author_reading_trials(trials, values, random.Random(0))

    groups = [group for _, group in drawn]
    assert {group: groups.count(group) for group in set(groups)} == {
        author.AuthorReadingGroup.ALL_NO: 20,
        author.AuthorReadingGroup.ALL_YES: 5,
        author.AuthorReadingGroup.MIXED: 5,
    }
    assert groups[:10] != [author.AuthorReadingGroup.ALL_NO] * 10
