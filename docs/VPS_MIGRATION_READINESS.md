# ALFRED 24/7 VPS Migration Readiness

This is preparation only. The active Windows collector, shadow runner, Window
1, Window 2, traces, and outcomes are not migrated or interrupted by this
work.

## Linux setup

Recommended baseline: Ubuntu/Debian LTS, Python **3.11+**, 2 vCPU, 4 GB RAM,
and at least 20 GB SSD free. The measured archive projection is about 8.93 MB
per day, 0.268 GB per 30 days, and 0.804 GB per 90 days; keep substantial
headroom for SQLite, backups, and recovery copies. Use UTC time
synchronization.

```bash
sudo adduser --system --group --home /opt/alfred alfred
sudo install -d -o alfred -g alfred /opt/alfred-trader
# Clone privately using a read-only SSH deploy key, then:
cd /opt/alfred-trader
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

The repository currently runs from relative `data/`, `logs/`, and `backups/`
paths under its working directory. The Linux scripts use POSIX paths and `/proc`
identity checks; the existing Windows PowerShell helpers remain unchanged in
behavior. Phase 10 uses `fcntl` file locking on Linux and `msvcrt` on Windows.
UTC-aware timestamps and SIGTERM handling are shared.

## Commands and systemd templates

```bash
python -m alfred_trader.derivatives.service_runner run
python -m alfred_trader.derivatives.service_runner status
python -m alfred_trader.derivatives.service_runner health
python -m alfred_trader.derivatives.service_runner stop
python -m alfred_trader.phase10.service
```

Templates are in `deploy/systemd/`. Copying them to `/etc/systemd/system/` and
running `systemctl enable` is a later, human-controlled deployment step; this
task does not execute systemd commands. They run as non-root `alfred`, wait for
network availability, restart ordinary failures with bounded systemd start
limits, and write logs to journald (`journalctl -u alfred-shadow`). No secrets
are embedded.

## Private GitHub access

Create a dedicated read-only deploy key in GitHub repository settings and place
only its private key on the VPS with restrictive permissions outside the
repository. Add a host-key-pinned SSH config entry and clone using the SSH URL.
Never commit or print the key, password, token, or GitHub credentials. Rotate or
revoke the key independently of personal accounts.

## Backup transfer and dry run

```text
Windows live stack
  -> backup_alfred_research.ps1
  -> verify COMPLETE manifest and hashes
  -> transfer the backup directory to the VPS/SSD
  -> verify_alfred_backup.ps1 (or Python module) on destination
  -> restore into an isolated empty directory
  -> python -m alfred_trader.migration_dry_run --root /path/to/restore --network
```

Never copy live SQLite files directly while writers are active. The backup
helper uses SQLite's online backup API. The dry run opens databases read-only,
checks SQLite integrity, reads Parquet metadata, compares trace/outcome counts
and evidence-window fingerprints, and optionally checks Binance public REST
reachability. It acquires no collector lease and writes no traces/outcomes.
Network checks are public/read-only only; credentials are not needed.

## Future controlled cutover

1. Confirm Windows collector and shadow health.
2. Create and verify the final backup.
3. Gracefully stop Windows research services.
4. Record the cutover timestamp.
5. Transfer and verify the backup.
6. Restore on the VPS and run the dry run.
7. Confirm Window 2 fingerprint is unchanged.
8. Start the VPS derivatives collector and verify heartbeat/live writes.
9. Start the VPS shadow runner.
10. Confirm no duplicate traces or outcomes.
11. Record any migration interval as an operational gap.
12. Keep Windows services stopped to prevent dual writers.

## Security and frontend

Use a dedicated non-root user, SSH keys, a host firewall with only required
inbound ports, automatic security updates, time synchronization, disk alerts,
and no Binance/API/trading secrets. Do not expose SQLite or Parquet directly.
Streamlit should bind to localhost on a VPS by default. Later access can use an
SSH tunnel (`ssh -L 8501:127.0.0.1:8501 ...`) or a reviewed reverse proxy; no
public port 8501 is configured here.
