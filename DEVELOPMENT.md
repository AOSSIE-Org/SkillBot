# Development — Self-hosted Skill Bot

Maintainer notes for the self-hosted branch. See [README.md](./README.md) for setup and community usage.

## Knowledge gap log (`gap_log.jsonl`)

Gap entries are appended as one JSON object per line, off the Discord event loop via `asyncio.to_thread`. Writes are serialized with `gap_log_lock`, a thread lock, and a sidecar byte lock (`gap_log.jsonl.lock`). Before appending, an incomplete trailing record is recovered (a complete record missing its newline) or moved to `gap_log.jsonl.corrupt`, preserving all complete entries.

Inspect the log:

```bash
jq -r '.reason' gap_log.jsonl
jq . gap_log.jsonl
```

Legacy `gap_log.json` arrays are migrated on startup and on the first gap logged; the original is kept as `gap_log.json.migrated`. To migrate by hand without starting the bot:

```bash
python -c "import asyncio, bot; asyncio.run(bot.migrate_legacy_gap_log())"
```

Migration is idempotent: entries already in `gap_log.jsonl` are skipped regardless of JSON key order.
Malformed legacy files (invalid UTF-8/JSON or a non-array) are left untouched and logged so startup and
subsequent appends continue. Incomplete trailing target records — including truncated UTF-8 bytes — are
recovered (complete record missing its newline) or quarantined to `gap_log.jsonl.corrupt` before
migration/appends so complete history is preserved and logging keeps working.
