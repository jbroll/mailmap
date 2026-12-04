# Sorting v2 housekeeping

These are the one-time steps that go with `docs/superpowers/specs/2026-12-04-sorting-v2-design.md`. Run them in order. Record each value used, and each check result, in the log at the end.

## 1. Anthropic API key

1. Create a key in the Anthropic Console for mailmap.
2. Store it as `pass` entry `passwords/anthropic/mailmap`.
3. Add `ANTHROPIC_API_KEY=<value>` to `.env.production`. deploy.sh installs that file as `/etc/mailmap.env` on `gpu`.

Check: `systemctl show mailmap -p Environment` on `gpu` does not show the key. The daemon log shows no `ANTHROPIC_API_KEY` error once `provider = "anthropic"`.

## 2. Config and data files on `gpu`

1. In `/etc/mailmap/config.toml`, fill in the following:
   - `[sorting] aliases` with John's own addresses. Leave out `rkroll@rkroll.com`, which is Rachel Roll's address.
   - `sent_folder`, set to the Sent folder name shown by `mailmap folders`.
   - `enabled = []`.
   - The default `[refile.map]` from the spec.
2. Install the new `categories.txt` (the tree in the spec, one description per leaf) in `/var/lib/mailmap/`.
3. Draft `rules.txt` from a sender survey: the top sender domains and List-Ids per old folder, read through the read-only mailbox MCP or `mailmap emails`. Cover at least the domains behind about 85% of the volume.
4. Run `mailmap correspondents`.

Check: `mailmap correspondents` reports a count greater than 0. The daemon starts without exiting on rules or `enabled` errors.

## 3. Answer key

1. Run `mailmap sample --total 200 --out key.csv`.
2. John fills the `label` column with a leaf name, `INBOX` or `Junk`.
3. Store `key.csv` in `/var/lib/mailmap/`.

## 4. Eval and model choice

1. Run `mailmap eval --key key.csv --provider ollama` and save the report.
2. Run `mailmap eval --key key.csv --provider anthropic` and save the report.
3. Set `[model] provider` to the provider with the higher model-stage accuracy.
4. Fix rules that the rule stage gets wrong, then run eval again.

Check: rule-stage accuracy is at least 95%. Record both reports in the log.

## 5. Dry-run week

1. Deploy. `deploy.conf` already runs `daemon --config /etc/mailmap/config.toml --move --dry-run`.
2. After 7 days, review `decisions.jsonl`.
3. Add a leaf, or a whole area, to `enabled` once its logged decisions are right.
4. Remove `--dry-run` from `deploy.conf` and redeploy.

Check: moves show up in the log only for enabled targets.

## 6. Refile old mail

For each old folder in `[refile.map]`, starting with the fixed-target folders:
1. Run `mailmap refile --folder X --dry-run` and review the log lines.
2. Run `mailmap refile --folder X`.

Check: X is empty, except for kept or auth-failed messages.

## 7. Junk and phishing cleanup (manual, in Thunderbird)

1. Review the newest 150 messages in Junk. About 19 of them looked wanted in the survey. Move the wanted ones to INBOX or a leaf, and clear their Junk flag.
2. Find phishing outside Junk, in OnlineServices, Personal and Promotions, including messages flagged NonJunk. Move them to Junk, set the Junk flag, and clear NonJunk.

## 8. Retire old folders

Delete each old folder once `mailmap emails --folder X` shows it empty.

## Log

| Date | Step | Values and results |
|---|---|---|
