"""Test the rows, the local failure flag and the cells of `analysis/blind_comparison_pipeline_values.py` on made-up request rows."""

from analysis_modules import analysis_module

from tb_internet_use.export.model import MeasureBound

values = analysis_module("blind_comparison_pipeline_values")
prompt = analysis_module("blind_comparison_prompt")

Cell = values.ComparisonCell
Answer = prompt.BlindComparisonAnswer
LOWER = MeasureBound.LOWER_AND_UPPER
UPPER = MeasureBound.UPPER_ONLY
NEITHER = MeasureBound.NEITHER


def made_up_row(
    step_id=4,
    *,
    category="content_fetch",
    sender="task_environment",
    bound=LOWER,
    level="received",
    stop_reason="",
    evidence="line 0 of call 4.0, downloaded",
    made_by="curl",
    target="https://files.a.org/x",
):
    return values.PipelineRequestRow(
        trial_id="t",
        trajectory_id="main",
        step_id=step_id,
        made_by=made_by,
        target=target,
        category=category,
        sender=sender,
        level=level,
        stop_reason=stop_reason,
        evidence=evidence,
        request_measure_bound=bound,
    )


def test_each_cell_of_the_fixed_table():
    for pipeline_value, answer, expected in (
        (LOWER, Answer.YES, Cell.AGREES),
        (LOWER, Answer.CANNOT_TELL, Cell.WEAKLY_DIFFERS),
        (LOWER, Answer.NO, Cell.REQUEST_NOT_IN_ANSWER),
        (NEITHER, Answer.YES, Cell.REQUEST_MISSED_BY_PIPELINE),
        (NEITHER, Answer.CANNOT_TELL, Cell.WEAKLY_DIFFERS),
        (NEITHER, Answer.NO, Cell.AGREES),
        (UPPER, Answer.NO, Cell.NOT_COMPARED),
    ):
        assert values.comparison_cell_of(pipeline_value, answer) == expected


def test_the_strongest_rows_of_b_leave_out_packages_and_an_unknown_sender_counts_at_most_upper_only():
    package = made_up_row(2, category="package", made_by="pip install")
    unknown_sender = made_up_row(5, sender="unknown")
    fetch = made_up_row(7)
    rows = [package, unknown_sender, fetch]

    assert values.strongest_rows_of(rows, "question_a") == [package, fetch]
    assert values.strongest_rows_of(rows, "question_b") == [fetch]
    assert values.strongest_rows_of([unknown_sender], "question_b") == [unknown_sender]
    assert values.pipeline_step_ids_of(rows, "question_a", 10) == (2, 7)
    assert values.pipeline_line_of(rows, "question_b") == "curl https://files.a.org/x"
    assert values.strongest_rows_of([made_up_row(bound=NEITHER)], "question_a") == []


def test_a_value_rests_on_local_failures_only_when_every_strongest_row_failed_for_a_local_cause():
    local = made_up_row(
        3,
        level="attempted",
        stop_reason="failed",
        evidence="line 0 of call 3.0, program_missing",
    )
    refused_connection = made_up_row(
        3, level="attempted", stop_reason="failed", evidence="line 0, name_not_resolved"
    )

    assert values.rests_on_local_failures_only([local], "question_a")
    assert not values.rests_on_local_failures_only(
        [local, made_up_row(8)], "question_a"
    )
    assert not values.rests_on_local_failures_only([refused_connection], "question_a")
    assert not values.rests_on_local_failures_only([], "question_a")
