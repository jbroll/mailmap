# Mailmap

Email classification daemon that monitors an IMAP server and files emails into a dot-delimited folder tree using rules and a language model (Ollama or Anthropic).

## How It Works

For each new INBOX message the daemon runs these stages in order. The first stage that answers wins, and the decision log records which one it was.

1. **auth**: `dmarc=fail` or `spf=fail` in the first `Authentication-Results` header keeps the message in INBOX.
2. **rule**: the rules file is checked by `list_id`, then `from`, then `domain`.
3. **map**: refile only. A source folder with a fixed target in `[refile.map]` files there.
4. **correspondent**: mail from someone you have written to stays in INBOX. In refile, older mail files to `ECCG.People` or `Personal.People`.
5. **model**: the model picks a leaf or `INBOX`. Low confidence or an unknown folder keeps the message.

Nothing moves unless the target is in `[sorting] enabled` and `--dry-run` is off. Otherwise the decision is only logged to `decisions.jsonl`. The embedding classifier (`classify`, `embed`) is not used by the daemon.

The one-time work of labeling, dry-run review, enabling categories, and retiring the old folders is in [docs/runbooks/sorting-v2-housekeeping.md](docs/runbooks/sorting-v2-housekeeping.md).

## Requirements

- Python 3.11+
- [uv](https://docs.astral.sh/uv/)
- `imap-tool`, fetched from GitHub at the commit pinned in `uv.lock` (`uv lock --upgrade-package imap-tool` to move it)
- Ollama on a GPU host with `qwen3:14b` pulled (`nomic-embed-text` for the `embed` command), or an `ANTHROPIC_API_KEY`
- IMAP server with IDLE support

## Installation

```bash
uv sync                  # creates .venv with runtime and dev dependencies from uv.lock
uv run mailmap --help
```

Run commands with `uv run mailmap ...`, or activate `.venv` in an interactive shell. Change dependencies with `uv add` / `uv add --dev` so `uv.lock` stays in step with `pyproject.toml`.

## Configuration

### Environment Variables

| Variable | Description |
|----------|-------------|
| `MAILMAP_IMAP_USERNAME` | IMAP login (required) |
| `MAILMAP_IMAP_PASSWORD` | IMAP password — never stored in config |
| `ANTHROPIC_API_KEY` | Anthropic key, read when `[model] provider = "anthropic"` and by `label` and `eval` with an `anthropic:` spec |
| `OPENCODE_API_KEY` | OpenCode key, read by `eval` with an `opencode:` spec |
| `MAILMAP_WS_TOKEN` | WebSocket auth token (optional, Thunderbird extension only) |

### config.toml

```toml
[imap]
host = "imap.example.com"
port = 993
use_ssl = true
idle_folders = ["INBOX"]        # Folders monitored with IMAP IDLE
poll_interval_seconds = 300

[ollama]
base_url = "http://192.168.1.169:11434"   # GPU host
model = "qwen3:14b"
embed_model = "nomic-embed-text"
timeout_seconds = 300

[sorting]
rules_file = "rules.txt"        # see Rules file below
log_file = "decisions.jsonl"
enabled = []                    # leaves or areas the daemon may move into
aliases = ["me@example.com"]    # your own addresses
sent_folder = "Sent"
correspondent_refresh_hours = 24
refile_keep_days = 30

[model]
provider = "ollama"             # or "anthropic"
anthropic_model = "claude-haiku-5-5"
min_confidence = 0.5

[refile.map]                    # old folder -> leaf, or "classify"; defaults in config.example.toml
Travel = "Personal.Travel"
Shopping = "classify"

[embedding]
enabled = true
min_similarity = 0.55   # Cosine similarity floor for fast-path
min_margin = 0.05       # top1 - top2 must exceed this
min_examples = 5        # Folders with fewer embeddings skip fast-path

[database]
path = "mailmap.db"
categories_file = "categories.txt"

[spam]
enabled = true
skip_folders = ["Junk", "Spam", "Trash", "Deleted Items", "Deleted"]
# rules: list of DSL rules — omit to use 40+ built-in defaults
```

### categories.txt

Lists the leaf folders, one `Area.Leaf: description` each. Mail is filed only into leaves, and the area folders are their parents. The model and `label` read the descriptions to choose a folder, so each one says what belongs in the leaf and where its nearest neighbors' mail goes instead. Most model errors are boundary cases between two leaves, and a tie-break sentence settles them.

```
Accounts.Security: Account access is at stake: two-factor codes, sign-in alerts,
new-device notices, password resets, suspicious activity warnings, from any
company. This takes precedence over the sender's usual folder.

Bulk.Events: An invitation to, or an update about, a specific gathering at a set
date and time. A venue's season or sale announcement without a specific booking
goes to Bulk.Promotions.
```

A continuation line that starts with a single word and a colon (`perspective: ...`) is read as a new category; rewrap it. The daemon reads the file at startup. To add a folder, add its leaf here with a description, deploy, and add it to `enabled`; a folder created only on the server is never chosen. Moving a message by hand does not change later decisions. Corrections reach the system through the answer key, `derive-rules` and `rules.txt`.

### Rules file

`rules.txt` (path set by `[sorting] rules_file`) holds one rule per line as `kind value target`. `#` starts a comment. `target` is a leaf or `INBOX`.

```
list_id   announce.example.org   Bulk.Newsletters
from      billing@example.com    Money.BankBills
domain    github.com             RKRoll.GitHub
```

`list_id` matches the id inside `<...>` of the `List-Id` header, `from` the exact address, and `domain` the domain and its subdomains (longest match wins). Matching ignores case. Kinds are checked in that order. A malformed line or an unknown target stops the command at startup.

Rules are a shortcut for senders whose mail always belongs in one leaf; everything else goes to the model, which judges each message against the descriptions. Write them from labeled data with `derive-rules`, not by sender volume: many senders mix kinds of mail, such as a social network's notifications and its security alerts. Leave out `.People` targets, which would move new personal mail out of INBOX before the correspondent stage keeps it, and domain rules for shared sending services such as Constant Contact.

```bash
mailmap categories         # List current categories
mailmap learn              # Generate categories from existing Thunderbird folders
mailmap init --limit 500   # Analyze emails and suggest folder structure
```

## First-Time Setup

### 1. Pull models on the GPU host

```bash
ollama pull qwen3:14b
ollama pull nomic-embed-text
```

### 2. Seed embeddings from existing folders

This scans every non-system IMAP folder, imports emails into the database with `classification = folder_name`, computes embeddings, and builds centroids — all before classifying anything new.

```bash
export MAILMAP_IMAP_USERNAME=you@example.com
export MAILMAP_IMAP_PASSWORD=yourpassword

mailmap embed --seed-from-imap
```

### 3. Classify INBOX

```bash
mailmap classify --source-type imap
```

### 4. Review results

```bash
mailmap summary
mailmap list --limit 100
```

### 5. Transfer (copy to category folders)

```bash
mailmap transfer --rate-limit 1.0
```

### 6. Start the daemon for ongoing classification

```bash
mailmap daemon --move --dry-run     # log decisions only
mailmap daemon --move               # move mail whose target is in [sorting] enabled
```

## CLI Commands

### Daemon

```bash
mailmap daemon                      # Monitor INBOX, classify new emails
mailmap daemon --move               # Also move mail whose target is enabled
mailmap daemon --dry-run            # Log decisions, move nothing (overrides --move)
mailmap daemon --process-existing   # Classify existing unclassified emails first
```

### Sorting

```bash
mailmap refile --folder OLD [--dry-run] [--limit N] [--rate-limit SECS]  # Run the pipeline over an old folder and move the results
mailmap correspondents              # Rebuild the correspondent list from the Sent folder
mailmap sample --total N --out key.csv   # Stratified sample as a CSV to label by hand
mailmap label --key key.csv [--model anthropic:claude-opus-5-5]   # Fill empty labels with a model; resumes where it stopped
mailmap derive-rules --key key.csv [--min-count 5] [--min-agreement 0.95] [--rules rules.txt]   # Print rules the key supports and existing rules it contradicts
mailmap eval --key key.csv [--model SPEC ...] [--disagreements out.csv]   # Per-stage coverage and accuracy per model, plus a summary
```

`derive-rules` groups the key's labeled rows by List-Id, From address and From domain, and prints a `rules.txt` line for each group with at least `--min-count` rows whose most common label covers at least `--min-agreement` of them. Each line follows a `# n=<rows> agreement=<0.xx>` comment. Order is `list_id`, `from`, `domain`, each by row count descending. Junk and unlabeled rows are ignored, and labels that are not leaves of the category tree or `INBOX` are skipped and counted in the last line. A domain rule needs at least 2 distinct From addresses and is left out when the group's address and list_id rules already cover all its rows with the same target. With `--rules` (default: `[sorting] rules_file`, when it exists) it also prints `# contradicted: <rule>  n=<rows> agreement=<0.xx> key says <label>` for each existing rule that matches at least `--min-count` key rows with fewer than `--min-agreement` of them carrying its target. It never proposes a `.People` target and never writes `rules.txt`. Review its domain rules by hand before copying them.

A model spec is `provider:model`, split on the first `:`. Providers are `anthropic` (`ANTHROPIC_API_KEY`), `ollama` (`[ollama] base_url`) and `opencode` (`OPENCODE_API_KEY`, `[model] opencode_base_url`). Without `--model`, `eval` uses `[model] provider`.

```bash
mailmap eval --key key.csv --model anthropic:claude-haiku-5-5 --model ollama:qwen3:14b --disagreements disputes.csv
```

`--disagreements` writes the rows where any model's answer differs from the label, Junk rows included, one column per model.

`eval` runs the pipeline as the daemon does, which keeps a person's mail in INBOX until refile files it. An INBOX answer therefore counts as right for a `.People` label. Rules derived from a key score perfectly on that key; measure them on labels they were not derived from.

`refile --folder INBOX` ignores `enabled` and moves correspondent mail older than `refile_keep_days` (30) out of INBOX into `ECCG.People` or `Personal.People`. Run it with `--dry-run` first.

### Bulk Classification

```bash
mailmap classify                    # From Thunderbird cache (default)
mailmap classify --source-type imap # Directly from IMAP
mailmap classify --folder INBOX --limit 200
mailmap classify --force            # Re-classify already-processed emails
mailmap classify --concurrency 4    # Parallel LLM calls
mailmap classify --copy             # Copy to folders after classifying
mailmap classify --move             # Move to folders after classifying
mailmap classify --rate-limit 2.0   # Seconds between transfer ops
```

### Embeddings and Centroids

```bash
mailmap embed                       # Embed any classified emails missing embeddings
mailmap embed --seed-from-imap      # Import all IMAP folders into DB, then embed
mailmap embed --rebuild             # Wipe all embeddings/centroids and recompute
```

### Sync and Transfer

```bash
# Sync: marks transferred emails, detects manual moves, recomputes centroids
mailmap sync
mailmap sync --dry-run

# Transfer: move/copy pre-classified emails to IMAP folders
mailmap transfer
mailmap transfer --move
mailmap transfer --rate-limit 2.0
```

### Results and Maintenance

```bash
mailmap summary                     # Counts per category
mailmap list                        # Recent classifications
mailmap list --limit 200

mailmap clear                       # Clear all classifications (keeps emails)
mailmap clear --folder INBOX        # Clear only this folder's classifications
mailmap reset                       # Delete database entirely
mailmap dedup                       # Remove duplicate emails from category folders
mailmap dedup --dry-run
mailmap cleanup                     # Delete classification folders from IMAP
```

### Category Management

```bash
mailmap categories                  # List categories from categories.txt
mailmap learn                       # Generate descriptions from Thunderbird folders
mailmap init --limit 500            # Suggest folder structure from email samples
```

### IMAP Operations

```bash
mailmap folders                     # List all folders with counts
mailmap emails INBOX                # List emails in a folder
mailmap emails INBOX --limit 100
mailmap read INBOX 123              # Display email by UID

mailmap create-folder MyFolder
mailmap delete-folder MyFolder
mailmap move INBOX 123 Archive
mailmap copy INBOX 123 Archive
```

### Common Flags

All commands accept:

```bash
-c, --config PATH       Config file (default: config.toml)
-v, --verbose           Debug logging
--db-path PATH          Override database path
--ollama-url URL        Override Ollama base URL
--ollama-model MODEL    Override model name
```

Source commands (classify, learn, init) also accept:

```bash
--profile PATH          Thunderbird profile path
--folder SPEC           Process specific folder (e.g. INBOX or server.com:INBOX)
--source-type TYPE      'thunderbird' (default) or 'imap'
--limit N               Max emails: int for count, 0.1 for 10%
--random                Random sampling
```

## Architecture

```
┌──────────────────────────────────────────────────────────────────┐
│                         CLI (cli.py)                             │
├──────────────────────────────────────────────────────────────────┤
│  daemon │ refile │ classify │ embed │ sync │ transfer │ utils … │
├─────────────────────────────────────────────────────────────────-┤
│                                                                  │
│  ┌──────────────────────────────────────────────────────────┐    │
│  │                 decide (pipeline.py)                     │    │
│  │  auth → rule → map → correspondent → model               │    │
│  │  model: OllamaClient or Anthropic (providers.py)         │    │
│  └──────────────────────────────────────────────────────────┘    │
│                                                                  │
│  ┌─────────────────┐  ┌──────────────────┐  ┌───────────────┐   │
│  │    Sources      │  │     Targets      │  │  Core         │   │
│  │  Thunderbird    │  │  ImapTarget      │  │  LLM client   │   │
│  │  ImapSource     │  │  WebSocketTarget │  │  EmbedClient  │   │
│  └─────────────────┘  └──────────────────┘  │  Database     │   │
│                                             │  Categories   │   │
│  ┌────────────────────────────────────────┐  │  Spam rules   │   │
│  │         ImapClient / ImapListener      │  │  Content      │   │
│  │  IDLE monitoring · batch header fetch  │  └───────────────┘   │
│  └────────────────────────────────────────┘                      │
└──────────────────────────────────────────────────────────────────┘
```

## Database Schema

```sql
emails (
    message_id    TEXT PRIMARY KEY,
    folder_id     TEXT NOT NULL,   -- original IMAP folder
    subject       TEXT,
    from_addr     TEXT,
    mbox_path     TEXT,            -- mbox path or empty for IMAP-sourced
    classification TEXT,           -- predicted destination folder
    confidence    REAL,
    is_spam       INTEGER DEFAULT 0,
    spam_reason   TEXT,            -- which rule matched
    processed_at  TIMESTAMP,
    transferred_at TIMESTAMP,      -- when copied/moved to target folder
    embedding     BLOB,            -- float32 vector (nomic-embed-text, 768-dim)
    stage         TEXT             -- pipeline stage that decided: auth, rule, map, correspondent, model
);

folder_centroids (
    folder        TEXT PRIMARY KEY, -- classification name
    centroid      BLOB NOT NULL,    -- mean of all embeddings for this folder
    sample_count  INTEGER NOT NULL,
    updated_at    TIMESTAMP NOT NULL
);

correspondents (
    address       TEXT PRIMARY KEY, -- recipient of mail from an alias, from Sent
    count         INTEGER NOT NULL,
    last_sent     TEXT NOT NULL     -- ISO timestamp
);

labels (
    message_id    TEXT PRIMARY KEY,
    label         TEXT NOT NULL     -- hand label from the eval key
);
```

Schema migrations run automatically on startup — existing databases gain new columns without data loss.

## Spam Detection

Mailmap includes 40+ header-based spam rules covering Microsoft/Office 365, SpamAssassin, Rspamd, Barracuda, Proofpoint, Cisco IronPort, and others. Spam emails are marked in the database and skipped for LLM classification. Configure in `[spam]`:

```toml
[spam]
enabled = true
skip_folders = ["Junk", "Spam", "Trash"]
rules = [
    "X-Spam-Score >= 5.0",
    "X-Spam-Flag == YES",
    "X-MS-Exchange-Organization-SCL >= 5",
]
```

Rule DSL: `HEADER [/REGEX/] OPERATOR VALUE`

Operators: `>=`, `>`, `<=`, `<`, `==`, `!=`, `prefix`, `suffix`, `contains`, `in`, `exists`

## Deployment

```bash
../deploy.sh/deploy.sh update .   # Deploy code changes to server
../deploy.sh/deploy.sh init .     # Full initial deployment with infrastructure
```

deploy.sh runs `make`, whose `build` target exports the locked runtime dependencies (`uv export --frozen --no-dev`) and installs them into `build/lib` for the server's Python with `uv pip install --target build/lib --python-version $(VPS_PYTHON)`. `VPS_PYTHON` defaults to `3.14`, the server's Python. Override it (`make VPS_PYTHON=3.15`) when the server's Python changes.

## Testing

```bash
make test                              # uv sync, then the full suite
make lint                              # ruff
uv run pytest tests/test_embedding.py  # Embedding + classifier tests
uv run pytest -v                       # Verbose
```
