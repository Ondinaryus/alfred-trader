# ALFRED Research Backup and Disaster Recovery

This protects the local public-data research evidence without changing the
active models, Window 2, risk rules, or live-trading controls. Backups exclude
`.venv`, caches, logs, temporary files, credentials, `.env` files, and Git
secrets. SQLite files are copied with SQLite's online backup API while the
collector and shadow runner may continue operating.

## Commands

From the repository root:

```powershell
.\scripts\backup_alfred_research.ps1
.\scripts\verify_alfred_backup.ps1 -BackupPath .\backups\<backup-id>
.\scripts\restore_alfred_research.ps1 -BackupPath .\backups\<backup-id> -Destination C:\Temp\alfred-restore-drill -ConfirmRestore
```

The default destination is the Git-ignored `backups/` directory. Use
`-Destination E:\ALFRED-backups` for an external SSD or another local drive.
The restore command is fail-closed: it verifies the backup, requires explicit
confirmation, refuses the active repository/data directory, and requires an
empty destination. It never overwrites active research data.

Each backup is first written under an incomplete temporary directory. It is
renamed to a completed backup only after file hashes, SQLite integrity, Parquet
readability, evidence-window fingerprints, and trace/outcome counts verify.
The manifest records the Git commit/tag, Constitution version, every file,
size/hash, schema metadata, counts, and frozen window fingerprints.

Use `-Retain N` to keep the newest N verified backups. Old backup copies are
removed only after another complete verified backup exists; source research
data is never deleted. Do not use automatic deletion as a substitute for
copying a verified backup to independent storage.

## Restore drill

Always test recovery into a new temporary directory first. Compare the restored
SQLite counts and fingerprints with the manifest, then inspect the restored
derivatives metadata and Parquet archive. Only a separately governed recovery
workflow should restore into a production location.

For future cloud or VPS storage, copy a verified complete backup directory
using an organization-approved encrypted transfer or storage service. No paid
cloud dependency is added by this repository.
