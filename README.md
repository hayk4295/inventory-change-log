# Inventory Change Log

Compare real CSV inventory exports by stable asset ID. Record changes in a local SQLite journal to keep an auditable history of what was added, removed, or updated. No network calls or third-party dependencies; requires Python 3.10+.

## Reproduce the example

```text
python inventory.py compare before.csv after.csv
python inventory.py record before.csv --db example.db --scope helpdesk
python inventory.py record after.csv --db example.db --scope helpdesk
python inventory.py history --db example.db --scope helpdesk --limit 5
```

Asset L-002 was removed, L-003 was added, and L-001's status changed. Use a fresh journal filename for a first run. The first record establishes a baseline. Later captures compare against the last recorded snapshot; identical captures don't create extra history rows. Each different snapshot and its change event are saved in the same transaction.

CSV headers must be unique, and each row needs a stable nonempty ID. Use `--id-column` to pick a different identifier. Row/column order doesn't affect the comparison. Values are compared as text; empty text differs from a missing column. Changes list IDs and field names by default; use `--show-values` on a direct comparison only after checking that the report is safe to share. The local database stores the last full snapshot for each scope and summary history, so keep it private and out of version control. This is not a tamper-proof audit log.

## Exercise

Record the second sample one more time and check `"recorded": false`. Then copy it, change L-001's status, record the copy, and check that history has one new event naming the status field.

```text
python -m unittest discover -v
```
