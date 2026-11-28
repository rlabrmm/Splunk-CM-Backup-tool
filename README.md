# Splunk CM Backup Tool

Version 1.1.1 copies closed Splunk index buckets from the primary peer recorded in a Cluster Manager export. The backup server requires Linux, Python 3.11+, SSH, and rsync. Install rsync on the indexers too.

## Backup policy

Exactly one peer must carry the primary flag (0xffffffffffffffff). The tool skips streaming entries and copies only db_<latest>_<earliest>_<id>_<origin-guid> directories from that peer. Replicas (rb_*), hot buckets, bare ID/GUID directories and frozen archives are excluded. If the primary only holds a replica, that bucket is not protected by this policy. Hot data becomes eligible after it rolls into a matching closed bucket.

The tool searches <base>/<index>/db then <cold-root>/<index>. Without a separate cold root, it checks <base>/<index>/colddb. Both tiers are copied to <destination>/<index>/db using the actual directory name.

## Try it offline

From the repository directory:

    python3 splunk_backup_primary.py --input examples/buckets.json --destination ./backup

This synthetic example writes a local SQLite state file, manifest and summary without contacting any indexer. For real operation, provide a fresh Cluster Manager REST JSON export or flattened CSV. The tool reads a file and does not query the API. Refresh the export independently before each cycle using atomic replacement.

## Preview a real export

Configure verified SSH host keys and noninteractive access to splunk@<indexer> for the backup service account. From a writable directory, run:

    python3 splunk_backup_primary.py --input /opt/splunk-backup/buckets.json \
      --destination /backup/splunk --base-remote-path /data --cold-remote-root /cold-data \
      --state-file preview.db --dry-run

This preview resolves directories over SSH without running rsync. For a one-time backup, replace --dry-run with --execute and use a persistent state file. Review the logs and summary for unresolved, deferred or failed buckets.

## Install the systemd service

The supplied unit runs as the existing local account splunk. From the repository directory:

    sudo install -d /opt/splunk-backup
    sudo install -m 0644 splunk_backup_primary.py /opt/splunk-backup/
    sudo install -d -o splunk -g splunk /backup/splunk
    sudo install -m 0644 splunk-backup.service /etc/systemd/system/

Place the real export at /opt/splunk-backup/buckets.json. Set SPLUNK_BASE_ROOT and SPLUNK_COLD_ROOT in the unit or a systemd override. These are parent directories; the program appends the index name. For example, /cold-data and index example resolve to /cold-data/example.

    sudo systemctl daemon-reload
    sudo systemctl enable --now splunk-backup
    journalctl -u splunk-backup

The unit keeps state and reports under /var/lib/splunk-backup. When upgrading, keep your existing destination and state file. Prior records without a matching db_ directory name are checked again; existing replica backups are not deleted.

License: Unlicense (see LICENSE).
