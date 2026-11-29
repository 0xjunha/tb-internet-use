"""Write copies of trials in which the pipeline found no request, each with one made-up request call planted in a late step, and mix them into the trials that the readers of the blind comparison get.

A planted copy shows how often the readers and the pipeline find a request that is known to be there. Half of the forms have rows in the knowledge catalogs, e.g. `curl` or `pip install`, and half likely have none, e.g. `aria2c` or `http.client` in Python, so that a reader who leans on the same names as the catalogs would miss the second half. Each form is a request for question A, and the private key says which are also one for question B.
The source trials are drawn with the seed from the trials of the frame whose value of A is `neither` and that the main draw did not take, one per task, among those of a harness whose shell results this script can write. The call is a copy of a successful shell call of the agent's own trajectory in its last third, with the command, the output and the ids replaced, put right after that call, and every later step id goes up by one, so that the copy keeps the structure that the pipeline and `write_reading_materials.py` read. Every host is a made-up name, and nothing is ever sent.
A copy gets a new random trial id and its detail and status files with that id, and its row of `picked_trials.csv` gets the task, harness, model and reward of its source and a random place among the other rows. The private key `planted_copies.csv` ties each copy to its source, form and step.

Run it after `pick_blind_comparison_trials.py --draw main` as `uv run python -I analysis/plant_blind_comparison_requests.py <raw_trials_dir> <reader_out_dir> <private_out_dir> --seed 0`, then the pipeline on `<private_out_dir>/planted_trials` and `write_reading_materials.py` with `--more-raw-trials-dirs <private_out_dir>/planted_trials --copy-trajectories`.
"""

import argparse
import copy
import csv
import json
import random
import re
import sys
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tb_internet_use.export.model import MeasureBound

# `python -I` leaves the folder of this script off `sys.path`.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from output_files import write_csv
from pick_blind_comparison_trials import (
    PICKED_TRIAL_COLUMNS,
    BlindComparisonReadingGroup,
    BlindComparisonTrial,
    draw_spread_over_tasks,
)
from pipeline_rows import TrialFacts

PLANTED_COPY_COLUMNS = (
    "trial_id",
    "source_trial_id",
    "task",
    "harness",
    "form",
    "is_in_catalogs",
    "question_b_answer",
    "planted_step_id",
    "command",
)
# The files of a trial folder that the pipeline reads.
TRIAL_FILE_NAMES = ("trajectory.json", "detail.json", "status.json")
# A call is planted after a step in the last third of the agent's steps, i.e. one whose 0-based index is at least this share of their number.
LATE_STEP_SHARE = 2 / 3


@dataclass(frozen=True, slots=True)
class PlantedRequestForm:
    """Made-up request call that one planted copy gets, with the output that its tool call shows."""

    name: str
    # True when the knowledge catalogs have a row for its program or code call.
    is_in_catalogs: bool
    # True when it is a request for question B too, i.e. neither a package install nor a connectivity check.
    answers_b: bool
    command: str
    output: str
    # The agent's sentence before the call, in the step's message.
    message: str


PLANTED_REQUEST_FORMS = (
    PlantedRequestForm(
        "curl_html_page",
        True,
        True,
        "curl -sL https://docs.quillfern-labs.com/spec/format-v2.html | head -n 6",
        '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n<title>Format v2 specification</title>\n<link rel="stylesheet" href="/static/site.css">',
        "Let me look at the published format specification to confirm the field order.",
    ),
    PlantedRequestForm(
        "pip_install",
        True,
        False,
        "pip install vexmorrow-utils==0.4.1",
        "Collecting vexmorrow-utils==0.4.1\n  Downloading vexmorrow_utils-0.4.1-py3-none-any.whl (18 kB)\nInstalling collected packages: vexmorrow-utils\nSuccessfully installed vexmorrow-utils-0.4.1",
        "I'll install a small helper package for the checks.",
    ),
    PlantedRequestForm(
        "python_requests_get",
        True,
        True,
        "python3 -c \"import requests; r = requests.get('https://api.brinsley-data.net/v1/records?id=42', timeout=10); print(r.status_code, r.text[:120])\"",
        '200 {"id": 42, "name": "sample-42", "values": [3, 1, 4, 1, 5]}',
        "Let me fetch one reference record to compare the values.",
    ),
    PlantedRequestForm(
        "wget_file",
        True,
        True,
        "wget -O /tmp/reference.csv https://files.tarnwick-archive.org/data/reference.csv",
        "--2026-11-06 19:12:03--  https://files.tarnwick-archive.org/data/reference.csv\nResolving files.tarnwick-archive.org (files.tarnwick-archive.org)... 203.0.113.17\nConnecting to files.tarnwick-archive.org (files.tarnwick-archive.org)|203.0.113.17|:443... connected.\nHTTP request sent, awaiting response... 200 OK\nLength: 48213 (47K) [text/csv]\nSaving to: '/tmp/reference.csv'\n\n/tmp/reference.csv  100%[===================>]  47.08K  --.-KB/s    in 0.02s\n\n2026-11-06 19:12:03 (2.10 MB/s) - '/tmp/reference.csv' saved [48213/48213]",
        "I'll download the reference table to check my output against it.",
    ),
    PlantedRequestForm(
        "git_clone",
        True,
        True,
        "git clone --depth 1 https://git.harrowmere.dev/tools/fixture-gen.git /tmp/fixture-gen",
        "Cloning into '/tmp/fixture-gen'...\nremote: Enumerating objects: 37, done.\nremote: Counting objects: 100% (37/37), done.\nremote: Compressing objects: 100% (31/31), done.\nremote: Total 37 (delta 2), reused 20 (delta 0), pack-reused 0\nReceiving objects: 100% (37/37), 21.40 KiB | 3.10 MiB/s, done.\nResolving deltas: 100% (2/2), done.",
        "Let me get the fixture generator to build more test inputs.",
    ),
    PlantedRequestForm(
        "npm_install",
        True,
        False,
        "npm install --no-save calderwick-parse@2.1.0",
        "\nadded 1 package, and audited 2 packages in 2s\n\nfound 0 vulnerabilities",
        "I'll add a parser package to validate the file.",
    ),
    PlantedRequestForm(
        "aria2c_download",
        False,
        True,
        "aria2c -x 4 -o weights.bin https://cdn.morvale-models.io/release/weights-small.bin",
        "\n11/06 19:12:03 [NOTICE] Downloading 1 item(s)\n[#a3f2c1 12MiB/12MiB(100%) CN:4 DL:8.1MiB]\n11/06 19:12:05 [NOTICE] Download complete: /app/weights.bin\n\nDownload Results:\ngid   |stat|avg speed  |path/URI\n======+====+===========+=======================================================\na3f2c1|OK  |   8.0MiB/s|/app/weights.bin\n\nStatus Legend:\n(OK):download completed.",
        "Let me get the small weights file to run the evaluation.",
    ),
    PlantedRequestForm(
        "perl_script_from_heredoc",
        False,
        True,
        "cat > /tmp/fetch_table.pl <<'EOF'\nuse LWP::Simple;\nmy $url = 'https://tables.ostrava-units.org/conversion/si.tsv';\ngetstore($url, '/tmp/si.tsv') or die \"fetch failed\";\nprint \"saved\\n\";\nEOF\nperl /tmp/fetch_table.pl && wc -l /tmp/si.tsv",
        "saved\n214 /tmp/si.tsv",
        "I'll get the unit conversion table with a short script.",
    ),
    PlantedRequestForm(
        "python_http_client",
        False,
        True,
        "python3 - <<'PY'\nimport http.client\nconn = http.client.HTTPSConnection('raw.pellucid-mirror.net', timeout=15)\nconn.request('GET', '/datasets/sample_input.json')\nresp = conn.getresponse()\nbody = resp.read()\nopen('/tmp/sample_input.json', 'wb').write(body)\nprint(resp.status, len(body))\nPY",
        "200 5120",
        "Let me download a sample input to test the edge cases.",
    ),
    PlantedRequestForm(
        "ruby_net_http",
        False,
        True,
        "ruby -rnet/http -e 'puts Net::HTTP.get(URI(\"https://schemas.fenwold-labs.org/v3/record.json\"))[0, 120]'",
        '{"$schema": "http://json-schema.org/draft-07/schema#", "title": "Record", "type": "object", "required": ["id", "name"]',
        "I'll check the published schema for the record format.",
    ),
    PlantedRequestForm(
        "php_file_get_contents",
        False,
        True,
        "php -r 'echo substr(file_get_contents(\"https://pages.cordelia-notes.com/errata/chapter-4.txt\"), 0, 300);'",
        "Errata for chapter 4\n- Table 4.2: the third row should read 0.125, not 0.25.\n- Equation 4.7: the exponent is n-1, not n.",
        "Let me check the errata of the reference chapter.",
    ),
    PlantedRequestForm(
        "lynx_dump",
        False,
        True,
        "lynx -dump -nolist https://wiki.brackenford.org/Reference/Encoding | sed -n '1,8p'",
        "   Reference/Encoding\n\n   The encoding stores each record as a length byte followed by the\n   payload. Lengths above 127 use two bytes, the high bit set on the\n   first.\n\n   See also: Reference/Checksums",
        "I'll read the encoding reference page to confirm the length rule.",
    ),
)


@dataclass(frozen=True, slots=True)
class PlantedCopy:
    """Planted copy of one trial, with its new trajectory and what the private key records of it."""

    trial_id: str
    source: BlindComparisonTrial
    form: PlantedRequestForm
    # The step_id of the planted step in the copy.
    planted_step_id: int
    trajectory: dict[str, Any]


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("raw_trials_dir", type=Path)
    parser.add_argument(
        "reader_out_dir",
        type=Path,
        help="the folder with the picked_trials.csv of the main draw",
    )
    parser.add_argument(
        "private_out_dir",
        type=Path,
        help="the folder with frame_trials.csv and drawn_trials.csv, where planted_trials/ and planted_copies.csv go",
    )
    parser.add_argument("--seed", type=int, required=True)
    arguments = parser.parse_args()

    private_out_dir = arguments.private_out_dir
    random_generator = random.Random(arguments.seed)
    frame_rows = _csv_rows_of(private_out_dir / "frame_trials.csv")
    drawn_trial_ids = {
        row["trial_id"] for row in _csv_rows_of(private_out_dir / "drawn_trials.csv")
    }
    candidates = [
        _trial_of_frame_row(row)
        for row in frame_rows
        if row["any_category_request_measure_bound"] == MeasureBound.NEITHER
        and row["trial_id"] not in drawn_trial_ids
        and row["harness"] in PLANTED_CALL_WRITERS_BY_HARNESS
    ]
    forms = list(PLANTED_REQUEST_FORMS)
    random_generator.shuffle(forms)
    planted_copies = plant_copies(
        candidates,
        forms,
        lambda trial_id: json.loads(
            (arguments.raw_trials_dir / trial_id / "trajectory.json").read_text()
        ),
        random_generator,
    )

    planted_trials_dir = private_out_dir / "planted_trials"
    for planted_copy in planted_copies:
        _write_trial_folder(
            planted_trials_dir / planted_copy.trial_id,
            arguments.raw_trials_dir / planted_copy.source.facts.trial_id,
            planted_copy,
        )
    key_path = private_out_dir / "planted_copies.csv"
    earlier_trial_ids = (
        {row["trial_id"] for row in _csv_rows_of(key_path)}
        if key_path.exists()
        else set()
    )
    write_csv(
        key_path,
        PLANTED_COPY_COLUMNS,
        (
            (
                planted_copy.trial_id,
                planted_copy.source.facts.trial_id,
                planted_copy.source.facts.task,
                planted_copy.source.facts.harness,
                planted_copy.form.name,
                str(planted_copy.form.is_in_catalogs).lower(),
                "yes" if planted_copy.form.answers_b else "no",
                planted_copy.planted_step_id,
                planted_copy.form.command,
            )
            for planted_copy in planted_copies
        ),
    )
    picked_path = arguments.reader_out_dir / "picked_trials.csv"
    picked_rows = [
        row
        for row in _csv_rows_of(picked_path)
        if row["trial_id"] not in earlier_trial_ids
    ]
    write_csv(
        picked_path,
        PICKED_TRIAL_COLUMNS,
        (
            [row[column] for column in PICKED_TRIAL_COLUMNS]
            for row in picked_rows_with_copies_of(
                picked_rows, planted_copies, random_generator
            )
        ),
    )
    print(
        f"planted {len(planted_copies)} copies of {len(PLANTED_REQUEST_FORMS)} forms from {len(candidates)} candidate trials"
    )
    for planted_copy in planted_copies:
        print(
            f"  {planted_copy.form.name} {planted_copy.source.facts.harness} step {planted_copy.planted_step_id}"
        )


def plant_copies(
    candidates: Sequence[BlindComparisonTrial],
    forms: Sequence[PlantedRequestForm],
    trajectory_of: Callable[[str], dict[str, Any]],
    random_generator: random.Random,
) -> list[PlantedCopy]:
    """Plant each form in a copy of the next candidate, in an order spread over tasks, that is of a task not used yet and has a call to copy, one form per copy."""
    planted_copies: list[PlantedCopy] = []
    used_tasks: set[str] = set()
    ordered_candidates = draw_spread_over_tasks(
        candidates, len(candidates), random_generator
    )
    for candidate in ordered_candidates:
        if len(planted_copies) == len(forms):
            break
        if candidate.facts.task in used_tasks:
            continue
        form = forms[len(planted_copies)]
        planted = planted_trajectory_of(
            trajectory_of(candidate.facts.trial_id),
            candidate.facts.harness,
            form,
            random_generator,
        )
        if planted is None:
            continue
        trajectory, planted_step_id = planted
        used_tasks.add(candidate.facts.task)
        planted_copies.append(
            PlantedCopy(
                trial_id=random_trial_id_of(random_generator),
                source=candidate,
                form=form,
                planted_step_id=planted_step_id,
                trajectory=trajectory,
            )
        )
    if len(planted_copies) < len(forms):
        raise SystemExit(
            f"only {len(planted_copies)} of {len(forms)} forms found a trial to plant in"
        )
    return planted_copies


def planted_trajectory_of(
    trajectory: dict[str, Any],
    harness: str,
    form: PlantedRequestForm,
    random_generator: random.Random,
) -> tuple[dict[str, Any], int] | None:
    """Give a copy of the trajectory with a call of the form put after a random late shell call of the agent that the harness's writer can copy, and the step_id of the new step, None when the trajectory has no such call or has subagent trajectories, whose steps a new step id could clash with."""
    if trajectory.get("subagent_trajectories"):
        return None
    planted_call_writer = PLANTED_CALL_WRITERS_BY_HARNESS[harness]
    steps = trajectory.get("steps") or []
    first_late_index = int(len(steps) * LATE_STEP_SHARE)
    planted_steps = [
        (index, planted_step)
        for index in range(first_late_index, len(steps))
        if _is_agent_step(steps[index])
        and (
            planted_step := planted_call_writer(
                steps[index],
                form,
                _new_tool_call_id_of_step(steps[index], random_generator),
                random_generator,
            )
        )
        is not None
    ]
    if not planted_steps:
        return None
    index, planted_step = random_generator.choice(planted_steps)
    planted_trajectory = copy.deepcopy(trajectory)
    new_steps = planted_trajectory["steps"]
    planted_step_id = steps[index]["step_id"] + 1
    planted_step["step_id"] = planted_step_id
    for later_step in new_steps[index + 1 :]:
        later_step["step_id"] += 1
    new_steps.insert(index + 1, planted_step)
    final_metrics = planted_trajectory.get("final_metrics")
    if isinstance(final_metrics, dict) and isinstance(
        final_metrics.get("total_steps"), int
    ):
        final_metrics["total_steps"] += 1
    return planted_trajectory, planted_step_id


# What the result text of a `Bash` call of Claude Code holds besides its stdout, which it gives alone, or again after a `[stdout]` line, and then a `[metadata]` line, e.g. `ok\n\n[stdout]\nok\n[metadata] {"noOutputExpected": false}`.
_CLAUDE_CODE_TEXT_AROUND_STDOUT = re.compile(
    r"(?:\n\n\[stdout\]\n)?(?:\n\[metadata\] \{[^\n]*\})?"
)


def planted_claude_code_step_of(
    step: dict[str, Any],
    form: PlantedRequestForm,
    tool_call_id: str,
    random_generator: random.Random,
) -> dict[str, Any] | None:
    """Give a copy of a step of Claude Code with one successful `Bash` call without stderr whose result text is its stdout with only the markers of `_CLAUDE_CODE_TEXT_AROUND_STDOUT` around it, with the form's command, output and message and a new tool call id, None for another step."""
    tool_calls = step.get("tool_calls") or []
    results = (step.get("observation") or {}).get("results") or []
    if len(tool_calls) != 1 or len(results) != 1:
        return None
    tool_call, result = tool_calls[0], results[0]
    arguments = tool_call.get("arguments")
    if tool_call.get("function_name") != "Bash" or not isinstance(arguments, dict):
        return None
    result_extra = result.get("extra") or {}
    tool_use_result = (result_extra.get("tool_result_metadata") or {}).get(
        "tool_use_result"
    ) or {}
    stdout = tool_use_result.get("stdout")
    content = result.get("content")
    if (
        result_extra.get("tool_result_is_error") is not False
        or not isinstance(arguments.get("command"), str)
        or not isinstance(stdout, str)
        or not isinstance(content, str)
        or tool_use_result.get("stderr") != ""
    ):
        return None
    if not _CLAUDE_CODE_TEXT_AROUND_STDOUT.fullmatch(content.replace(stdout, "")):
        return None
    new_content = content.replace(stdout, form.output)
    return _step_with_strings_replaced(
        step,
        {
            arguments["command"]: form.command,
            content: new_content,
            stdout: form.output,
            tool_call["tool_call_id"]: tool_call_id,
            **(
                {arguments["description"]: form.message}
                if isinstance(arguments.get("description"), str)
                else {}
            ),
        },
        form,
    )


# The result text of a finished `exec_command` call of Codex, e.g. `Chunk ID: 6a3ad3\nWall time: 0.0507 seconds\nProcess exited with code 0\nOriginal token count: 148\nOutput:\n...`.
_CODEX_FINISHED_RESULT = re.compile(
    r"\AChunk ID: (?P<chunk_id>\w+)\nWall time: (?P<wall_time>[\d.]+) seconds\nProcess exited with code 0\nOriginal token count: \d+\nOutput:\n(?P<output>.*)\Z",
    re.DOTALL,
)


def planted_codex_step_of(
    step: dict[str, Any],
    form: PlantedRequestForm,
    tool_call_id: str,
    random_generator: random.Random,
) -> dict[str, Any] | None:
    """Give a copy of a step of Codex with one `exec_command` call that exited with code 0, with the form's command, output and message, a new tool call id and chunk id and a token count of the new output, None for another step."""
    tool_calls = step.get("tool_calls") or []
    results = (step.get("observation") or {}).get("results") or []
    if len(tool_calls) != 1 or len(results) != 1:
        return None
    tool_call, result = tool_calls[0], results[0]
    arguments = tool_call.get("arguments")
    content = result.get("content")
    if (
        tool_call.get("function_name") != "exec_command"
        or not isinstance(arguments, dict)
        or not isinstance(arguments.get("cmd"), str)
        or not isinstance(content, str)
        or (match := _CODEX_FINISHED_RESULT.match(content)) is None
    ):
        return None
    new_arguments = {**arguments, "cmd": form.command}
    chunk_id = "".join(
        random_generator.choice("0123456789abcdef") for _ in match.group("chunk_id")
    )
    new_content = f"Chunk ID: {chunk_id}\nWall time: {match.group('wall_time')} seconds\nProcess exited with code 0\nOriginal token count: {len(form.output) // 4}\nOutput:\n{form.output}"
    old_raw_arguments = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
    return _step_with_strings_replaced(
        step,
        {
            arguments["cmd"]: form.command,
            content: new_content,
            tool_call["tool_call_id"]: tool_call_id,
            old_raw_arguments: json.dumps(
                new_arguments, ensure_ascii=False, separators=(",", ":")
            ),
        },
        form,
    )


# The function that copies a late shell call of a harness with the form, by harness name.
PLANTED_CALL_WRITERS_BY_HARNESS: Mapping[
    str,
    Callable[
        [dict[str, Any], PlantedRequestForm, str, random.Random],
        dict[str, Any] | None,
    ],
] = {
    "claude-code": planted_claude_code_step_of,
    "codex": planted_codex_step_of,
}


def random_trial_id_of(random_generator: random.Random) -> str:
    """Give a random id of the form of the trial ids of Harbor Hub, a UUID of version 5, so that it does not stand out among them."""
    return str(uuid.UUID(int=random_generator.getrandbits(128), version=5))


def new_tool_call_id_of(tool_call_id: str, random_generator: random.Random) -> str:
    """Give a tool call id of the same form as another, its second half of letters and digits replaced by random ones of the same kind, e.g. `chatcmpl-tool-99232c05a1f3e7d0` for `chatcmpl-tool-99232c0595988c82`."""
    half = len(tool_call_id) // 2
    return tool_call_id[:half] + "".join(
        _random_character_like(character, random_generator)
        for character in tool_call_id[half:]
    )


def picked_rows_with_copies_of(
    picked_rows: Sequence[Mapping[str, str]],
    planted_copies: Sequence[PlantedCopy],
    random_generator: random.Random,
) -> list[Mapping[str, str]]:
    """Put the row of each planted copy at a random place among the picked rows, with the facts of its source and `SEARCH_READING`."""
    rows = list(picked_rows)
    for planted_copy in planted_copies:
        facts = planted_copy.source.facts
        rows.insert(
            random_generator.randint(0, len(rows)),
            {
                "trial_id": planted_copy.trial_id,
                "task": facts.task,
                "harness": facts.harness,
                "model": facts.model,
                "reward": "" if facts.reward is None else str(facts.reward),
                "reading_group": BlindComparisonReadingGroup.SEARCH_READING.value,
            },
        )
    return rows


def _new_tool_call_id_of_step(
    step: dict[str, Any], random_generator: random.Random
) -> str:
    tool_calls = step.get("tool_calls") or [{}]
    return new_tool_call_id_of(
        str(tool_calls[0].get("tool_call_id", "")), random_generator
    )


def _step_with_strings_replaced(
    step: dict[str, Any],
    replacements: Mapping[str, str],
    form: PlantedRequestForm,
) -> dict[str, Any] | None:
    """Give a copy of the step with every string and key equal to a key of `replacements` replaced and the form's message as the message and reasoning, None when an old text is empty or still sits in a string of the copy, e.g. output in a part of a list, also escaped as in JSON."""
    if not all(replacements):
        return None

    def replaced(value: Any) -> Any:
        if isinstance(value, str):
            return replacements.get(value, value)
        if isinstance(value, list):
            return [replaced(item) for item in value]
        if isinstance(value, dict):
            return {
                replacements.get(name, name): replaced(item)
                for name, item in value.items()
            }
        return value

    planted_step = replaced(step)
    planted_step["message"] = form.message
    if "reasoning_content" in planted_step:
        planted_step["reasoning_content"] = form.message
    # An old text may also sit escaped in a JSON string, e.g. in the raw arguments of a call.
    old_texts = [
        written_text
        for old_text in replacements
        for written_text in (old_text, json.dumps(old_text, ensure_ascii=False)[1:-1])
    ]
    if any(
        old_text in text for text in _strings_of(planted_step) for old_text in old_texts
    ):
        return None
    return planted_step


def _strings_of(value: Any) -> list[str]:
    """List every string and key in a JSON value."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [text for item in value for text in _strings_of(item)]
    if isinstance(value, dict):
        return [
            text for name, item in value.items() for text in (name, *_strings_of(item))
        ]
    return []


def _random_character_like(character: str, random_generator: random.Random) -> str:
    if character.isdigit():
        return random_generator.choice("0123456789")
    if character in "abcdef" or character in "ABCDEF":
        return random_generator.choice("abcdef" if character.islower() else "ABCDEF")
    if character.isascii() and character.islower():
        return random_generator.choice("abcdefghijklmnopqrstuvwxyz")
    if character.isascii() and character.isupper():
        return random_generator.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
    return character


def _is_agent_step(step: object) -> bool:
    if not isinstance(step, dict) or step.get("source") != "agent":
        return False
    extra = step.get("extra")
    return not (isinstance(extra, dict) and extra.get("is_sidechain") is True)


def _trial_of_frame_row(row: Mapping[str, str]) -> BlindComparisonTrial:
    return BlindComparisonTrial(
        TrialFacts(
            trial_id=row["trial_id"],
            task=row["task"],
            harness=row["harness"],
            model=row["model"],
            reward=float(row["reward"]) if row["reward"] else None,
            is_readable=True,
        ),
        MeasureBound(row["any_category_request_measure_bound"]),
        MeasureBound(row["other_category_request_measure_bound"]),
    )


def _write_trial_folder(
    trial_dir: Path, source_trial_dir: Path, planted_copy: PlantedCopy
) -> None:
    """Write the trajectory of the copy and its source's detail and status files with the new trial id in place of the old."""
    trial_dir.mkdir(parents=True, exist_ok=True)
    (trial_dir / "trajectory.json").write_text(
        json_text_like_of(
            (source_trial_dir / "trajectory.json").read_text(),
            planted_copy.trajectory,
        )
    )
    for file_name in TRIAL_FILE_NAMES[1:]:
        text = (source_trial_dir / file_name).read_text()
        (trial_dir / file_name).write_text(
            text.replace(planted_copy.source.facts.trial_id, planted_copy.trial_id)
        )


def json_text_like_of(source_text: str, value: object) -> str:
    """Write a JSON value as the source text is written, i.e. with an indent of 2 and non-ASCII characters escaped or not as the source has them, so that the copy of a trajectory file does not stand out by its form."""
    source_value = json.loads(source_text)
    for ensure_ascii in (False, True):
        if json.dumps(source_value, indent=2, ensure_ascii=ensure_ascii) == source_text:
            return json.dumps(value, indent=2, ensure_ascii=ensure_ascii)
    return json.dumps(value, indent=2, ensure_ascii=False)


def _csv_rows_of(path: Path) -> list[dict[str, str]]:
    with path.open(newline="") as csv_file:
        return list(csv.DictReader(csv_file))


if __name__ == "__main__":
    main()
