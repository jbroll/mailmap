# Sorting v2 housekeeping

These are the one-time steps that move the mailbox to the sorting v2 folder tree described in `README.md`. Run them in order. Record each value used, and each check result, in the log at the end.

## 1. Anthropic API key

1. Create a key in the Anthropic Console for mailmap.
2. Store it as `pass` entry `passwords/anthropic/mailmap-k1`.
3. Add `ANTHROPIC_API_KEY=<value>` to `secrets.env` at the repo root, next to the IMAP credentials. deploy.sh installs that file as `/etc/mailmap.env` on `gpu`; local runs load it too. Write plain `KEY=value` lines: the runit run script skips lines that start with `export`.

Check: after the deploy in step 3, `sudo awk -F= '/^[A-Z]/{print $1}' /etc/mailmap.env` on `gpu` lists the key's name.

## Running mailmap commands on `gpu`

`gpu` runs Void Linux with runit: the service is `/etc/sv/mailmap`, controlled with `sudo sv status|restart|stop mailmap`, logging to `/var/log/mailmap/current`. `/etc/mailmap.env` is readable by root only, so commands load it under sudo and run mailmap as `john` from `/var/lib/mailmap`:

```bash
sudo sh -c 'set -a; . /etc/mailmap.env; set +a; cd /var/lib/mailmap && exec chpst -u john:john /usr/local/bin/mailmap <command> --config /etc/mailmap/config.toml ...'
```

`rules_file`, `log_file`, `categories_file` and the database path are relative and resolve from `/var/lib/mailmap`. Run elsewhere, `refile` finds no `rules.txt` and moves everything on model answers. Commands below are written as `mailmap <command> ...` and use this form.

Commands that only read mail (`sample`, `label`, `eval`, `correspondents`) also run from a laptop checkout: a directory holding a copy of the deployed `config.toml` (with `[ollama] base_url` pointing at a tunnel such as `ssh -L 11435:localhost:11434 gpu`), `categories.txt` and `rules.txt`, with `secrets.env` loaded.

## 2. Config

1. Edit `config.toml` at the repo root, which is gitignored. Every deploy copies it to `/etc/mailmap/config.toml` and replaces what was there, so never edit the copy on `gpu`. Fill in:
   - `[ollama] base_url = "http://localhost:11434"`. Ollama on `gpu` listens on localhost only.
   - `[sorting] aliases` with John's own addresses: the From addresses in Sent. Leave out `rkroll@rkroll.com`, which is Rachel Roll's address.
   - `sent_folder`, set to the Sent folder name shown by `mailmap folders`.
   - `enabled = []`.
   - The `[model]` and `[refile.map]` blocks from `config.example.toml`.

Check: `config.toml` has `[sorting]`, `[model]` and `[refile.map]`.

## 3. Deploy in dry-run

1. Stop any old daemon: `sudo sv stop mailmap` if `/etc/sv/mailmap` exists. An old daemon moves mail with no dry-run, so it must not see the new folder names.
2. Deploy from the repo root with the sudo window open on `gpu`: `deploy.sh init` the first time, `deploy.sh update` after. `deploy.conf` runs `daemon --config /etc/mailmap/config.toml --move --dry-run`. The daemon restarts every two seconds until step 3.3, logging `Category tree is missing the required leaf: ECCG.People`.
3. Copy the repo's `categories.txt` (23 leaves, one description each) to `gpu:/var/lib/mailmap/`, which `john` owns.

Check: `sudo sv status mailmap` shows `run` with a growing uptime; `/var/log/mailmap/current` shows `Monitoring 1 folders with IDLE: INBOX`; `/etc/sv/mailmap/run` ends with `daemon --config /etc/mailmap/config.toml --move --dry-run`.

## 4. Data files on `gpu`

1. Draft `rules.txt` from a sender survey: the From domain and List-Id of every message in the old folders, ranked by volume. Write rules for bulk and automated senders with 15 or more messages; the model sorts smaller senders. Personal mail domains (gmail, yahoo, verizon, aol, outlook, roadrunner) and the co-op domains get no domain rule, because rules run before the correspondent stage. Keep it as `rules.txt` at the repo root and copy it to `gpu:/var/lib/mailmap/rules.txt` and `sudo sv restart mailmap`.
2. Run `mailmap correspondents`.

Check: `mailmap correspondents` reports a count greater than 0. After the restart the log shows no `Rules file rules.txt not found` line and the daemon keeps running.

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
6. Run `mailmap derive-rules --key key.csv --rules rules.txt` on the corrected key. Copy the qualifying rules (the lines without `#`) into `rules.txt`, and fix or delete each rule printed as `# contradicted:`. Then run eval again.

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
| 2026-12-04 | 1.3 | `.env.production` merged into `secrets.env` (IMAP username and password) and deleted. `ANTHROPIC_API_KEY` and `OPENCODE_API_KEY` added; `export` prefixes removed so runit loads them. |
| 2026-12-04 | 2 | Sent From addresses: `john@rkroll.com` 863, `j.b.roll@outlook.com` 131. `aliases` set to those two, `sent_folder = "Sent"`, `[ollama] base_url = "http://localhost:11434"`, `[model] provider = "ollama"`, `[refile.map]` from `config.example.toml`. |
| 2026-12-04 | 3 | No old daemon on `gpu` (`/etc/sv/mailmap` absent). `deploy.sh init` completed (modules `binary_service firewall`). `categories.txt` copied; `sv status` shows `run`, log shows `Monitoring 1 folders with IDLE: INBOX`, run script ends `--move --dry-run`. `/etc/mailmap.env` holds the four keys. |
| 2026-12-04 | 4.1 | Survey of 6,455 messages in 22 old folders. A first draft of 86 rules matched 55%, with 39 rules matching fewer than 15 messages each. Trimmed to 44 rules (senders with 15 or more messages), matching 3,104 (48%). Most of the rest is personal mail from gmail, yahoo, verizon, aol and other mailbox domains, left to the correspondent stage. Copied to `gpu:/var/lib/mailmap/rules.txt`; `sv restart` pending a sudo window. |
| 2026-12-04 | 4.2 | `mailmap correspondents`: 1,718 addresses upserted, 302 distinct correspondents. |
| 2026-12-04 | 5.1 | Run from a laptop checkout with the deployed config. `sample --total 300` wrote 342 rows to `key.csv`. |
| 2026-12-04 | 5.2 | `label --key key.csv` (Opus 5.5): labeled 337, missing 5 (no longer in the mailbox), failed 0. |
| 2026-12-04 | 6.3 | `eval` with `anthropic:claude-haiku-5-5`, 44-rule `rules.txt`: 290 scored rows, model accuracy 0.72, pipeline accuracy 0.54, 1.30 sec/msg, 0 errors. Rule stage: 33% coverage, 57% accuracy. Correspondent stage: 23% coverage, 11% accuracy. 45 Junk-labeled rows would be filed. `disputes-opus.csv` has 127 rows for John's review. |
| 2026-12-05 | 5.2 | `categories.txt` rewritten as admission criteria with tie-breaks (commit 75a660e). Key cleared and relabeled as `key-v2.csv`: labeled 337, missing 5, failed 0; 77 labels changed from `key.csv`, 24 Newsletters to Promotions, 17 Junk to Promotions. |
| 2026-12-05 | 6.3 | `eval --key key-v2.csv` with Haiku and the 44 hand rules: 307 scored rows, model 0.89, pipeline 0.77, rule stage 32% coverage at 0.57, correspondent stage 0.64 (INBOX now counts for `.People` labels). `disputes-v2.csv` has 64 rows, 28 of them Junk-labeled. |
| 2026-12-05 | 6.6 | `derive-rules --key key-v2.csv` proposed 14 rules; `domain shared1.ccsend.com` dropped as a shared sending domain. With the 13 derived rules: rule stage 25% coverage at 1.00 (derived from the same key, so in-sample), model 0.87, pipeline 0.85. Hand rules contradicted by the key: `domain facebookmail.com` 0.00, `domain wellnessliving.com` 0.67, `domain substack.com` 0.60. `rules.txt` not yet replaced. |
