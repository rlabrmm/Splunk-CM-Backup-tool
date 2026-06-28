# Splunk Indexer Cluster Primary Bucket Backup Tool

A production-ready Python tool for backing up Splunk indexer cluster buckets by intelligently selecting and copying PRIMARY bucket copies only, avoiding redundant backups of replicated data.

## Features

- **Primary Copy Selection**: Automatically identifies and backs up only PRIMARY bucket copies using bucket flags
- **JSON/CSV Input**: Supports both JSON and CSV formats from Splunk REST API
- **Stateful Incremental Backup**: Tracks backup state in SQLite to avoid re-backing up unchanged buckets
- **Service Mode**: Run continuously as a systemd service with configurable intervals
- **Graceful Shutdown**: Handles SIGINT/SIGTERM for clean exits
- **Comprehensive Logging**: Detailed logs with configurable output
- **Dry-Run Mode**: Preview operations without executing
- **Command Export**: Generate shell scripts of rsync commands for review or manual execution
- **SSH-based Transfer**: Uses rsync over SSH for efficient, incremental transfers

## Requirements

- Python 3.11+
  - No additional python library is needed
- SSH access from backup server to all Splunk indexers
- `rsync` installed on all systems
- `splunk` user SSH keys configured for passwordless authentication

## How the Tool Works

**Important**: The tool reads the JSON/CSV file downloaded from the Cluster Manager, which contains the bucket ID and the `server_name` (hostname) for each bucket copy. The tool automatically determines which indexer holds each bucket's PRIMARY copy and connects to that specific indexer via SSH to perform the backup.

**Prerequisites for this to work correctly**:

1. **SSH Keys**: The `splunk-backup` user must have passwordless SSH access to ALL indexers in the cluster. The tool will SSH to whichever indexer is selected as the PRIMARY source for each bucket.

2. **Hostname Resolution**: All indexer hostnames (as they appear in the `server_name` field from the Cluster Manager API) must be resolvable from the backup server. This means:
   - Add all indexer hostnames to `/etc/hosts` on the backup server, OR
   - Ensure DNS resolves all indexer hostnames correctly

3. **Example `/etc/hosts` configuration**:
   ```
   192.168.1.10  spl-idx1
   192.168.1.11  spl-idx2
   192.168.1.12  spl-idx3
   192.168.1.13  spl-idx4
   192.168.1.14  spl-idx5
   192.168.1.15  spl-idx6
   192.168.1.16  cluster-master
   ```

If hostnames are not resolvable or SSH keys are not configured for a specific indexer, backups for buckets on that indexer will fail with "Connection refused" or "Host not found" errors.

## Installation

### 1. Create Backup User and Directory

```bash
sudo useradd -r -s /bin/bash -d /opt/splunk-backup splunk-backup
sudo mkdir -p /opt/splunk-backup
sudo chown -R splunk-backup:splunk-backup /opt/splunk-backup
```

### 2. Install Script

```bash
git clone https://github.com/rlabrmm/Splunk-CM-Backup-tool
cd Splunk-CM-Backup-tool
sudo cp splunk_backup_primary.py /opt/splunk-backup/
sudo chmod +x /opt/splunk-backup/splunk_backup_primary.py
```

### 3. Configure SSH Keys

On the backup server as `splunk-backup` user:

```bash
sudo -u splunk-backup ssh-keygen -t rsa -b 4096 -f /opt/splunk-backup/.ssh/id_rsa -N ""
```

Copy public key to all indexers:

```bash
for host in spl-idx1 spl-idx2 spl-idx3 spl-idx4 spl-idx5 spl-idx6; do
    sudo -u splunk-backup ssh-copy-id splunk@$host
done
```

### 4. Create Backup Destination

```bash
sudo mkdir -p /backup/splunk
sudo chown splunk-backup:splunk-backup /backup/splunk
```

### 5. Initialize State Directory

```bash
sudo mkdir -p /var/lib/splunk-backup
sudo chown splunk-backup:splunk-backup /var/lib/splunk-backup
```

## Usage

### Get Bucket Data from Cluster Manager

The tool requires bucket metadata from the Splunk Cluster Manager REST API:

```bash
curl -k -u admin:password \
  "https://cluster-master:8089/services/cluster/master/buckets?output_mode=json&count=0" \
  -o /opt/splunk-backup/full.json
```

### Basic One-Time Backup

```bash
sudo -u splunk-backup /opt/splunk-backup/splunk_backup_primary.py \
  --input /opt/splunk-backup/full.json \
  --destination /backup/splunk \
  --state-file /var/lib/splunk-backup/state.db \
  --execute \
  --mode once \
  --log-file /var/log/splunk-backup.log
```

### Dry-Run (Preview Only)

```bash
sudo -u splunk-backup /opt/splunk-backup/splunk_backup_primary.py \
  --input /opt/splunk-backup/full.json \
  --destination /backup/splunk \
  --state-file /var/lib/splunk-backup/state.db \
  --dry-run \
  --log-file /var/log/splunk-backup.log
```

### Custom Base Path (IMPORTANT)

If your Splunk indexers store data in a non-default location (e.g., `/data` instead of `/opt/splunk/var/lib/splunk`):

```bash
sudo -u splunk-backup /opt/splunk-backup/splunk_backup_primary.py \
  --input /opt/splunk-backup/full.json \
  --destination /backup/splunk \
  --base-remote-path /data \
  --state-file /var/lib/splunk-backup/state.db \
  --execute \
  --log-file /var/log/splunk-backup.log
```

**To find your Splunk data path:**

```bash
ssh splunk@spl-idx1 "/opt/splunk/bin/splunk show datastore-dir"
# Or check indexes.conf
ssh splunk@spl-idx1 "grep homePath /opt/splunk/etc/system/local/indexes.conf | head -1"
```

### Service Mode

Run continuously with 1-hour intervals:

```bash
sudo -u splunk-backup /opt/splunk-backup/splunk_backup_primary.py \
  --input /opt/splunk-backup/full.json \
  --destination /backup/splunk \
  --state-file /var/lib/splunk-backup/state.db \
  --mode service \
  --interval 3600 \
  --execute \
  --log-file /var/log/splunk-backup.log
```

## Command-Line Arguments

### Required Arguments

- `--destination PATH`: Root backup destination directory

### Input and State

- `--input PATH`: Path to CSV or JSON input file (default: `full.json`)
- `--state-file PATH`: SQLite state file for incremental backup (default: `backup_state.db`)

### Execution Mode

- `--mode {once,service}`: Run once or continuously (default: `once`)
- `--interval SECONDS`: Service mode check interval (default: `3600`)
- `--execute`: Actually execute rsync commands (without this, nothing is copied)
- `--dry-run`: Print commands without executing

### Backup Configuration

- `--base-remote-path PATH`: Base Splunk bucket path on indexers (default: `/opt/splunk/var/lib/splunk`)
  - **Use `/data` if your indexers store buckets in `/data/<index>/db/`**
  - **Use `/opt/splunk/var/lib/splunk` if buckets are in `/opt/splunk/var/lib/splunk/<index>/db/`**
- `--rsync-opts OPTIONS`: Custom rsync options (default: `-aHAX --numeric-ids`)

### Output Files

- `--log-file PATH`: Log file path (default: stdout)
- `--manifest-out PATH`: CSV manifest of all backup records (default: `backup_manifest.csv`)
- `--summary-out PATH`: JSON summary report (default: `backup_summary.json`)
- `--commands-out PATH`: Shell script containing rsync commands

## Systemd Service Configuration

Create `/etc/systemd/system/splunk-backup.service`:

```ini
[Unit]
Description=Splunk Primary Bucket Backup Service
After=network.target

[Service]
Type=simple
User=splunk-backup
Group=splunk-backup
WorkingDirectory=/opt/splunk-backup
ExecStartPre=/usr/bin/curl -k -u admin:password "https://cluster-master:8089/services/cluster/master/buckets?output_mode=json&count=0" -o /opt/splunk-backup/full.json
ExecStart=/opt/splunk-backup/splunk_backup_primary.py \
  --input /opt/splunk-backup/full.json \
  --destination /backup/splunk \
  --base-remote-path /data \
  --state-file /var/lib/splunk-backup/state.db \
  --mode service \
  --interval 3600 \
  --execute \
  --log-file /var/log/splunk-backup.log
Restart=on-failure
RestartSec=60

[Install]
WantedBy=multi-user.target
```

Enable and start:

```bash
sudo systemctl daemon-reload
sudo systemctl enable splunk-backup
sudo systemctl start splunk-backup
sudo systemctl status splunk-backup
```

## How It Works

### Primary Copy Selection Logic

The tool uses a prioritized algorithm to select the best PRIMARY copy of each bucket:

1. **Primary Flag Exact Match**: Bucket with `bucket_flags = 0xffffffffffffffff`
2. **Searchable with Flags**: Searchable buckets that have bucket_flags set
3. **Searchable without Flags**: Any searchable bucket
4. **Fallback**: Any bucket with a server_name

### Bucket Naming Convention

Splunk bucket IDs from the REST API use `~` separators:
```
_audit~100~34A8E488-1DBB-4250-8EB1-4443BB41CBE3
```

On disk, buckets have various prefixes:
```
db_1782028686_1780736776_100_34A8E488-1DBB-4250-8EB1-4443BB41CBE3/
rb_1782029621_1782028779_98_34A8E488-1DBB-4250-8EB1-4443BB41CBE3/
101_34A8E488-1DBB-4250-8EB1-4443BB41CBE3/
```

The tool uses SSH to find matching directories with wildcard pattern `*_<number>_<guid>`.

### Incremental Backup State

Backup state is tracked in SQLite with:
- Bucket ID
- Last backup timestamp
- Checksum (for change detection)
- Attempt count and error history

Only new or changed buckets are backed up in subsequent runs.

## Monitoring and Verification

### Check Backup Status

```bash
tail -f /var/log/splunk-backup.log
```

### Verify Backup Counts

```bash
# Count source buckets on an indexer
ssh splunk@spl-idx1 "find /data/*/db -maxdepth 1 -type d | wc -l"

# Count backed up buckets
find /backup/splunk -type d -name "*_*_*" | wc -l
```

### Check State Database

```bash
sqlite3 /var/lib/splunk-backup/state.db "SELECT status, COUNT(*) FROM backup_state GROUP BY status;"
```

## Troubleshooting

### SSH Connection Issues

Test SSH connectivity:

```bash
sudo -u splunk-backup ssh splunk@spl-idx1 "hostname && ls /data"
```

### Bucket Directory Not Found Errors

If you see "Cannot resolve bucket directory" errors:

1. **Check actual data path on indexers:**
   ```bash
   ssh splunk@spl-idx1 "ls -d /data/_audit/db | head -1"
   ssh splunk@spl-idx1 "ls -d /opt/splunk/var/lib/splunk/_audit/db | head -1"
   ```

2. **Use the correct base path:**
   ```bash
   # If buckets are in /data/<index>/db/
   --base-remote-path /data
   
   # If buckets are in /opt/splunk/var/lib/splunk/<index>/db/
   --base-remote-path /opt/splunk/var/lib/splunk
   ```

3. **Verify bucket naming:**
   ```bash
   ssh splunk@spl-idx1 "ls /data/_audit/db/ | head -5"
   ```

### Permission Denied

Ensure the `splunk` user on indexers has read access to bucket directories:

```bash
ssh splunk@spl-idx1 "ls -ld /data/_audit/db"
```

### Performance Issues

The tool makes one SSH call per bucket to resolve directory names. For large clusters (30K+ buckets), this can take time (~0.3s per bucket = ~2.5 hours for 30K buckets). To optimize:

- Run during off-peak hours
- Use service mode with longer intervals (e.g., `--interval 86400` for daily)
- Consider pre-warming connections with SSH ControlMaster:
  ```bash
  # In ~/.ssh/config
  Host spl-idx*
      ControlMaster auto
      ControlPath ~/.ssh/control-%r@%h:%p
      ControlPersist 10m
  ```

### Rsync Errors

Common rsync errors and solutions:

- **"No such file or directory"**: Wrong `--base-remote-path`, check your Splunk data path
- **"Permission denied"**: SSH user lacks read permissions on bucket directories
- **Timeout**: Check network connectivity between backup server and indexers

## Output Files

### backup_manifest.csv

Complete record of all backup decisions and actions:
- Bucket ID, index, server
- Primary selection method
- Backup status and reason
- Source and destination paths

### backup_summary.json

Execution statistics:
```json
{
  "execution_time": "2026-06-28T14:15:03",
  "mode": "once",
  "statistics": {
    "total_buckets": 32749,
    "selected_primary": 32749,
    "succeeded": 28450,
    "failed": 4299
  }
}
```

## Security Considerations

- Use SSH key-based authentication (no passwords in scripts)
- Restrict `splunk-backup` user to read-only SSH access on indexers
- Secure the REST API credentials (use environment variables or secrets manager)
- Protect backup destination with appropriate filesystem permissions
- Consider encrypting backups at rest
- Audit backup logs regularly

## Restore Procedure

To restore a bucket to an indexer:

```bash
# Stop Splunk
/opt/splunk/bin/splunk stop

# Copy bucket back
rsync -aHAX /backup/splunk/_audit/db/db_1782028686_1780736776_106_GUID/ \
  /data/_audit/db/db_1782028686_1780736776_106_GUID/

# Fix ownership
chown -R splunk:splunk /data/_audit/db/db_1782028686_1780736776_106_GUID/

# Start Splunk
/opt/splunk/bin/splunk start

# Verify
/opt/splunk/bin/splunk search "index=_audit | stats count"
```

## Cron-based Alternative (without systemd)

Add to crontab for `splunk-backup` user:

```bash
# Update bucket list every 30 minutes
*/30 * * * * curl -k -u admin:password "https://cluster-master:8089/services/cluster/master/buckets?output_mode=json&count=0" -o /opt/splunk-backup/full.json 2>&1 | logger -t splunk-backup-curl

# Run backup every hour
0 * * * * /opt/splunk-backup/splunk_backup_primary.py --input /opt/splunk-backup/full.json --destination /backup/splunk --base-remote-path /data --state-file /var/lib/splunk-backup/state.db --execute --log-file /var/log/splunk-backup.log 2>&1 | logger -t splunk-backup
```

## Performance Benchmarks

Typical performance (tested environment):
- **32,749 buckets** across 6 indexers
- **SSH resolution**: ~0.3s per bucket (total ~2.7 hours for directory lookups)
- **Rsync transfer**: Depends on bucket sizes and network bandwidth
- **State tracking**: Negligible overhead

## Known Limitations

1. **Per-bucket SSH overhead**: Each bucket requires one SSH call to resolve directory name
2. **No parallel transfers**: Backups run sequentially
3. **No compression**: Rsync transfers without compression (add `-z` to `--rsync-opts` if needed)
4. **No bandwidth management**: Use `--bwlimit` in rsync options if needed

## Example: Bandwidth-Limited Compressed Backup

```bash
sudo -u splunk-backup /opt/splunk-backup/splunk_backup_primary.py \
  --input /opt/splunk-backup/full.json \
  --destination /backup/splunk \
  --base-remote-path /data \
  --rsync-opts "-aHAXz --numeric-ids --bwlimit=50000" \
  --state-file /var/lib/splunk-backup/state.db \
  --execute \
  --log-file /var/log/splunk-backup.log
```

## Roadmap

Potential future enhancements:
- Parallel rsync transfers
- Bulk SSH directory listing (one call per server instead of per bucket)
- Direct REST API integration (no separate curl needed)
- Backup retention management
- Slack/email notifications
- Prometheus metrics export

## License

This tool is provided as-is for Splunk Enterprise backup operations.

## Contributing

Contributions welcome! Please:
1. Test thoroughly in non-production environments
2. Follow existing code style
3. Update documentation
4. Add examples for new features

## Support

For issues or questions, please open a GitHub issue with:
- Splunk version
- Python version
- Full command line used
- Relevant log excerpts
- Output of `--dry-run` mode

## Authors

Mohammad Reza Asadi : exmrasadi@gmail.com
