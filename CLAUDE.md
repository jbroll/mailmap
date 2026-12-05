# CLAUDE.md

Developer guidance for Claude Code when working with this repository.

## Quick Start

```bash
uv sync                         # .venv from uv.lock, dev group included

export MAILMAP_IMAP_USERNAME="your-email@example.com"
export MAILMAP_IMAP_PASSWORD="your-password"
```

## Testing

```bash
uv run pytest                          # All tests
uv run pytest tests/test_database.py   # Specific file
uv run pytest -v                       # Verbose
uv run ruff check .                    # Lint
```

## Deployment

```bash
../deploy.sh/deploy.sh update .   # Deploy code changes to server
../deploy.sh/deploy.sh init .     # Full initial deployment (includes infrastructure)
```

## Project Structure

```
mailmap/
├── cli.py              # Argument parsing, command dispatch
├── main.py             # Entry point
├── commands/           # Command implementations
│   ├── daemon.py       # IMAP IDLE listener, EmailProcessor (calls decide)
│   ├── refile.py       # refile: run decide over an old folder, UID MOVE
│   ├── correspondents.py # correspondents: scan Sent into the table
│   ├── sample.py       # sample: stratified CSV answer key
│   ├── evaluate.py     # eval: per-stage coverage and accuracy per model, disagreements CSV
│   ├── label.py        # label: fill key labels with a model
│   ├── classify.py     # Bulk classification
│   ├── embed.py        # Embedding bootstrap and centroid rebuild
│   ├── learn.py        # Learn categories from Thunderbird
│   ├── init.py         # Suggest folder structure
│   ├── upload.py       # Upload to IMAP, cleanup
│   ├── imap_ops.py     # IMAP management commands
│   └── utils.py        # list, summary, clear, reset, sync (+ drift detection)
├── sources/            # Email source abstractions
│   ├── thunderbird.py  # ThunderbirdSource
│   └── imap.py         # ImapSource
├── targets/            # Email target abstractions
│   ├── base.py         # EmailTarget protocol
│   ├── websocket.py    # WebSocketTarget (self-contained)
│   └── imap.py         # ImapTarget
├── prompts/            # LLM prompt templates (editable .txt files)
├── config.py           # TOML config with dataclasses
├── database.py         # SQLite operations
├── imap_client.py      # ImapClient (+ fetch_all_headers), ImapListener
├── llm.py              # Ollama REST client (OllamaClient)
├── embedding.py        # EmbeddingClient + pure-stdlib vector math
├── classifier.py       # HybridClassifier (classify/embed commands only, not the daemon)
├── pipeline.py         # decide(): auth, rule, map, correspondent, model
├── headers.py          # BODY.PEEK[HEADER] fetch, From/To/Cc/List-Id/Authentication-Results
├── rules.py            # rules file parsing and matching
├── tree.py             # leaves and areas from categories.txt, enabled checks
├── providers.py        # model providers: Ollama, Anthropic and OpenCode; `classify`, `ask`, `provider_from_spec`
├── decision_log.py     # decisions.jsonl lines
├── folders.py          # hierarchy delimiter, ensure_folder (create + subscribe)
├── correspondents.py   # Sent scan, correspondents table
├── categories.py       # categories.txt parsing
├── content.py          # Email body extraction/cleaning
├── spam.py             # Header-based spam detection
├── email.py            # UnifiedEmail dataclass
├── thunderbird.py      # Thunderbird profile detection
├── mbox.py             # Mbox file reading
├── profile.py          # Profile path utilities
├── websocket_server.py # WebSocket server for extension
└── protocol.py         # WebSocket message schemas
```

## Key Patterns

### Adding a New Command

1. Create handler in `commands/` (see existing files for patterns)
2. Add subparser in `cli.py`
3. Add dispatch in `cli.py` main function
4. Export from `commands/__init__.py`

### Decision Pipeline (daemon and refile)

`pipeline.decide(message, headers, mode) -> Decision(stage, target, score)`.
The first stage that answers wins; the stage name is stored in `emails.stage`
and in the decision log.

1. `auth`: first `Authentication-Results` has `dmarc=fail` or `spf=fail` → keep.
2. `rule`: `rules.txt` by `list_id`, then `from`, then `domain`.
3. `map`: refile mode only; `[refile.map]` fixed target (`classify` falls through).
4. `correspondent`: sender in `correspondents` and not in `aliases` → keep. In
   refile, older than `refile_keep_days` → `ECCG.People` or `Personal.People`.
5. `model`: leaves plus `INBOX`. Confidence below `min_confidence`, an unknown
   folder, or unparseable output → keep.

Outcomes are file (a leaf) or keep (stored as classification `INBOX`). Never
produce `Unknown`. A header-fetch or model error gives keep with action
`failed` and leaves `classification` NULL so `--process-existing` retries.
Categories are written with `.` and converted to the server delimiter in
`folders.py`.

### Email Processing Flow (Daemon)

```
ImapListener (IDLE)
    → on_new_email callback
    → loop.call_soon_threadsafe (thread-safe queue)
    → EmailProcessor.process_loop
    → _process_email
        → headers.fetch (BODY.PEEK[HEADER])
        → pipeline.decide
        → DB update (classification, confidence, stage)
        → decision_log line
        → move only if --move, not --dry-run, outcome is file, and the target
          or its area is in [sorting] enabled; else action is logged/kept
```

`refile` runs `decide` in refile mode over one old folder and ignores
`enabled`. The embedding classifier is not called by the daemon.

### Bulk Classification Flow (classify command)

Uses HybridClassifier (embedding centroids, then LLM), not `decide`.

The classify command handles two types of emails:

1. **New emails** — classified by HybridClassifier, processed concurrently
2. **Pre-classified but untransferred** — transfer only with rate limiting

```
Source (Thunderbird/IMAP)
    → For each email:
        - If classified + transferred → skip
        - If classified + NOT transferred → add to transfer queue
        - If NOT classified → add to classify queue
    → Process classify queue (concurrent HybridClassifier calls)
    → Process transfer queue (sequential, rate-limited)
```

Use `--rate-limit SECS` to control delay between transfer operations (default: 1.0s).

### Embedding Bootstrap (embed command)

Run once before classifying to seed embeddings from existing IMAP folder structure:

```bash
mailmap embed --seed-from-imap   # Import all folders → embed → build centroids
mailmap embed                    # Embed any classified emails missing embeddings
mailmap embed --rebuild          # Wipe all embeddings/centroids and recompute
```

`--seed-from-imap` scans every non-system IMAP folder (skips INBOX, Drafts,
Sent, Trash, Junk, Archive), imports emails with `classification = folder_name`,
then embeds everything and builds centroids. Folders not in `categories.txt`
are still imported — their centroids become training signal.

### Sync: Transfer State + Drift Detection

`mailmap sync` does two things:

1. **Transfer state**: Scans IMAP category folders, marks emails as transferred
   in the DB. Use `--dry-run` to preview.

2. **Drift detection**: For every email found on the server, if its
   `classification` in the DB differs from the folder it's actually in, the DB
   is updated to match and affected centroids are rebuilt. User manual moves
   in Thunderbird automatically become training data.

```
sync
    → clear transferred_at markers
    → scan each category folder on IMAP
    → for each message_id found:
        - mark as transferred
        - if DB classification != current folder → update classification,
          add both folders to dirty_folders
    → recompute centroids for dirty_folders
```

### Source/Target Abstraction

Sources yield `UnifiedEmail` objects from different backends:
- `ThunderbirdSource`: Local mbox files
- `ImapSource`: Direct IMAP fetch

Targets perform operations on classified emails:
- `ImapTarget`: Direct IMAP server operations
- `WebSocketTarget`: Via Thunderbird extension (manages its own server)

### Using Targets

```python
from mailmap.targets import select_target

target = select_target(config, "imap")  # Direct IMAP
target = select_target(config, "local", websocket_port=9753)  # WebSocket

async with target:
    await target.create_folder("MyFolder")
    await target.copy_email(message_id, "MyFolder", raw_bytes)
    folders = await target.list_folders()
```

### Config Loading

```python
from mailmap.config import load_config
config = load_config(Path("config.toml"))
# Credentials from env: MAILMAP_IMAP_USERNAME, MAILMAP_IMAP_PASSWORD
```

### Database Access

```python
from mailmap.database import Database
db = Database("mailmap.db")
db.connect()
db.init_schema()
# ... operations ...
db.close()
```

### LLM Classification (direct)

```python
async with OllamaClient(config.ollama) as llm:
    result = await llm.classify_email(subject, from_addr, body, folder_descriptions)
    # result.predicted_folder, result.confidence
```

### Embedding (direct)

```python
from mailmap.embedding import EmbeddingClient, cosine, centroid, vec_from_bytes

async with EmbeddingClient(config.ollama) as embedder:
    blob = await embedder.embed("Subject: ...\nFrom: ...")
    blobs = await embedder.embed_batch(["text1", "text2"])
```

Vector math uses stdlib `array.array('f')` — no numpy dependency.

### Hybrid Classifier (direct)

```python
from mailmap.classifier import HybridClassifier

async with OllamaClient(config.ollama) as llm, \
           EmbeddingClient(config.ollama) as embedder:
    classifier = HybridClassifier(config, db, llm, embedder)
    result = await classifier.classify(
        {"subject": ..., "from": ..., "body": ...,
         "message_id": ..., "attachments": []},
        folder_descriptions={"FolderName": "Description...", ...},
    )
    # result.predicted_folder, result.confidence
```

Centroids are loaded lazily from DB and cached per-process. Call
`classifier.invalidate_centroid(folder)` after manual updates.

## Prompt Templates

Located in `mailmap/prompts/`. Use Python format strings:

- `classify_email.txt`: `{subject}`, `{from_addr}`, `{body}`, `{folders_text}`, `{attachments_section}`
- `generate_folder_description.txt`: `{folder_name}`, `{samples_text}`

The classify prompt uses a calibrated confidence scale with inverted framing
("how often would this be wrong") and an anchored scale (0.95/0.80/0.65/0.50).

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
    spam_reason   TEXT,
    processed_at  TIMESTAMP,
    transferred_at TIMESTAMP,      -- when copied/moved to target folder
    embedding     BLOB,            -- float32 vector (nomic-embed-text, 768-dim)
    stage         TEXT             -- pipeline stage that decided: auth, rule, map, correspondent, model
);

folder_centroids (
    folder        TEXT PRIMARY KEY, -- classification name
    centroid      BLOB NOT NULL,    -- mean of all embeddings (3072 bytes)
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

Schema migrations run automatically on startup — existing databases gain new
columns without data loss.

## Environment Variables

| Variable | Usage |
|----------|-------|
| `MAILMAP_IMAP_USERNAME` | IMAP login |
| `MAILMAP_IMAP_PASSWORD` | IMAP password (never in config file) |
| `MAILMAP_WS_TOKEN` | WebSocket auth token |
