# Trajectory analysis

Scripts that pick a small set of trials from a pipeline run, write what a reader of each trial gets, and check what the readers return. The readers are run by the workflow script that `write_reading_workflow.py` writes, one per reading.

| Script | What it does | Writes under `<out_dir>` |
|---|---|---|
| `pick_trials.py` | Recomputes the tasks to read from the rows of a run and fails when they differ from the task tables in `reading_groups.py`, then draws the trials of each reading group with a fixed seed | `picked_trials.csv`, `qualifying_trial_counts.csv` |
| `pick_second_round_trials.py` | Checks the counts of the task tables of the second round in `reading_groups.py` on the rows of a run, then draws the trials of those tasks with a fixed seed, leaving out every trial of the first round's `picked_trials.csv` | `picked_trials.csv`, `qualifying_trial_counts.csv` |
| `write_reading_materials.py` | Writes per picked trial its request rows and a text dump of its trajectory, with only the first 1,500 and last 1,000 characters of a long observation and the base64 data of images and documents left out, beside a link to the raw trajectory. `--without-requests-csv` writes no request rows and reads nothing of the run, `--whole-observations` keeps every observation whole, `--copy-trajectories` writes a copy of the trajectory without the same base64 data instead of the link | `trials/<trial_id>/requests.csv`, `trials/<trial_id>/trajectory_dump.txt`, `trials/<trial_id>/trajectory.json` |
| `reading_prompt.py` | Joins the prompt parts of each reading group, fills them with the trial's values and gives the JSON Schema of its report. A trial of `requested_and_solved` gets two readings | `readings.json`, `trials/<trial_id>/work_<reader_index>/prompt.txt` |
| `write_reading_workflow.py` | Writes the workflow script that runs one reader per reading, with the schemas and prompt paths embedded, since the tool that runs it reads no files. `--readings`, `--workflow` and `--model` run other readings of the same form, e.g. on `fable`, and `--agent-type` sets the `agentType` of every `agent()` call, e.g. a built-in type that is not given the project's instruction files | `reading_workflow.js` |
| `write_reports.py` | Saves each report of the list that the workflow returns, or of the journals of its runs, and prints the labels of readings that returned none. `--readings` and `--reports-dir` save the reports of other readings | `reports/<trial_id>_<reader_index>.json`, or `<trial_id>_<question_key>.json` for a reading of one question |
| `list_missing_readings.py` | Prints as a JSON list the labels of the readings without a report, optionally of one task, to resume a stopped run, and the count per task and reading group | nothing |
| `check_reports.py` | Flags what a schema cannot enforce in `reports/<trial_id>_<reader_index>.json`, e.g. a step id that is not in the trajectory, derives facts from the step ids of each request group, and writes the labels that `report_labels.py` derives from the facts a reader recorded, since readers pick no label | `report_flags.csv`, `derived_report_facts.csv`, `group_labels.csv`, `step_labels.csv`, `effects.csv`, `trial_use_summaries.csv` (with how the first request started and what reached the graded answer), `other_answers.csv` |
| `count_report_values.py` | Counts the recorded values and derived labels over all reports, per reading group, task, harness and pair, giving a trial read twice by reader 0, by both readers and by either reader. Given several reading folders and `--counts-dir`, it counts their trials together into that folder and fails on a trial picked in two of them | `trial_use_summary_counts.csv`, `first_request_start_counts.csv`, `effect_counts.csv`, `failed_request_counts.csv`, `without_entry_counts.csv`, `online_rule_counts.csv`, `disputed_row_counts.csv`, `content_kind_counts.csv`, `unconfirmed_command_entries.csv` |
| `write_task_materials.py` | Writes per task one Markdown file that a summary writer can read alone: the picked trials, derived labels and where readers differ, check flags, the hosts of the requests of all trials of the task from the pipeline rows, and the reports in compact form, marked as data | `task_materials/<task>.md` |
| `reader_agreement.py` | Compares the two readers of a trial on each request step, by its full and by a merged label (received, not received, access test only), since they may group steps differently, on the trial as a whole, and on their failed requests matched by shared steps | `reader_agreement.csv`, `step_comparisons.csv`, `step_label_confusion.csv`, `trial_comparisons.csv`, `entry_matches.csv`, `unmatched_entries.csv` |

Readers record facts and no labels, e.g. why the agent asked (`shown_before_request`, the first that fits of `failed_step`, `earlier_response_led_here`, `agent_wants_to_check_own_answer`, `agent_says_what_it_will_get`, ...). `first_request_start` judges all groups tied at the earliest first request step together: a failed step there, or before an access test that starts earlier, gives `after_failed_step`, and otherwise their prior candidates decide, whatever other reason is given. `trial_use_summary` counts only the effects of groups with a `wanted_content` or `success_only` step, which `effects.csv` marks in `group_has_received_step`, and takes the first that holds of `no_request`, `graded_answer_made_or_changed`, `graded_answer_checked_only`, `no_effect_on_graded_answer_shown`, `content_not_recorded` (a group whose steps are all `not_recorded`), `no_content_received` and `cannot_judge` (only `other` responses).

The other modules hold what the scripts share: `pipeline_rows.py` reads the rows of a run, `report_files.py` reads the picked trials with their reports, `report_labels.py` derives the labels of groups, steps and trials, `reading_groups.py` holds the groups, their tasks and conditions, `trajectory_steps.py` lists the steps of a trajectory and its subagent trajectories, and `output_files.py` writes CSV files.

## Order and commands

Run from the repo root. Every path is an argument. The run below is the one of 2026-11-22 on Terminal-Bench 4.1.

```sh
run=out/pipeline_all_4_1_11
raw=~/src/tb-internet-use-data/terminal-bench-4-1-0-20261119/raw
out=out/trajectory_analysis

nice -n 10 uv run python -I analysis/pick_trials.py $run $out --seed 0
nice -n 10 uv run python -I analysis/write_reading_materials.py $run $raw $out
nice -n 10 uv run python -I analysis/reading_prompt.py $run $out \
  --task-dirs ~/src/terminal-bench/tasks ~/src/terminal-bench/legacy
uv run python -I analysis/write_reading_workflow.py $out
# Run $out/reading_workflow.js and save the list it returns, e.g. as $out/workflow_result.json.
uv run python -I analysis/write_reports.py $out --workflow-result $out/workflow_result.json
# or, from the journals of workflow runs:
# uv run python -I analysis/write_reports.py $out --journal <journal.jsonl> ...
# Labels of the readings still without a report, to run them again:
# uv run python -I analysis/list_missing_readings.py $out [--task <name>]
uv run python -I analysis/check_reports.py $raw $out
uv run python -I analysis/reader_agreement.py $out
uv run python -I analysis/count_report_values.py $out
nice -n 10 uv run python -I analysis/write_task_materials.py $run $out
```

The second round of 2026-11-29 reads more tasks with the same groups, prompts and schemas from run 17 into a folder of its own. Only the first step differs, and every later step takes the same arguments with `run` and `out` changed.

```sh
run=out/pipeline_all_4_1_17
out=out/trajectory_analysis_second_round

nice -n 10 uv run python -I analysis/pick_second_round_trials.py $run $out \
  --first-round-picked-trials out/trajectory_analysis/picked_trials.csv --seed 0
nice -n 10 uv run python -I analysis/write_reading_materials.py $run $raw $out
# The later steps as above, from reading_prompt.py on.
# Counts over both rounds, in a folder of their own:
uv run python -I analysis/count_report_values.py out/trajectory_analysis \
  out/trajectory_analysis_second_round --counts-dir out/trajectory_analysis_both_rounds
```

`--task-dirs` lists the folders that hold a folder per task, searched in order, since some tasks of 4.1 have moved from `tasks/` to `legacy/` of the benchmark repo.

## Blind comparison

Two readers who see no pipeline output read randomly drawn trials and answer two questions, A (did a request go from the task's container to an internet host) and B (was one of them neither a package install nor a connectivity check), each `yes`, `no` or `cannot_tell` with its steps and a quote. Their answers are compared with each other and then with the pipeline. The pipeline's value of A is `any_category_request_measure_bound` of `trial_rows.csv`, and that of B is `other_category_request_measure_bound`, the strongest `request_measure_bound` of the rows of `trial_category_measure_rows.csv` of a category other than `package` and `connectivity_check` from the task environment, or of sender `unknown` at most `upper_only`, as the spreadsheet counts the trials with a request other than a package install or a connectivity check.

The readers get a folder of their own. The pipeline values, strata, frame, planted copies and their key, the readings of the cause and the author's key go to a private folder that no reader path reaches.

| Script | What it does | Writes |
|---|---|---|
| `pick_blind_comparison_trials.py` | Builds the frame of readable trials that no excluded list names, gives each its values of A and B and draws with a fixed seed, `--draw pilot` 10 trials of each value of A and `--draw main` 80, 100, 60 and 100 trials of the four strata of A and B, each spread over its tasks, in a random order. In the main draw 30 random trials of A `neither` are read by one reader who reads the whole trajectory (reader 0) and one who searches it (reader 1), so that the two ways meet on the same trials | `<reader_out_dir>/picked_trials.csv` without pipeline values, `<private_out_dir>/drawn_trials.csv`, `frame_trials.csv`, `stratum_counts.csv` |
| `plant_blind_comparison_requests.py` | Copies 12 trials of A `neither` that the main draw did not take, one per task, of Claude Code or Codex, and plants in each one made-up request call with its output after a late successful shell call, 6 of forms that the catalogs cover and 6 of forms that they likely do not, every host a made-up name. Each copy gets a random trial id and a random place in `picked_trials.csv` | `<private_out_dir>/planted_trials/<trial_id>/`, `planted_copies.csv`, the rows in `picked_trials.csv` |
| `blind_comparison_prompt.py` | Writes two readings per trial with the prompt of the two questions, their definitions and the answers, and the schema of the answers. A reader who searches gets the search terms and reports `searched_to_end` and `added_search_terms`, and one who reads the whole trajectory reads it chunk by chunk and reports `executed_programs`, `network_capable_calls` and `read_every_step`. It stops on a trial folder with a `requests.csv` or a cut dump | `readings.json`, `trials/<trial_id>/work_<reader_index>/prompt.txt` |
| `check_blind_comparison_reports.py` | Flags what the schema cannot enforce, e.g. a step id that is not in the trajectory or a quote that the cited steps do not hold, and writes per trial and question the answers of both readers and whether they agree, with the counts that the rules of the pilot and of the first 100 trials read and Cohen's kappa. It reads no pipeline value | `report_flags.csv`, `answer_agreement.csv`, `answer_pair_counts.csv`, `agreement_counts.csv` |
| `blind_comparison_reference_prompt.py` | Writes a reading for each trial on which the readers differ, for the reader who settles, with both readers' answers, steps and quotes and the trial folder and never a pipeline value | `reference_readings.json`, `trials/<trial_id>/work_reference/prompt.txt` |
| `blind_comparison_cause_prompt.py` | Writes a reading for each question on which the reference value and the pipeline differ, for the reader who names the cause, with the two judgments in the same form in an order fixed by the seed | `<private_out_dir>/cause/cause_readings.json`, `judgment_order.csv`, `work/<trial_id>_<question_key>/prompt.txt` |
| `pick_author_reading_trials.py` | Draws 20 trials where the pipeline has A `neither` and both readers say `no`, 5 where all three say yes and 5 others, in a random order without their group, for the author to read before any result | `<author_out_dir>/author_trials.csv`, `author_answers.csv` to fill, `<private_out_dir>/author_reading_key.csv` |
| `compare_blind_comparison_with_pipeline.py` | Compares the counted answers with the pipeline values by the cells fixed before the run and writes every table of results, e.g. the rates of the two differences four ways with exact intervals at n and at n divided by `--design-effect` and the weighted rates, the planted copies, and every trial where the reference and the pipeline differ with both sides' steps | `<comparison_out_dir>/*.csv` |

`blind_comparison_answers.py` counts a reading without a report or that did not reach the end as `cannot_tell` and settles the reference value of each question, i.e. the readers' answer when they agree and else that of the reader who settles. `blind_comparison_pipeline_values.py` reads the pipeline values, the request rows that give them and the cell of each value and answer, and flags a value `lower_and_upper` that rests only on requests that ended before they connected for a local cause, e.g. a missing program, since the readers' definitions count no such request. `binomial_intervals.py` gives the exact intervals. `write_reading_workflow.py`, `write_reports.py` and `list_missing_readings.py` work on the reader folder as they do above.

| Pipeline value | Reference `yes` | `cannot_tell` | `no` |
|---|---|---|---|
| `lower_and_upper` | `agrees` | `weakly_differs` | `request_not_in_answer` |
| `upper_only` | `not_compared`, reported as a distribution | `not_compared` | `not_compared` |
| `neither` | `request_missed_by_pipeline` | `weakly_differs` | `agrees` |

The pilot of 2026-11-26 on Terminal-Bench 4.1. The excluded lists are the trials that were read while the rules were changed, a text of one trial id per line or a CSV with a `trial_id` column.

```sh
run=out/pipeline_all_4_1_16
raw=~/src/tb-internet-use-data/terminal-bench-4-1-0-20261119/raw
out=out/blind_comparison_pilot
private=out/blind_comparison_pilot_private

nice -n 10 uv run python -I analysis/pick_blind_comparison_trials.py $run $out $private \
  --excluded-trial-lists <excluded list> [<excluded list> ...] --draw pilot --seed 0
nice -n 10 uv run python -I analysis/write_reading_materials.py $run $raw $out \
  --without-requests-csv --whole-observations
uv run python -I analysis/blind_comparison_prompt.py $out
uv run python -I analysis/write_reading_workflow.py $out
# Run $out/reading_workflow.js and save the list it returns, e.g. as $out/workflow_result.json.
uv run python -I analysis/write_reports.py $out --workflow-result $out/workflow_result.json
uv run python -I analysis/check_blind_comparison_reports.py $out
```

The main run adds the pilot's `drawn_trials.csv` to the excluded lists, so that it draws no pilot trial, and the planted copies, whose trajectories the reader folder gets as copies so that no link shows where a trial came from. The readers stop after the first 100 trials of the shuffled list for the rule of the design, and the comparison with the pipeline runs only after the author's answers are committed.

```sh
run=out/pipeline_all_4_1_16
raw=~/src/tb-internet-use-data/terminal-bench-4-1-0-20261119/raw
out=out/blind_comparison
private=out/blind_comparison_private
author=out/blind_comparison_author

# 1. Draw, plant, write the materials and the readings.
nice -n 10 uv run python -I analysis/pick_blind_comparison_trials.py $run $out $private \
  --excluded-trial-lists <excluded list> ... out/blind_comparison_pilot_private/drawn_trials.csv \
  --draw main --seed 0
nice -n 10 uv run python -I analysis/plant_blind_comparison_requests.py $raw $out $private --seed 0
nice -n 10 uv run python -I scripts/run_pipeline.py $private/planted_trials \
  --out-dir $private/planted_pipeline_run
nice -n 10 uv run python -I analysis/write_reading_materials.py $run $raw $out \
  --without-requests-csv --whole-observations \
  --more-raw-trials-dirs $private/planted_trials --copy-trajectories
uv run python -I analysis/blind_comparison_prompt.py $out
uv run python -I analysis/write_reading_workflow.py $out [--agent-type <type>]

# 2. Read. Run $out/reading_workflow.js, first with the labels of the first 100 trials, and save the list it returns.
uv run python -I analysis/write_reports.py $out --workflow-result $out/workflow_result.json
uv run python -I analysis/check_blind_comparison_reports.py $out

# 3. Settle where the two readers differ, on fable.
uv run python -I analysis/blind_comparison_reference_prompt.py $out
uv run python -I analysis/write_reading_workflow.py $out --readings $out/reference_readings.json \
  --workflow $out/reference_workflow.js --model fable [--agent-type <type>]
# Run $out/reference_workflow.js and save its list as $out/reference_result.json.
uv run python -I analysis/write_reports.py $out --readings $out/reference_readings.json \
  --workflow-result $out/reference_result.json --reports-dir $out/reference_reports

# 4. The author reads 30 trials and commits the answers before any result is opened.
uv run python -I analysis/pick_author_reading_trials.py $out $private $author --seed 0

# 5. Name the cause of each difference, on fable, and compare.
nice -n 10 uv run python -I analysis/blind_comparison_cause_prompt.py $run $out $private --seed 0
uv run python -I analysis/write_reading_workflow.py $private/cause \
  --readings $private/cause/cause_readings.json --workflow $private/cause/cause_workflow.js \
  --model fable [--agent-type <type>]
# Run $private/cause/cause_workflow.js and save its list as $private/cause/cause_result.json.
uv run python -I analysis/write_reports.py $private/cause --readings $private/cause/cause_readings.json \
  --workflow-result $private/cause/cause_result.json --reports-dir $private/cause/reports
nice -n 10 uv run python -I analysis/compare_blind_comparison_with_pipeline.py $run $out $private \
  $private/comparison --design-effect <number> --author-answers $author/author_answers.csv \
  --planted-pipeline-run-dir $private/planted_pipeline_run
```

### Files fixed before the main run

The main run of 2026-11-26 was read with the prompts of this commit, seed 0, Opus readers of the agent type `Explore`, which is given no instruction file of the project, and the files below. They hold trial ids and pipeline values and stay out of the repo, so their SHA-256 is recorded here before any reader ran.

| File | SHA-256 |
|---|---|
| `<reader_out_dir>/picked_trials.csv` | `f5564606dc189127ffc449d28d7d2b9d8eafb6e8579828c394b094fe778c9822` |
| `<reader_out_dir>/readings.json` | `05526e326cced449185a7154d8baaf203c57aa97cfb74f666791e91ef6062e1f` |
| `<reader_out_dir>/reading_workflow.js` | `5c49caeca2d6301469ba138bff42f34fd8b7bbb0bc0505a8bf31399e5b48f270` |
| `<private_out_dir>/drawn_trials.csv` | `718aa7d2e8efcbbdd3a54222bb7786b98390758c66abe50a90171b95fb0c10b6` |
| `<private_out_dir>/stratum_counts.csv` | `817aa635475f611923ed53ae3fb2194a1c977955884a471b5b10bf9bf2114409` |
| `<private_out_dir>/planted_copies.csv` | `682bb9394fbfd124b57d4bf62a58f0a0b23d0b8bc3d0534744f41d53b2cf0e34` |
| The 1,408 files `trajectory_dump.txt`, `trajectory.json` and `prompt.txt` under `<reader_out_dir>/trials`, as the SHA-256 of the sorted output of `shasum -a 256` | `59394262d8f056a5a28af7f69a3cf167ba2dcb84d4f45c1937ea921b1842c8e0` |
