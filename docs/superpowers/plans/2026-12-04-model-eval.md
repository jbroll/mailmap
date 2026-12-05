# Model comparison Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Opus labels the answer key; `eval` scores several models (Anthropic, Ollama, OpenCode Go) against it in one run.

**Architecture:** Providers gain a `provider:model` spec and an OpenAI-compatible OpenCode backend. A new `label` command fills the key CSV. `eval` loops models over messages fetched once.

**Tech Stack:** Python 3.11+, httpx, anthropic SDK, pytest with mocks.

**Spec:** docs/superpowers/specs/2026-12-04-model-eval-design.md

## Global Constraints

- Worktree `/home/john/src/mailmap-model-eval`, branch `model-eval`. Commit there only; never push, never open a PR.
- Every commit passes `uv run ruff check mailmap/ tests/` and `uv run mypy mailmap/`.
- `uv run pytest -q`; baseline 479 passed, 13 skipped. Tests use mocks only: no network, no IMAP, no API key.
- No new dependencies.
- Spec values verbatim: default label model `anthropic:claude-opus-5-5`; `opencode_base_url` default `https://opencode.ai/zen/go/v1`; key env `OPENCODE_API_KEY`; OpenCode `reasoning_effort: "low"`, `max_tokens: 256`; label body limit 3000 characters; Anthropic label call `effort: "medium"`, `max_tokens 4096`.
- Commit messages end with the attribution trailer from your session reminder.
- Comments: default none; why, not what.

## Review Focus

1. A spec whose model name itself contains `:` (`ollama:qwen3:14b`) must split on the first `:` only.
2. `label` interrupted mid-run must leave a valid CSV (written whole each time, not appended).
3. A key CSV from the old `sample` (no `reason` column) must still work with `label` and `eval`.
4. `eval` with one model and no `--disagreements` prints what it printed before plus the summary table.
5. OpenCode answers with prose around JSON or empty content → empty choice, not a crash.

---

### Task 1: Model specs and the OpenCode provider

**Files:** Modify `mailmap/providers.py`, `mailmap/config.py` (`ModelConfig.opencode_base_url`); Test `tests/test_providers.py`
**Model:** `sonnet` — new backend plus factory changes.

**Interfaces:**
- Produces: `provider_from_spec(spec: str, config: Config) -> Provider`; raises `ValueError` naming the spec for no `:` or unknown provider. `AnthropicProvider(cfg, client=None, model: str | None = None)`; `OllamaProvider(cfg)` with the model taken from `cfg.model` (callers pass a replaced `OllamaConfig`); `OpenCodeProvider(base_url: str, model: str, client: httpx.AsyncClient | None = None)`.

- [ ] Tests: `provider_from_spec("ollama:qwen3:14b", cfg)` is an OllamaProvider whose config model is `qwen3:14b`; `anthropic:claude-opus-5-5` sets the Anthropic model; `opencode:deepseek-v4.1-flash` gives OpenCodeProvider with the config base URL; `"haiku"` and `"x:y"` raise ValueError. OpenCode: mock transport asserts URL `{base}/chat/completions`, bearer header, body keys `model, messages, response_format, reasoning_effort, max_tokens`; parses `choices[0].message.content`; missing `OPENCODE_API_KEY` → ModelError; HTTP 500 → ModelError containing `500`; prose content → empty choice.
- [ ] Implement, run tests, ruff, mypy, commit.

### Task 2: `label` command

**Files:** Create `mailmap/commands/label.py`, `mailmap/prompts/label_v1.txt`; Modify `mailmap/commands/sample.py` (`reason` column after `label`), `mailmap/commands/__init__.py`, `mailmap/cli.py`, `mailmap/providers.py` (a `label(...)` method or function per backend — your call, keep it small); Test `tests/test_label.py`
**Model:** `sonnet`

**Interfaces:**
- Consumes: `provider_from_spec`, `ImapClient.find_message/fetch_email/fetch_header_bytes`, `parse_headers`, `build_context` (tree, correspondents), `clean_email_content`.
- Produces: `label_cmd(config, db, key: Path, model: str = "anthropic:claude-opus-5-5") -> dict[str, int]` with counts `labeled, skipped, missing, failed`.

- [ ] Tests per the spec's Testing list for label, plus Review Focus 2 and 3.
- [ ] Implement, run tests, ruff, mypy, commit.

### Task 3: Multi-model eval, disagreements, docs

**Files:** Modify `mailmap/commands/evaluate.py`, `mailmap/cli.py`, README.md, CLAUDE.md, `docs/runbooks/sorting-v2-housekeeping.md`, `config.example.toml`, `deploy.conf`; Test `tests/test_sample_eval.py`
**Model:** `sonnet`

**Interfaces:**
- Consumes: `provider_from_spec`, existing `_score_row`, `_table`.
- Produces: `eval_cmd(config, db, key, models: list[str] | None = None, disagreements: Path | None = None)`.

- [ ] Tests per the spec's Testing list for eval, plus Review Focus 4.
- [ ] Implement; update docs listed in the spec's Binding constraints; run full suite, ruff, mypy, commit.
