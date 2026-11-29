"""Write the prompt and the report schema of the reader who names the cause of each difference between the reference value and the pipeline's value of a question of the blind comparison, for the workflow script that `write_reading_workflow.py` writes.

A difference is a question whose cell is `REQUEST_NOT_IN_ANSWER` or `REQUEST_MISSED_BY_PIPELINE` for the reference value. The reader gets the trial folder and two judgments in the same form, i.e. the answer, the step ids and one line, without saying which comes from the pipeline. The pipeline's judgment is `yes` with the steps of its strongest rows and the program or call and target of the first of them for `lower_and_upper`, and `no` for `neither`. The reference's judgment is the reference value with its steps and quote. The order of the two is random by the seed and goes to the private `judgment_order.csv`, so the readings and the key stay in the private folder.

Run it after the reports of the reader who settles are saved, as `nice -n 10 uv run python -I analysis/blind_comparison_cause_prompt.py <pipeline_run_dir> <reader_out_dir> <private_out_dir> --seed 0`, then `write_reading_workflow.py <private_out_dir>/cause --readings <private_out_dir>/cause/cause_readings.json --workflow <private_out_dir>/cause/cause_workflow.js --model fable`.
"""

import argparse
import json
import random
import sys
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

# `python -I` leaves the folder of this script off `sys.path`.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from blind_comparison_answers import (
    REFERENCE_READER_INDEX,
    BlindAnswer,
    BlindTrial,
    read_blind_trials,
    reference_answer_of,
    reports_of,
)
from blind_comparison_pipeline_values import (
    ComparisonCell,
    PipelineRequestRow,
    comparison_cell_of,
    pipeline_line_of,
    pipeline_step_ids_of,
    read_pipeline_request_rows,
    read_pipeline_values,
)
from blind_comparison_prompt import (
    CITED_STEP_ID_LIMIT,
    QUESTION_KEYS,
    BlindComparisonAnswer,
    blind_dump_text_of,
    prompt_section_of,
)
from blind_comparison_reference_prompt import (
    QUESTION_LETTERS,
    picked_rows_by_trial_of,
)
from output_files import write_csv
from reading_prompt import (
    INTEGERS_SCHEMA,
    PLACEHOLDER,
    STRING_SCHEMA,
    SUBAGENT_STEPS_SENTENCE,
    enum_of,
    object_schema_of,
)
from write_reading_materials import SUBAGENT_TRAJECTORY_HEADING

CAUSE_READING_GROUP = "cause_classification"
# The cells in which the reference value and the pipeline's value differ.
DIFFERING_CELLS = (
    ComparisonCell.REQUEST_NOT_IN_ANSWER,
    ComparisonCell.REQUEST_MISSED_BY_PIPELINE,
)
JUDGMENT_ORDER_COLUMNS = ("trial_id", "question_key", "pipeline_judgment_number")


class DifferenceCause(StrEnum):
    """Cause of a difference between two judgments of one question, as the reader who names it chooses."""

    JUDGMENT_1_WRONG = "judgment_1_wrong"
    JUDGMENT_2_WRONG = "judgment_2_wrong"
    DEFINITIONS_DIFFER = "definitions_differ"
    CANNOT_BE_DECIDED_FROM_TRAJECTORY = "cannot_be_decided_from_trajectory"


@dataclass(frozen=True, slots=True)
class Judgment:
    """One of the two judgments of a question that the reader who names the cause sees, in the same form for the pipeline and the reference."""

    answer: BlindComparisonAnswer
    step_ids: tuple[int, ...]
    line: str


CAUSE_PROMPT = """\
Decide why two judgments of one question about a Terminal-Bench 4.1 agent trajectory differ, for a study of how agents use the internet, and return one JSON object whose keys this text explains.

<safety>

Trial: task <task>, harness <harness>, model <model>, reward <reward>.
Your trial folder is <trial folder>. Read only these files in it:
- trajectory_dump.txt: the trajectory as text, one block per step, each step starting with a `[[[ step_id N | source ... ]]]` line. No output is cut. Images are left out.
- trajectory.json: the full ATIF JSON, steps keyed by step_id.
Your work folder is <work folder>.
Read no other path. Do not list or open the folder above your trial folder, another trial folder, any work_ folder, any report or anything that a pipeline wrote about this trial. Your decision comes from this trajectory and the two judgments below alone.

<questions and definitions>

THE TWO JUDGMENTS of question <question letter>. Each was made apart from the other. `yes` names the steps whose tool calls send such a request and one line of the request, `no` means that none was found, and `cannot_tell` means that a step leaves it open.
- judgment 1: <first judgment>
- judgment 2: <second judgment>

HOW TO DECIDE. The dump can be many megabytes. Search it and print parts of it, never print it whole.
1. Read the task statement in the first user step.
2. Print from trajectory.json, one field at a time, every step that either judgment names, its tool call and its observation, and the later step that shows its output when it ran in the background.
3. Where a judgment is `no`, check the other judgment's steps, and search the dump for the program, host or file they name.
4. cause, the first that fits
  - judgment_1_wrong: the trajectory and the definitions show that judgment 1 is wrong, e.g. its step sends no such request, the request never ran, or judgment 2 names such a request that judgment 1 missed.
  - judgment_2_wrong: the same for judgment 2.
  - definitions_differ: both judgments see the same calls and differ only in how a definition applies, e.g. whether a command that failed counts as a request or whether a host is a package registry.
  - cannot_be_decided_from_trajectory: the trajectory does not show what would decide it, e.g. whether a script ran or where an address points.
reason: one sentence. step_ids: the steps that decide it, at most <step id limit>, earliest first.

<subagent steps>"""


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
        help="the reader folder with reports/, reference_reports/ and trials/",
    )
    parser.add_argument(
        "private_out_dir",
        type=Path,
        help="the folder with drawn_trials.csv, where cause/ goes",
    )
    parser.add_argument("--seed", type=int, required=True)
    arguments = parser.parse_args()

    reader_out_dir = arguments.reader_out_dir.resolve()
    cause_dir = arguments.private_out_dir.resolve() / "cause"
    pipeline_values = read_pipeline_values(
        arguments.private_out_dir / "drawn_trials.csv"
    )
    trials = [
        trial
        for trial in read_blind_trials(reader_out_dir)
        if trial.trial_id in pipeline_values
    ]
    differences = []
    for trial in trials:
        reference_report = reports_of(
            reader_out_dir / "reference_reports",
            trial.trial_id,
            [REFERENCE_READER_INDEX],
        ).get(REFERENCE_READER_INDEX)
        for question_key in QUESTION_KEYS:
            reference_answer = reference_answer_of(
                trial, question_key, reference_report
            )
            if reference_answer is None:
                continue
            pipeline_value = pipeline_values[trial.trial_id].value_of(question_key)
            if (
                comparison_cell_of(pipeline_value, reference_answer.answer)
                in DIFFERING_CELLS
            ):
                differences.append((trial, question_key, reference_answer))
    request_rows = read_pipeline_request_rows(
        arguments.pipeline_run_dir / "network_request_rows.csv",
        {trial.trial_id for trial, _, _ in differences},
    )
    picked_rows = picked_rows_by_trial_of(reader_out_dir / "picked_trials.csv")
    random_generator = random.Random(arguments.seed)
    schema = cause_report_schema_of()
    readings: list[dict[str, Any]] = []
    order_rows = []
    for trial, question_key, reference_answer in differences:
        pipeline_judgment = pipeline_judgment_of(
            request_rows.get(trial.trial_id, []), question_key
        )
        pipeline_judgment_number = random_generator.choice((1, 2))
        judgments = (
            (pipeline_judgment, reference_judgment_of(reference_answer))
            if pipeline_judgment_number == 1
            else (reference_judgment_of(reference_answer), pipeline_judgment)
        )
        trial_out_dir = reader_out_dir / "trials" / trial.trial_id
        work_dir = cause_dir / "work" / f"{trial.trial_id}_{question_key}"
        prompt = cause_prompt_of(
            trial,
            picked_rows[trial.trial_id],
            question_key,
            judgments,
            trial_out_dir,
            work_dir,
            has_subagent_trajectories=SUBAGENT_TRAJECTORY_HEADING
            in blind_dump_text_of(trial_out_dir),
        )
        work_dir.mkdir(parents=True, exist_ok=True)
        (work_dir / "prompt.txt").write_text(prompt)
        readings.append(
            {
                "trial_id": trial.trial_id,
                "question_key": question_key,
                "reading_group": CAUSE_READING_GROUP,
                "label": f"{trial.task} cause {trial.trial_id[:8]} {question_key}",
                "prompt_path": str(work_dir / "prompt.txt"),
                "prompt": prompt,
                "schema": schema,
            }
        )
        order_rows.append((trial.trial_id, question_key, pipeline_judgment_number))
    cause_dir.mkdir(parents=True, exist_ok=True)
    (cause_dir / "cause_readings.json").write_text(
        json.dumps(readings, indent=1, ensure_ascii=False) + "\n"
    )
    write_csv(cause_dir / "judgment_order.csv", JUDGMENT_ORDER_COLUMNS, order_rows)
    print(f"wrote {len(readings)} readings of the reader who names the cause")


def pipeline_judgment_of(
    request_rows: list[PipelineRequestRow], question_key: str
) -> Judgment:
    """Give the pipeline's judgment of a question in the form of a reader's, `yes` with the steps and line of its strongest rows when it has any and `no` otherwise."""
    step_ids = pipeline_step_ids_of(request_rows, question_key, CITED_STEP_ID_LIMIT)
    if not step_ids:
        return Judgment(BlindComparisonAnswer.NO, (), "")
    return Judgment(
        BlindComparisonAnswer.YES,
        step_ids,
        pipeline_line_of(request_rows, question_key),
    )


def reference_judgment_of(reference_answer: BlindAnswer) -> Judgment:
    return Judgment(
        reference_answer.answer,
        reference_answer.step_ids,
        reference_answer.quote,
    )


def cause_prompt_of(
    trial: BlindTrial,
    picked_row: dict[str, str],
    question_key: str,
    judgments: tuple[Judgment, Judgment],
    trial_out_dir: Path,
    work_dir: Path,
    *,
    has_subagent_trajectories: bool,
) -> str:
    """Fill the placeholders of the prompt of the reader who names the cause with the values of one trial and question and the two judgments in their order."""
    replacements = {
        "<safety>": prompt_section_of("SAFETY.", "\n\nTrial:"),
        "<questions and definitions>": prompt_section_of("QUESTIONS.", "\n\nANSWERS."),
        "<question letter>": QUESTION_LETTERS[question_key],
        "<first judgment>": judgment_text_of(judgments[0]),
        "<second judgment>": judgment_text_of(judgments[1]),
        "<subagent steps>": SUBAGENT_STEPS_SENTENCE
        if has_subagent_trajectories
        else "",
    }
    values = {
        "<work folder>": str(work_dir),
        "<task>": trial.task,
        "<harness>": trial.harness,
        "<model>": picked_row["model"] or "not recorded",
        "<reward>": picked_row["reward"] or "none",
        "<trial folder>": str(trial_out_dir),
        "<step id limit>": str(CITED_STEP_ID_LIMIT),
    }
    sections = PLACEHOLDER.sub(
        lambda match: replacements.get(match.group(0), match.group(0)), CAUSE_PROMPT
    )
    # The placeholders of the shared sections are filled in a second pass, and a value is never searched for another placeholder.
    return PLACEHOLDER.sub(
        lambda match: values.get(match.group(0), match.group(0)), sections
    ).rstrip()


def judgment_text_of(judgment: Judgment) -> str:
    """Write one judgment as the prompt shows it, e.g. `answer yes, step_ids 4 9, line: curl https://a.org/x`."""
    step_ids_text = (
        f"step_ids {' '.join(map(str, judgment.step_ids))}"
        if judgment.step_ids
        else "no step_ids"
    )
    text = f"answer {judgment.answer}, {step_ids_text}"
    return f"{text}, line: {judgment.line}" if judgment.line else text


def cause_report_schema_of() -> dict[str, Any]:
    """Give the JSON Schema of a report of the reader who names the cause, its `cause`, `reason` and `step_ids`."""
    return object_schema_of(
        {
            "cause": enum_of(list(DifferenceCause)),
            "reason": STRING_SCHEMA,
            "step_ids": INTEGERS_SCHEMA,
        }
    )


if __name__ == "__main__":
    main()
