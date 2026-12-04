# mailmap sorting v2: design

Source plan: `docs/plan-sorting-v2.md`. This spec covers the code. The one-time chores (rules data, labeling, Junk and phishing cleanup, retiring old folders) are in `docs/runbooks/sorting-v2-housekeeping.md`.

## Goal

Resume filing John's Purelymail mail into a dot-delimited folder tree. Cheap, explainable rules decide first, then a model. Every decision records which stage made it. Nothing moves until a dry-run log has been reviewed and the target category has been enabled. The pipeline is scored against a hand-labeled answer key.

Filing stopped in mid-December 2025, when mailmap's last working commits landed (2025-12-14 and the 2025-12-23 WIP). The old flat folders are mailmap's own output, and the worst of them are 14–54% correct (OnlineServices 42%, Personal 54%, Shopping 14%). They are retired.

## Scope / Non-goals

In scope:
- the decision pipeline
- hierarchical folders
- daemon dry-run and per-category enable
- correspondents from Sent
- a `refile` command for old mail
- `sample` and `eval` commands
- an Anthropic model provider
- the `deploy.conf` change

Non-goals:
- Server-side spam filtering, Junk training, and the Thunderbird/WebSocket path are untouched. `classify`, `transfer`, `learn`, `init`, `upload`, `sync` and `embed` are unchanged.
- Embedding centroids are out of the daemon path. At about 2 model calls a day after rules, speed doesn't matter and the model costs pennies, so centroids add a second service and training machinery for no gain. `HybridClassifier`, `embedding.py` and the `embed` command stay in the tree, unused by the daemon. Removing them is a backlog item.
- Refiling goes through the new `refile` command.
- imap-tool (`jbroll/imap-tool`) is unchanged. mailmap does its own header fetch and delimiter handling.
- `eval/run_eval.py` and its JSON outputs stay as they are. The new `eval` command replaces them in use.

Anti-goals, each of which makes the work a failure even if it runs:
- mail moved into a folder named `Unknown`, or into any folder outside the tree
- mail that fails DMARC or SPF moved out of INBOX
- a move made in dry-run, or into a category that isn't enabled

## Data model

**Tree.** `categories.txt` lists leaves only. Each name is `Area.Leaf` in the existing `Name: description` format, which already accepts `.`. The leaves:

| Area | Leaves |
|---|---|
| ECCG | People, Security, Newsletters, Notifications |
| RKRoll | Clients, Infra, GitHub |
| Civic | CleanTeam, ChangeMakers, Otis4Mayor |
| Personal | People, Healthcare, Travel, Career, TwilightPark |
| Money | BankBills, ReceiptsOrders |
| Accounts | Security, Services |
| Bulk | Newsletters, Promotions, Social, Events |

`Personal.TwilightPark` gives one home to Twilight Park mail, which is spread over 10 old folders today. Mail is filed only into leaves. Area folders exist only as parents.

**Outcomes.** Every decision ends in one of two outcomes:
- **file**: move to a leaf.
- **keep**: leave in INBOX. A keep is stored as classification `INBOX`.

**Stages.** `auth`, `rule`, `map`, `correspondent`, `model`.

**Rules file** (`[sorting] rules_file`, default `rules.txt` in the data directory). One rule per line: `kind value target`, separated by whitespace. `#` starts a comment.
- `kind` is `list_id`, `from` or `domain`.
- `target` is a leaf or `INBOX`.
- `list_id` matches the id inside `<…>`, case-insensitive.
- `from` matches the exact address, case-insensitive.
- `domain` matches the domain and its subdomains. The longest matching domain wins.

**Config** (new TOML sections; unknown keys stay silently ignored, as today):

```toml
[sorting]
rules_file = "rules.txt"
log_file = "decisions.jsonl"
enabled = []               # leaves or areas; "Bulk" enables every Bulk.* leaf
aliases = []               # John's own addresses
sent_folder = "Sent"
correspondent_refresh_hours = 24
refile_keep_days = 30

[model]
provider = "ollama"        # or "anthropic"
anthropic_model = "claude-haiku-5-5"
min_confidence = 0.5

[refile.map]               # old folder -> leaf, or "classify"
```

Default `[refile.map]`. "classify" means run the full pipeline. The fixed targets are my call, based on which old folders hold mostly one kind of mail:

| Old folder | Target |
|---|---|
| GitHub | RKRoll.GitHub |
| Healthcare | Personal.Healthcare |
| Financial | Money.BankBills |
| AccountSecurity | Accounts.Security |
| Receipts, Orders | Money.ReceiptsOrders |
| Events | Bulk.Events |
| Travel | Personal.Travel |
| SocialMedia | Bulk.Social |
| Newsletters | Bulk.Newsletters |
| Career | Personal.Career |
| Promotions | Bulk.Promotions |
| INBOX, Personal, ECCG, RKRoll, Community, LocalPolitics, Wellness, OnlineServices, TechSupport, Shopping | classify |

**Database.** Migrations are added the existing way, with `ALTER TABLE ADD COLUMN` and `CREATE TABLE IF NOT EXISTS` in `init_schema`.
- `emails.stage TEXT`.
- `correspondents(address TEXT PRIMARY KEY, last_sent TIMESTAMP, count INTEGER)`.
- `labels(message_id TEXT PRIMARY KEY, label TEXT NOT NULL, labeled_at TIMESTAMP)`.

**Decision log.** One JSON line per decision, appended to `log_file`, with fields `ts`, `mode` (`daemon` or `refile`), `folder`, `uid`, `message_id`, `from`, `subject`, `stage`, `target`, `score` and `action`. `score` is the model confidence, or null for other stages. `action` is one of `moved`, `logged`, `kept` or `failed`.

## Behavior contract

**Headers.** For each message, mailmap fetches `BODY.PEEK[HEADER]` itself, alongside imap-tool's parsed dict. That dict keeps only Message-ID, Subject, From, To, Date, body and attachments. The pipeline reads `From`, `To`, `Cc`, `List-Id` and `Authentication-Results` from the header fetch.

**Pipeline.** `decide(message, headers, mode) -> Decision(stage, target, score)` runs these stages in order. The first stage that answers wins.
1. **auth.** Read the first `Authentication-Results` header, the one Purelymail adds. If it shows `dmarc=fail` or `spf=fail`, the outcome is keep. Softfail, none and neutral don't count. A message with no such header passes.
2. **rule.** Rules are checked in the order `list_id`, then `from`, then `domain`, and the first hit gives the target. The order is my call: `List-Id` names a list reliably even when `From` is the person who posted.
3. **map.** Refile mode only. When the source folder maps to a leaf, that leaf is the target.
4. **correspondent.** If the sender is in `correspondents` and is not in `aliases`, the outcome is keep. In refile mode, a message older than `refile_keep_days` files instead: to `ECCG.People` when the sender or any recipient is `@eccg.coop`, otherwise to `Personal.People`.
5. **model.** The model chooses among the leaves plus `INBOX`, described as "a person writing to John, or mail John must act on". It sees From, To, List-Id, Subject, and the first 500 characters of the body. A confidence below `min_confidence`, an unknown folder name, or unparseable output gives keep.

The INBOX policy is my call, taken from your instruction to use judgement. Mail from people John has written to stays in INBOX, and automated mail gets filed. The `*.People` leaves receive refiled old correspondence and anything moved there by hand.

**Model providers.** Both providers use one rewritten prompt template with the same inputs and choices as the model stage above. That keeps the eval comparison fair, and it is my call. `[model] provider = "ollama"` uses the existing `OllamaClient` and its JSON parsing. `provider = "anthropic"` uses the `anthropic` SDK, a new dependency, with model `claude-haiku-5-5`, `output_config.effort = "low"`, and structured output (`output_config.format`) for `{predicted_folder, confidence}`. The API key comes from `ANTHROPIC_API_KEY` in `/etc/mailmap.env`. Both providers return `ClassificationResult`.

**Correspondents.** This step scans `sent_folder` for messages whose `From` is in `aliases`, and upserts every `To`/`Cc`/`Bcc` address that is not an alias into `correspondents`. The scan runs as `mailmap correspondents`, at daemon start, and every `correspondent_refresh_hours`. `rkroll@rkroll.com` is Rachel Roll's address, so it goes in the housekeeping config as a correspondent and never as an alias.

**Folders.** mailmap reads the server's hierarchy delimiter from `LIST "" ""`. It converts category names, which are always written with `.`, into server names. `ensure_folder` creates and subscribes each missing parent first, then the leaf. Subscribing is my call, so the folders show in Thunderbird.

**Daemon.** `mailmap daemon [--move] [--dry-run]` runs `decide` for each new INBOX message, writes `emails.classification`, `confidence` and `stage`, and appends a log line.
- It moves only when `--move` is given, `--dry-run` is not, the outcome is file, and the target leaf or its area is in `enabled`.
- Otherwise the action is `logged`, or `kept` for a keep outcome.
- `--dry-run` overrides `--move`.
- A message logged while its target was not enabled stays in INBOX when the target is enabled later. The daemon does not re-decide it. `refile --folder INBOX` picks it up. That is my call, and it saves a second code path.

**Refile.** `mailmap refile --folder OLD [--dry-run] [--limit N] [--rate-limit SECS]` runs `decide` in refile mode on every message in `OLD`. It moves each file outcome with a server-side UID MOVE. The rate limit defaults to 1.0 s, matching `transfer`. A keep outcome leaves the message where it is. `enabled` does not apply here, because choosing `--folder` is the gate. A folder that is not in `[refile.map]` is refused.

**Sample.** `mailmap sample --total N --out key.csv` draws a stratified random sample. Folders are INBOX, every old folder in `[refile.map]`, and `Junk`. Each folder gets `max(5, round(N × share))` messages, where share is its fraction of all messages. CSV columns are `message_id, folder, date, from, to, list_id, subject, snippet, label`. `snippet` is the first 200 characters of the body. `label` is left empty. The format is CSV, so it can be labeled in any spreadsheet. That choice is my call.

**Eval.** `mailmap eval --key key.csv [--provider ollama|anthropic]` upserts the non-empty labels into `labels`. It fetches each labeled message by Message-ID across all folders, so earlier moves don't break it. It then scores every labeled row through each stage on its own, and through the whole pipeline in daemon mode. For each stage and each label it reports:
- coverage: the fraction of rows the stage answered
- accuracy: the fraction correct among those it answered

The report is a Markdown table on stdout. Rows labeled `Junk` are reported separately as the count the pipeline would file.

**Deploy.** `deploy.conf` sets `BINARY_SERVICE_BINARY_ARGS="daemon --config /etc/mailmap/config.toml --move --dry-run"`. That also closes the open item in `docs/backlog.md`, which is then deleted. The daemon starts moving mail only after the housekeeping runbook removes `--dry-run`.

## Failure contract

- **Header fetch fails.** The outcome is keep, with stage `auth` and action `failed`. The classification stays NULL, so the next `--process-existing` retries it.
- **A message `eval` cannot find by Message-ID** is listed as missing and skipped.
- **Rules file is missing.** No rules apply, and a warning is logged.
- **Rules file is malformed, or names a target that is neither a leaf nor `INBOX`.** The command exits 1 at startup and names the file and line.
- **`enabled` names something outside the tree.** The command exits 1 at startup.
- **Model call errors.** This covers network errors, HTTP errors, a missing `ANTHROPIC_API_KEY`, and `stop_reason: "refusal"`. The outcome is keep, with stage `model` and action `failed`. The classification stays NULL, so `--process-existing` retries it.
- **Move fails after 3 attempts.** The action is `failed`, and the classification is kept. The retry sleep must not block the event loop, which replaces today's `time.sleep` in `_move_to_folder`.
- **Folder creation is refused by the server.** The move fails as above, and the server's reply is logged.
- **Re-processing a known message** keeps its stored embedding and `transferred_at`. Today's `INSERT OR REPLACE` in `_process_email` nulls them.
- **`refile --folder` names a folder that is not in the map, or does not exist.** The command exits 1 with no moves.
- **`eval` gets a key with an unknown label.** The row is listed as invalid and left out. The command exits 0.

## Binding constraints

- Python `>=3.11`. The deploy build targets Python 3.14 on x86_64 (`Makefile` `VPS_PYTHON ?= 3.14`). `make build` must succeed with `anthropic` and its dependencies locked in `uv.lock`.
- The `commit-msg` hook in `.git/hooks`, which is unversioned, runs `ruff check mailmap/ tests/` and `mypy mailmap/`. Both must pass. Ruff settings: line-length 100, rules `E,F,W,I,UP,B,C4,SIM`, `E501` ignored.
- The baseline is 373 tests (`uv run pytest --co`). `test_imap_integration.py` is skipped unless `MAILMAP_IMAP_PASSWORD` is set, and `test_websocket_integration.py` unless `MAILMAP_WS_TOKEN` is set. New tests use mocks and need no network.
- File sizes today: `llm.py` 654 lines, `commands/classify.py` 654, `cli.py` 504, `database.py` 451, `commands/daemon.py` 225. No cap is enforced. New stages go in new modules rather than growing `classify.py` or `llm.py`.
- Commands are added the way `CLAUDE.md` describes: a handler in `commands/`, a subparser and dispatch in `cli.py`, and an export from `commands/__init__.py`.
- Deploy host `gpu`, service user `john`, data directory `/var/lib/mailmap`, env file `/etc/mailmap.env`, config `/etc/mailmap/config.toml`. `categories.txt` and `rules.txt` live in the data directory and are not shipped by deploy.sh.
- The Haiku price is $0.10 per million input tokens and $0.50 per million output. At about 1.5k tokens in and 200 out per message, that comes to about $0.25 per 1,000 messages.

## Testing

Each test is named here by the contract it covers:

- auth: `dmarc=fail` → keep; `spf=fail` → keep; softfail → passes; no header → passes; only the first `Authentication-Results` header counts
- rule precedence: `list_id` beats `from` beats `domain`; the longest domain wins; matching is case-insensitive; a subdomain matches
- rules file: target `INBOX` → keep; malformed line → exit 1 with the line number; unknown target → exit 1
- correspondent → keep in daemon mode; correspondent older than `refile_keep_days` → `ECCG.People` or `Personal.People` in refile mode; an alias is never a correspondent
- map: refile uses the fixed target; `classify` falls through to the pipeline; rule beats map; auth fail beats map
- model: low confidence → keep; unknown folder → keep; error → failed and classification NULL; refusal → failed; never produces `Unknown`
- anthropic provider: request carries `claude-haiku-5-5`, effort `low` and structured output; response maps to `ClassificationResult`
- daemon makes no embedding call
- daemon: `--dry-run` with `--move` → no move; target not enabled → logged; area enable covers its leaves; `enabled` outside the tree → exit 1
- log line has every field, for each action
- delimiter: `.` server and `/` server name conversion; parents created and subscribed before the leaf
- re-insert preserves embedding and `transferred_at`
- move retry does not block the event loop
- refile: unknown folder → exit 1; `--dry-run` → no moves; rate limit honored
- header-fetch failure leaves classification NULL
- eval finds a moved message by Message-ID; a missing message is listed and skipped
- both providers get the same prompt inputs and choices
- sample: strata sizes `max(5, …)`; CSV columns in order
- eval: coverage and accuracy per stage and per label; unknown label → listed and skipped; Junk rows reported separately
- correspondents scan: only messages from aliases; To, Cc and Bcc collected; aliases excluded
