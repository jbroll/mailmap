# Sorting v2 housekeeping

These are the one-time steps that move the mailbox to the sorting v2 folder tree described in `README.md`. Run them in order. Record each value used, and each check result, in the log at the end.

## 1. Anthropic API key

1. Create a key in the Anthropic Console for mailmap.
2. Store it as `pass` entry `passwords/anthropic/mailmap-k1`.
3. Add `ANTHROPIC_API_KEY=<value>` to `secrets.env` at the repo root, next to the IMAP credentials. deploy.sh installs that file as `/etc/mailmap.env` on `gpu`; local runs load it too.

Check: `systemctl show mailmap -p Environment` on `gpu` does not show the key. The daemon log shows no `ANTHROPIC_API_KEY` error once `provider = "anthropic"`.

## Running mailmap commands on `gpu`

Run every `mailmap` command from `/var/lib/mailmap` with `/etc/mailmap.env` loaded and the config path given:

```bash
cd /var/lib/mailmap
set -a; . /etc/mailmap.env; set +a
mailmap <command> --config /etc/mailmap/config.toml ...
```

`rules_file`, `log_file`, `categories_file` and the database path are relative and resolve from that directory. Run elsewhere, `refile` finds no `rules.txt` and moves everything on model answers. Commands below are written as `mailmap <command> ...` and use this form, with `--config /etc/mailmap/config.toml` added after the command name.

## 2. Config on `gpu`

1. In `/etc/mailmap/config.toml`, fill in the following:
   - `[sorting] aliases` with John's own addresses. Leave out `rkroll@rkroll.com`, which is Rachel Roll's address.
   - `sent_folder`, set to the Sent folder name shown by `mailmap folders`.
   - `enabled = []`.
   - The `[refile.map]` block from `config.example.toml`.

Check: `/etc/mailmap/config.toml` exists on `gpu`. The old unit read `./config.toml` from its working directory, and a missing file at the new path makes the new unit crash-loop.

## 3. Deploy in dry-run

1. Stop the old daemon: `sudo systemctl stop mailmap`. It moves mail with no dry-run, so it must not see the new folder names.
2. Install the repo's `categories.txt` (23 leaves, one description each) in `/var/lib/mailmap/`. The new daemon exits at startup unless `ECCG.People` and `Personal.People` are leaves.
3. Deploy. `deploy.conf` runs `daemon --config /etc/mailmap/config.toml --move --dry-run`.

Check: `systemctl status mailmap` shows the service running with `--move --dry-run`.

## 4. Data files on `gpu`

1. Draft `rules.txt` from a sender survey: the top sender domains and List-Ids per old folder, read through the read-only mailbox MCP or `mailmap emails`. Cover at least the domains behind about 85% of the volume.
2. Run `mailmap correspondents`.

Check: `mailmap correspondents` reports a count greater than 0. The daemon starts without exiting on rules or `enabled` errors.

## 5. Answer key

Steps 5 and 6 run on `gpu` with the "Running mailmap commands on `gpu`" form. The database there holds the correspondents and `rules.txt` is in place.

1. Run `mailmap sample --total 300 --out key.csv`.
2. Run `mailmap label --key key.csv`. Opus 5.5 fills the `label` and `reason` columns. A 300-row run takes roughly 30-90 minutes and costs about $5, up to about $25 if thinking runs long, at $4 / $20 per million input / output tokens. Re-run it after an interruption or until it reports `failed 0`; it skips rows that already have a label. Label any rows still failing by hand.
3. Store `key.csv` in `/var/lib/mailmap/`.

## 6. Eval and model choice

1. OpenCode key: it is stored in `pass` at `passwords/opencode-go/mailmap-k1`. Add `OPENCODE_API_KEY=<value>` to `secrets.env` at the repo root and redeploy so it lands in `/etc/mailmap.env`. Check: `mailmap eval --key key.csv --model opencode:deepseek-v4.1-flash` shows `errors 0` in its summary row.
2. Pull the local models on `gpu`: `ollama pull qwen3:14b` and `ollama pull gemma4:12b`. Check: `ollama list` shows both.
3. Run `mailmap eval --key key.csv --disagreements disputes-opus.csv` once. John reads the rows in `disputes-opus.csv`, whose `reason` column holds Opus's explanation, and corrects wrong labels in `key.csv` by hand.
4. Run and save the report:
   ```bash
   mailmap eval --key key.csv --model anthropic:claude-haiku-5-5 --model opencode:deepseek-v4.1-flash --model ollama:qwen3:14b --model ollama:gemma4:12b --disagreements disputes-models.csv
   ```
5. Apply the winner, the model with the best accuracy and sec/msg in the summary table:
   - `ollama:<m>`: set `[model] provider = "ollama"` and `[ollama] model = "<m>"`.
   - `anthropic:<m>`: set `[model] provider = "anthropic"` and `anthropic_model = "<m>"`.
   - `opencode:<m>`: record it in the log and add a backlog item in `docs/backlog.md` for daemon support, since `provider` cannot be `opencode` yet.
6. Fix rules that the rule stage gets wrong, then run eval again.

Check: rule-stage accuracy is at least 95%. The report with one stage table per model and the summary is in the log. A `Model errors: N` line after the table means some model calls failed, and the model rows are incomplete. An `Unlabeled rows (skipped): N` line means rows in `key.csv` still have no label.

## 7. Dry-run week: review and enable

1. After 7 days, review `decisions.jsonl`.
2. Add a leaf, or a whole area, to `enabled` once its logged decisions are right.
3. Remove `--dry-run` from `deploy.conf` and redeploy.

Check: moves show up in the log only for enabled targets.

## 8. Refile old mail

For each old folder in `[refile.map]`, starting with the fixed-target folders:
1. Run `mailmap refile --folder X --dry-run` and review the log lines.
2. Run `mailmap refile --folder X`.

Check: X is empty, except for kept or auth-failed messages. Handle those in step 10.

`refile --folder INBOX` ignores `enabled` and moves correspondent mail older than `refile_keep_days` (30) out of INBOX into `ECCG.People` or `Personal.People`. Run it with `--dry-run` first.

## 9. Junk and phishing cleanup (manual, in Thunderbird)

1. Review the newest 150 messages in Junk. About 19 of them looked wanted in the survey. Move the wanted ones to INBOX or a leaf, and clear their Junk flag.
2. Find phishing outside Junk, in OnlineServices, Personal and Promotions, including messages flagged NonJunk. Move them to Junk, set the Junk flag, and clear NonJunk.

## 10. Retire old folders

Refile leaves kept and auth-failed messages in the old folder. For each leftover, open it in Thunderbird and move it by hand: to INBOX if it needs action, otherwise to the right leaf or to Junk.

Delete each old folder once `mailmap emails --folder X` shows it empty.

## Log

| Date | Step | Values and results |
|---|---|---|
| 2026-12-04 | 1.2 | Key stored at `passwords/anthropic/mailmap-k1`. |
| 2026-12-04 | 1.3 | `.env.production` merged into `secrets.env` (IMAP username and password) and deleted. `ANTHROPIC_API_KEY` not yet added. |
