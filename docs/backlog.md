# Backlog

## Read config from /etc/mailmap/config.toml

deploy.sh (`binary_service`) now writes `config.toml` to
`/etc/mailmap/config.toml`, root-owned mode 640 in a directory the service
cannot write, and deletes any `config.toml` it finds in the data directory
`/var/lib/mailmap`. The daemon reads `config.toml` from its working
directory (`--config` defaults to `config.toml`, and the `build/mailmap`
wrapper changes to `$MAILMAP_DATA_DIR`, default `/var/lib/mailmap`), so on
the next deploy it would start without its config.

Change in `deploy.conf`:

```bash
export BINARY_SERVICE_BINARY_ARGS="daemon --config /etc/mailmap/config.toml --move"
```

Nothing else moves. `mailmap.db` and `categories.txt` are data: they stay in
`/var/lib/mailmap`, the service-owned working directory, where the relative
`[database]` paths in `config.toml` already resolve. deploy.sh does not ship
`categories.txt`, so it still has to be put in `/var/lib/mailmap` by hand or
created there with `mailmap init`/`learn`.
