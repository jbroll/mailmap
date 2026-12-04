# Backlog

## Move `scan_sent` off the event loop

`scan_sent` runs on the event loop at daemon start and every 24 h, one SELECT+FETCH per Sent message. Move it off the loop if the Sent folder grows large.

## Remove the unused embedding classifier

Remove `HybridClassifier`, `embedding.py` and the `embed` command, unused since sorting v2.
