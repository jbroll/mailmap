# Backlog

## Move `scan_sent` off the event loop

`scan_sent` runs on the event loop at daemon start and every 24 h, one SELECT+FETCH per Sent message. Move it off the loop if the Sent folder grows large.

## Learn from hand moves

The daemon records each decision in `decisions.jsonl` but never checks where the message ends up. Add a scheduled step that compares each filed message's current folder with its logged target and appends moved messages to a corrections key in the `key.csv` format. `derive-rules` and `eval` then use John's own corrections, and a corrected sender earns a rule after enough agreeing moves. The same step warns about server folders under the tree's areas that are missing from `categories.txt`.

## Remove the unused embedding classifier

Remove `HybridClassifier`, `embedding.py` and the `embed` command, unused since sorting v2.
