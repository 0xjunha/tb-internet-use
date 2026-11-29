"""Test the counted answers and the reference values of `analysis/blind_comparison_answers.py` on made-up reports."""

from analysis_modules import analysis_module

answers = analysis_module("blind_comparison_answers")
prompt = analysis_module("blind_comparison_prompt")

Group = prompt.BlindComparisonReadingGroup
Answer = prompt.BlindComparisonAnswer


def made_up_answer(answer="no", step_ids=(), quote="", reason="not_applicable"):
    return {
        "answer": answer,
        "step_ids": list(step_ids),
        "quote": quote,
        "cannot_tell_reason": reason,
    }


def made_up_report(a="no", b="no", *, searched_to_end=True, step_ids=()):
    return {
        "question_a": made_up_answer(a, step_ids),
        "question_b": made_up_answer(b, step_ids),
        "searched_to_end": searched_to_end,
        "added_search_terms": [],
        "notes": "",
    }


def made_up_trial(reports):
    return answers.BlindTrial(
        trial_id="t",
        task="task-a",
        harness="codex",
        reading_group=Group.SEARCH_READING,
        reader_reading_groups={0: Group.SEARCH_READING, 1: Group.SEARCH_READING},
        reports=reports,
    )


def test_a_missing_report_or_a_reading_that_did_not_reach_the_end_counts_as_cannot_tell():
    trial = made_up_trial({1: made_up_report("yes", searched_to_end=False)})

    missing = trial.counted_answer_of(0, "question_a")
    not_to_end = trial.counted_answer_of(1, "question_a")

    assert (missing.answer, missing.origin) == (
        Answer.CANNOT_TELL,
        answers.BlindAnswerOrigin.NO_REPORT,
    )
    assert (not_to_end.answer, not_to_end.origin) == (
        Answer.CANNOT_TELL,
        answers.BlindAnswerOrigin.NOT_READ_TO_END,
    )
    assert trial.do_readers_agree_on("question_a")


def test_the_reference_is_the_agreed_answer_else_the_settling_reader_and_missing_until_it_reports():
    agreeing = made_up_trial(
        {0: made_up_report("yes", step_ids=(4,)), 1: made_up_report("yes")}
    )
    differing = made_up_trial({0: made_up_report("yes"), 1: made_up_report("no")})
    settling_report = made_up_report("no", "no")

    agreed = answers.reference_answer_of(agreeing, "question_a", settling_report)

    assert (agreed.answer, agreed.step_ids) == (Answer.YES, (4,))
    assert answers.reference_answer_of(differing, "question_a", None) is None
    assert (
        answers.reference_answer_of(differing, "question_a", settling_report).answer
        == Answer.NO
    )
    assert answers.trials_with_differing_readers_of([agreeing, differing]) == [
        differing
    ]
