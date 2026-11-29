"""Write the prompt and the report schema of the reader who settles each trial of the blind comparison on which the two readers gave different answers, for the workflow script that `write_reading_workflow.py` writes.

The reader who settles gets the trial folder and the answers of both readers, i.e. for each question the answer, the reason of a `cannot_tell`, the step ids and the quote, and never a pipeline value. It answers both questions with the definitions and the answer schema of the readers, so that B stays within A, and the comparison takes its answer only for a question on which the readers differ. A reading counts as `cannot_tell` when it has no report or did not reach the end, as `blind_comparison_answers.py` counts it.

Run it after `write_reports.py` as `uv run python -I analysis/blind_comparison_reference_prompt.py <reader_out_dir>`, then `write_reading_workflow.py <reader_out_dir> --readings <reader_out_dir>/reference_readings.json --workflow <reader_out_dir>/reference_workflow.js --model fable`.
"""

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any

# `python -I` leaves the folder of this script off `sys.path`.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from blind_comparison_answers import (
    REFERENCE_READER_INDEX,
    BlindAnswer,
    BlindAnswerOrigin,
    BlindTrial,
    read_blind_trials,
    trials_with_differing_readers_of,
)
from blind_comparison_prompt import (
    CITED_STEP_ID_LIMIT,
    QUESTION_KEYS,
    READER_COUNT,
    SEARCH_READING_NO_LINE,
    blind_answer_schema_of,
    blind_dump_text_of,
    prompt_section_of,
)
from reading_prompt import (
    PLACEHOLDER,
    STRING_SCHEMA,
    SUBAGENT_STEPS_SENTENCE,
    object_schema_of,
)
from write_reading_materials import SUBAGENT_TRAJECTORY_HEADING

# The reading group of a reading of the reader who settles, which is its schema key in the workflow script.
REFERENCE_READING_GROUP = "reference_reading"
# The work folder of the reader who settles, inside the trial folder.
REFERENCE_WORK_DIR_NAME = "work_reference"
# The meaning of `no` for the reader who settles, in place of that of a reader who searches.
REFERENCE_NO_LINE = "- no: neither the steps that the readers cite nor your own reading shows such a request. step_ids and quote stay empty."
# The letter of each question in the text of the prompt, by its key.
QUESTION_LETTERS = {"question_a": "A", "question_b": "B"}

REFERENCE_PROMPT = """\
Settle the questions about one Terminal-Bench 4.1 agent trajectory on which two readers of a study of how agents use the internet gave different answers, and return one JSON object whose keys this text explains.

<safety>

Trial: task <task>, harness <harness>, model <model>, reward <reward>.
Your trial folder is <trial folder>. Read only these files in it:
- trajectory_dump.txt: the trajectory as text, one block per step, each step starting with a `[[[ step_id N | source ... ]]]` line. No output is cut. Images are left out.
- trajectory.json: the full ATIF JSON, steps keyed by step_id.
- your work folder <work folder>.
Read no other path. Do not list or open the folder above your trial folder, another trial folder, a work_ folder of a reader, a report of a reader or anything that a pipeline wrote about this trial, e.g. a list of requests or a spreadsheet. Your answers come from this trajectory and the two readings below alone.

<definitions and answers>

THE TWO READINGS. Each reader read the trajectory alone and answered both questions. A reading counts as cannot_tell when the reader gave no report or did not get through the whole trajectory.
<readings>

HOW TO SETTLE. The dump can be many megabytes. Search it and print parts of it, never print it whole.
1. Read the task statement in the first user step.
2. Print from trajectory.json, one field at a time, every step that either reader cites, its tool call and its observation, and the later step that shows its output when it ran in the background.
3. Where a reader answers no or cannot_tell, look for what would settle it, e.g. search the dump for the program, host or file of the other reader's steps and for a later step that shows whether it ran and where it went. A file that an earlier step wrote can hold a request, so search for each later run or import of it.
4. Answer each question by the definitions above, not by which reader sounds surer, and give your own step_ids and quote. Answer both questions, also one on which the readers agree, so that B stays within A.

<subagent steps>A quote is under 15 words, copied from the step. `notes`: at most 150 words on which reading you followed for each question and why."""


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument(
        "reader_out_dir",
        type=Path,
        help="the reader folder with picked_trials.csv, readings.json, reports/ and trials/",
    )
    arguments = parser.parse_args()

    reader_out_dir = arguments.reader_out_dir.resolve()
    picked_rows = picked_rows_by_trial_of(reader_out_dir / "picked_trials.csv")
    schema = reference_report_schema_of()
    readings: list[dict[str, Any]] = []
    for trial in trials_with_differing_readers_of(read_blind_trials(reader_out_dir)):
        picked_row = picked_rows[trial.trial_id]
        trial_out_dir = reader_out_dir / "trials" / trial.trial_id
        work_dir = trial_out_dir / REFERENCE_WORK_DIR_NAME
        prompt = reference_prompt_of(
            trial,
            picked_row,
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
                "reader_index": REFERENCE_READER_INDEX,
                "reading_group": REFERENCE_READING_GROUP,
                "label": f"{trial.task} reference {trial.trial_id[:8]}",
                "prompt_path": str(work_dir / "prompt.txt"),
                "prompt": prompt,
                "schema": schema,
            }
        )
    (reader_out_dir / "reference_readings.json").write_text(
        json.dumps(readings, indent=1, ensure_ascii=False) + "\n"
    )
    print(f"wrote {len(readings)} readings of the reader who settles")


def reference_prompt_of(
    trial: BlindTrial,
    picked_row: dict[str, str],
    trial_out_dir: Path,
    work_dir: Path,
    *,
    has_subagent_trajectories: bool,
) -> str:
    """Fill the placeholders of the prompt of the reader who settles with the values of one trial and the readings of its two readers."""
    replacements = {
        "<safety>": prompt_section_of("SAFETY.", "\n\nTrial:"),
        "<definitions and answers>": prompt_section_of(
            "QUESTIONS.", "\n\nHOW TO READ."
        ).replace(SEARCH_READING_NO_LINE, REFERENCE_NO_LINE),
        "<readings>": readings_text_of(trial),
        "<subagent steps>": SUBAGENT_STEPS_SENTENCE
        if has_subagent_trajectories
        else "",
    }
    values = {
        "<work folder>": str(work_dir),
        "<task>": picked_row["task"],
        "<harness>": picked_row["harness"],
        "<model>": picked_row["model"] or "not recorded",
        "<reward>": picked_row["reward"] or "none",
        "<trial folder>": str(trial_out_dir),
        "<step id limit>": str(CITED_STEP_ID_LIMIT),
    }
    sections = PLACEHOLDER.sub(
        lambda match: replacements.get(match.group(0), match.group(0)),
        REFERENCE_PROMPT,
    )
    # The placeholders of the shared sections are filled in a second pass, and a value is never searched for another placeholder.
    return PLACEHOLDER.sub(
        lambda match: values.get(match.group(0), match.group(0)), sections
    )


def readings_text_of(trial: BlindTrial) -> str:
    """Write for each question whether the readers agree and each reader's answer, reason, step ids and quote, one line per reader."""
    lines = []
    for question_key in QUESTION_KEYS:
        agreement = (
            "the readers agree"
            if trial.do_readers_agree_on(question_key)
            else "the readers differ"
        )
        lines.append(f"Question {QUESTION_LETTERS[question_key]}, {agreement}.")
        lines += [
            f"- reader {reader_index + 1}: {answer_text_of(trial.counted_answer_of(reader_index, question_key))}"
            for reader_index in range(READER_COUNT)
        ]
    return "\n".join(lines)


def answer_text_of(answer: BlindAnswer) -> str:
    """Write one answer as the readings section shows it, e.g. `answer yes, step_ids 4 9, quote: curl -sL https://a.org/x`."""
    if answer.origin == BlindAnswerOrigin.NO_REPORT:
        return "answer cannot_tell, since the reader gave no report"
    if answer.origin == BlindAnswerOrigin.NOT_READ_TO_END:
        return "answer cannot_tell, since the reader did not get through the whole trajectory"
    parts = [f"answer {answer.answer}"]
    if answer.answer == "cannot_tell":
        parts.append(f"cannot_tell_reason {answer.cannot_tell_reason}")
    parts.append(
        f"step_ids {' '.join(map(str, answer.step_ids))}"
        if answer.step_ids
        else "no step_ids"
    )
    text = ", ".join(parts)
    return f"{text}, quote: {answer.quote}" if answer.quote else text


def reference_report_schema_of() -> dict[str, Any]:
    """Give the JSON Schema of a report of the reader who settles, the answer of each question as a reader gives it and `notes`."""
    return object_schema_of(
        {
            **dict.fromkeys(QUESTION_KEYS, blind_answer_schema_of()),
            "notes": STRING_SCHEMA,
        }
    )


def picked_rows_by_trial_of(path: Path) -> dict[str, dict[str, str]]:
    """Read `picked_trials.csv` into its rows by trial id."""
    with path.open(newline="") as csv_file:
        return {row["trial_id"]: row for row in csv.DictReader(csv_file)}


if __name__ == "__main__":
    main()
