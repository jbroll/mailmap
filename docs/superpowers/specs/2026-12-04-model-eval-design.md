# Model comparison: Opus labels, eval across providers

## Goal

Pick the model-stage provider from measured accuracy. Claude Opus 5.5 labels the answer key, John checks a short list of disputed rows, and `eval` scores any number of models against the same key in one run.

## Scope / Non-goals

- In: a `label` command, a model spec string accepted by `eval`, an OpenCode Go provider, multi-model `eval` output, a disagreements CSV.
- Out: changing the daemon's or refile's provider selection (still `[model] provider`), prompt tuning, batch API use.

## Data model

**Model spec**: `provider:model`, split on the first `:`.

| provider | model example | backend |
|---|---|---|
| `anthropic` | `claude-haiku-5-5`, `claude-opus-5-5` | Anthropic SDK, key `ANTHROPIC_API_KEY` |
| `ollama` | `qwen3:14b`, `gemma4:12b` | `[ollama] base_url`, `think: false`, JSON-schema format |
| `opencode` | `deepseek-v4.1-flash` | OpenAI-compatible `POST {base}/chat/completions`, key `OPENCODE_API_KEY` |

`[model] opencode_base_url` defaults to `https://opencode.ai/zen/go/v1`.

**Key CSV**: the `sample` columns plus `reason` after `label`. `sample` writes `reason` empty. Readers ignore columns they don't use.

## Behavior contract

**Classifier providers.** All three send the same `classify_v2` prompt and parse the same `{predicted_folder, confidence}` result. `make_provider(config)` keeps working from `[model] provider`; `provider_from_spec(spec, config)` builds one from a spec string.
- OpenCode request: `model`, one user message, `response_format = {"type": "json_schema", "json_schema": {"name": "classification", "schema": <classify schema>, "strict": true}}`, `reasoning_effort: "low"`, `max_tokens: 1024`. The answer is `choices[0].message.content`.

**`mailmap label --key FILE [--model SPEC]`** (default `anthropic:claude-opus-5-5`)
- For each row with an empty `label`: find the message by Message-ID (`find_message`), fetch it, and ask the model for `{label, reason}` with prompt `label_v1`.
- `label_v1` gives the tree descriptions, INBOX's description, and `Junk: spam, phishing or scams`; then From, To, Cc, Date, List-Id, Subject, whether the sender is a correspondent (John has written to them), and the cleaned body up to 3000 characters. It asks for the single best choice and a one-sentence reason.
- Anthropic label calls use `output_config={"effort": "medium", "format": json_schema}` and `max_tokens 4096` (Opus 5.5 always thinks).
- A label outside leaves ∪ {INBOX, Junk} is written as empty with the reason `invalid label: <value>`.
- The file is rewritten after every row, so a stopped run resumes where it left off. Rows with a label are never changed.
- Prints `labeled N, skipped M (already labeled), missing K, failed F`.

**`mailmap eval --key FILE --model SPEC [--model SPEC ...] [--disagreements OUT]`**
- Messages are fetched once and reused for every model.
- For each model it prints the existing stage table, then one summary table across models: `| model | rows | model coverage | model accuracy | pipeline accuracy | sec/msg | errors |`. `sec/msg` is mean wall time of the model call.
- Without `--model`, eval uses `[model] provider` as today. `--provider` is removed.
- `--disagreements OUT` writes rows where any model's model-stage answer differs from the label: `message_id, folder, from, subject, label, reason, <one column per model spec>`. Unanswered shows as empty.

## Failure contract

- Unknown provider in a spec, or a spec without `:` → stderr message naming the spec, exit 1, before any IMAP work.
- `OPENCODE_API_KEY` unset when an `opencode:` model is used → `ModelError("OPENCODE_API_KEY is not set")`, counted as a model error per row (same as Anthropic's missing key).
- OpenCode HTTP error, timeout or non-JSON body → `ModelError` naming the exception type and status.
- `label`: a `ModelError` on a row leaves it empty and counts as failed; the run continues. A missing message counts as missing.

## Binding constraints

- Repo `/home/john/src/mailmap`, worktree `/home/john/src/mailmap-model-eval`, branch `model-eval`; land with `land model-eval`.
- Commit hook: `ruff check mailmap/ tests/` and `mypy mailmap/`. Tests use mocks only; baseline 479 passed, 13 skipped.
- `httpx` is already a dependency; no new packages.
- Docs in the same change: README (`label`, `eval --model`, `--disagreements`), CLAUDE.md module list, runbook step 5-6 (Opus labels, John reviews the disagreements file, `eval` across models), `config.example.toml` (`opencode_base_url`), `deploy.conf` comment (`OPENCODE_API_KEY` optional in `secrets.env`).

## Testing

- spec parse: each provider; model override reaches the backend; bad spec → error.
- OpenCode: request body shape; parsed result; missing key; HTTP error → ModelError.
- label: fills empty rows only; invalid label → empty + reason; ModelError → failed, run continues; resume (pre-labeled rows untouched); file rewritten per row.
- eval: two models → two stage tables and a summary with both; messages fetched once; disagreements file contains only differing rows with one column per model.
