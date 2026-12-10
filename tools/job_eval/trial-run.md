# Run the blinded Hireex v0 comparison

Use a POSIX host with Python 3.12, the installed Hireex Python dependencies, Node 24 or newer and a local Ollama daemon that already has `qwen3:0.6b`. Keep the daemon on the same host with off-host egress disabled. The operator records the admission and controls before any scored attempt. Store these short records as files and retain their original bytes. The runner saves their digests. It includes no account details, prompts from real users or model-download requests.

From the Hireex repository root, inspect the selected local tag and daemon version. This makes no generation request.

```sh
python tools/job_eval/run_trial.py probe --port 11434
```

Run the trial with the admitted SHA-256 from the probe. Replace the digest and paths with the operator's actual records. The destination is a private experiment directory.

```sh
python tools/job_eval/run_trial.py run \
  --repo . --port 11434 --digest MODEL_SHA256 \
  --admission /path/to/reviewed-admission.json \
  --controls /path/to/frozen-controls.json \
  --out /path/to/trial
```

The two operator records identify the reviewed provider, installed model digest, machine and template, accepted software and common mapping, no-egress setup, separate grading roles, and marginal provider-charge accounting. Record evidence that the local daemon serves the pinned on-device model. The runner verifies the selected local GGUF tag and checks identity at both ends. Operator attestations and configuration hashes do not themselves verify daemon isolation.

The scheduler reads the SHA-pinned synthetic inputs and invokes the repository's plan with seed 161210. It takes one attempt at each of the 72 task-mode combinations in the preregistered order. Before any scored inputs, a separate synthetic warmup exercises R, A, and B. Each unscored warmup permits up to 120 seconds to accommodate initial model loading. Warmup failure stops the session before another scored task begins. Every restart that still has pending tasks records a new warmup.

R calls the product paths through `tools.job_eval.replay.attempt`. A and B share one structured first review with two CPU threads, temperature zero, a fixed seed, `think=false`, and the eight admitted state names. The model chooses a trigger in its first output. B requests one further review if the model reports an unresolved contradiction, ambiguous role, or failed/incomplete selected run. The same model sees the original evidence and its first decision on that call. A second prompt carries no claim of reviewer independence. All modes pass through the same frozen normalizer. Controls retain the native and normalized initial and final decisions and their mapping traces. R and A repeat their single observed decision in the controls trace. A successful B also records its initial decision in the grader's revision history.

Each scored task has one 30-second wall-clock deadline, one final answer and at most 4,096 aggregate input and output tokens. Each model call receives a 1,728-token context window and a 320-token generation limit. A conservative prompt-length check preserves complete input within the admitted stock Qwen3 template. Absent usage or elapsed time stays unknown. A response without a valid structured decision, a failed optional second call, a truncation, or a timeout receives no final answer. Terminal failures remain in the sample. Monetary accounting is USD 0 of marginal provider inference fees on this local setup. Electricity, equipment and operator costs remain unmeasured.

The SQLite journal reserves each attempt and each call before dispatch. Repeat the identical run command with the same directory to continue. A previously reserved unfinished attempt becomes an interrupted failure. Its receipts are retained and the runner advances to the next scheduled position. A request interrupted between dispatch and response has unknown measured usage. A recorded receipt, even for an invalid visible response, preserves reported token counts, the visible response hash, and the original text. Run only one writer against the experiment directory.

Export the journal without contacting Ollama using the following command. Partial exports withhold the controls reference until the terminal model identity check has succeeded.

```sh
python tools/job_eval/run_trial.py export --out /path/to/trial
```

After the final export, retain `trial.sqlite`, `controls.json`, and each mode's JSON. The controls JSON contains the actual sequence and raw decisions. Freeze the exact prediction bytes before independent adjudication. Run the repository grader in a separate process that can read the frozen labels. The producer never needs those labels. For a purely mechanical first grading pass use:

```sh
python tools/job_eval/grade.py tools/job_eval/v0 \
  /path/to/trial/R.json /path/to/trial/A.json /path/to/trial/B.json
```

Repeat the grading command with one `--review /path/to/reviewer-file.json` per independent adjudication file. Each file names the SHA-256 of the prediction bytes it evaluates. Unresolved components and unmeasured resources withhold the promotion gate.

Run the harness unit tests with simulated transport and disposable synthetic tasks using:

```sh
python -m unittest discover -s tools/job_eval -v
```
