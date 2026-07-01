#!/usr/bin/env python3
"""
Splunk Indexer Cluster Primary Bucket Backup Tool

Production-ready tool for backing up Splunk indexer-cluster buckets from PRIMARY copies only.
Supports stateful incremental backup, service mode, REST API enrichment, and comprehensive reporting.

Author: Mohammad Reza Asadi > exmrasadi@gmail.com
Version: 1.0.0
Python: 3.11+
"""

import argparse
import csv
import json
import logging
import os
import re
import signal
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

# Constants
PRIMARY_FLAG = "0xffffffffffffffff"
DEFAULT_RSYNC_OPTS = "-aHAX --numeric-ids"
DEFAULT_BASE_REMOTE_PATH = "/opt/splunk/var/lib/splunk"
DEFAULT_INTERVAL = 3600  # 1 hour


@dataclass
class PeerRecord:
    """Normalized peer record for a bucket"""
    bucket_id: str
    index: str
    origin_site: str
    peer_guid: str
    server_name: str
    bucket_flags: str
    search_state: str
    status: str
    checksum: str = ""
    checksum_state: str = ""
    earliest_time: str = ""
    latest_time: str = ""
    bucket_size_vote: str = ""


@dataclass
class BackupRecord:
    """Backup manifest record"""
    bucket_id: str
    index: str
    origin_site: str
    peer_guid: str
    server_name: str
    bucket_flags: str
    search_state: str
    status: str
    selected_as_primary: bool
    primary_resolution_method: str
    backup_action: str
    backup_source_path: str
    backup_destination_path: str
    checksum: str = ""
    checksum_state: str = ""
    updated: str = ""
    reason: str = ""


class BackupState:
    """Manages backup state for incremental operations"""
    
    def __init__(self, state_file: Path):
        self.state_file = state_file
        self.conn = None
        self._init_db()
    
    def _init_db(self):
        """Initialize SQLite database for state tracking"""
        self.conn = sqlite3.connect(str(self.state_file))
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS backup_state (
                bucket_id TEXT PRIMARY KEY,
                peer_guid TEXT,
                server_name TEXT,
                backup_path TEXT,
                checksum TEXT,
                last_backup_time TEXT,
                status TEXT,
                attempt_count INTEGER DEFAULT 0,
                last_error TEXT
            )
        """)
        self.conn.commit()
    
    def get_bucket_state(self, bucket_id: str) -> Optional[Dict]:
        """Get state for a bucket"""
        cursor = self.conn.execute(
            "SELECT * FROM backup_state WHERE bucket_id = ?",
            (bucket_id,)
        )
        row = cursor.fetchone()
        if row:
            return {
                "bucket_id": row[0],
                "peer_guid": row[1],
                "server_name": row[2],
                "backup_path": row[3],
                "checksum": row[4],
                "last_backup_time": row[5],
                "status": row[6],
                "attempt_count": row[7],
                "last_error": row[8]
            }
        return None
    
    def update_bucket_state(self, bucket_id: str, peer_guid: str, server_name: str,
                           backup_path: str, checksum: str, status: str, error: str = ""):
        """Update state for a bucket"""
        existing = self.get_bucket_state(bucket_id)
        attempt_count = existing["attempt_count"] + 1 if existing else 1
        
        self.conn.execute("""
            INSERT OR REPLACE INTO backup_state 
            (bucket_id, peer_guid, server_name, backup_path, checksum, 
             last_backup_time, status, attempt_count, last_error)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (bucket_id, peer_guid, server_name, backup_path, checksum,
              datetime.now().isoformat(), status, attempt_count, error))
        self.conn.commit()
    
    def close(self):
        """Close database connection"""
        if self.conn:
            self.conn.close()


class SplunkBackupTool:
    """Main backup tool orchestrator"""
    
    def __init__(self, args):
        self.args = args
        self.logger = self._setup_logging()
        self.state = BackupState(Path(args.state_file))
        self.shutdown_requested = False
        
        # Register signal handlers for graceful shutdown
        signal.signal(signal.SIGINT, self._signal_handler)
        signal.signal(signal.SIGTERM, self._signal_handler)
        
        # Statistics
        self.stats = {
            "total_buckets": 0,
            "selected_primary": 0,
            "unresolved": 0,
            "skipped_unchanged": 0,
            "queued_new": 0,
            "queued_changed": 0,
            "attempted": 0,
            "succeeded": 0,
            "failed": 0,
            "ambiguous_primary": 0,
            "missing_server_name": 0
        }
    
    def _setup_logging(self) -> logging.Logger:
        """Setup logging configuration"""
        logger = logging.getLogger("splunk_backup")
        logger.setLevel(logging.INFO)
        
        formatter = logging.Formatter(
            '%(asctime)s - %(name)s - %(levelname)s - %(message)s'
        )
        
        # Console handler
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)
        
        # File handler if specified
        if self.args.log_file:
            file_handler = logging.FileHandler(self.args.log_file)
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)
        
        return logger
    
    def _signal_handler(self, signum, frame):
        """Handle shutdown signals gracefully"""
        self.logger.info(f"Received signal {signum}, initiating graceful shutdown...")
        self.shutdown_requested = True
    
    def run(self):
        """Main execution entry point"""
        try:
            if self.args.mode == "once":
                self._run_once()
            elif self.args.mode == "service":
                self._run_service()
            else:
                self.logger.error(f"Invalid mode: {self.args.mode}")
                sys.exit(1)
        finally:
            self.state.close()
    
    def _run_once(self):
        """Execute backup once and exit"""
        self.logger.info("Starting one-shot backup execution")
        self._process_backup()
        self._generate_outputs()
        self.logger.info("Backup execution completed")
    
    def _run_service(self):
        """Run as long-running service"""
        self.logger.info(f"Starting service mode with interval: {self.args.interval}s")
        
        while not self.shutdown_requested:
            try:
                self.logger.info("Starting backup cycle")
                self._process_backup()
                self._generate_outputs()
                
                if not self.shutdown_requested:
                    self.logger.info(f"Sleeping for {self.args.interval} seconds")
                    for _ in range(self.args.interval):
                        if self.shutdown_requested:
                            break
                        time.sleep(1)
            except Exception as e:
                self.logger.error(f"Error in service cycle: {e}", exc_info=True)
                if not self.shutdown_requested:
                    time.sleep(60)  # Wait a minute before retry
        
        self.logger.info("Service shutdown complete")
    
    def _process_backup(self):
        """Main backup processing logic"""
        # Reset stats for this cycle
        self.stats = {k: 0 for k in self.stats}
        
        # Read and normalize CSV
        self.logger.info(f"Reading input CSV: {self.args.input}")
        peer_records = self._read_and_normalize_csv()
        
        # Group by bucket and select primary
        self.logger.info("Selecting primary copies")
        backup_records = self._select_primary_copies(peer_records)
        
        # Determine actions based on state
        self.logger.info("Determining backup actions")
        actionable_records = self._determine_actions(backup_records)
        
        # Execute backup if requested
        if self.args.execute and actionable_records:
            self.logger.info(f"Executing backup for {len(actionable_records)} buckets")
            self._execute_backups(actionable_records)
        elif actionable_records:
            self.logger.info(f"Dry-run mode: Would backup {len(actionable_records)} buckets")
        
        # Store records for output generation
        self.backup_records = backup_records
    
    def _read_and_normalize_csv(self) -> List[PeerRecord]:
        """Read CSV or JSON and normalize to peer records"""
        peer_records = []
        
        # Detect input format
        if self.args.input.lower().endswith('.json'):
            self.logger.info("Detected JSON input format")
            peer_records = self._read_json_input()
        else:
            self.logger.info("Detected CSV input format")
            peer_records = self._read_csv_input()
        
        self.logger.info(f"Normalized {len(peer_records)} peer records from {self.stats['total_buckets']} buckets")
        return peer_records
    
    def _read_json_input(self) -> List[PeerRecord]:
        """Read JSON input from Splunk REST API"""
        peer_records = []
        
        with open(self.args.input, 'r', encoding='utf-8') as f:
            data = json.load(f)
        
        if not isinstance(data, dict) or 'entry' not in data:
            self.logger.error("Invalid JSON format: expected 'entry' key")
            return peer_records
        
        entries = data['entry']
        self.logger.info(f"Processing {len(entries)} entries from JSON")
        
        for entry in entries:
            self.stats["total_buckets"] += 1
            
            # Extract bucket identifiers
            bucket_id = entry.get('name', '') or entry.get('id', '')
            content = entry.get('content', {})
            
            index = content.get('index', '')
            if not index and bucket_id:
                match = re.search(r'([^~]+)~\d+~', bucket_id)
                if match:
                    index = match.group(1)
            
            origin_site = content.get('origin_site', 'default')
            
            # Get peers dictionary
            peers = content.get('peers', {})
            
            if not isinstance(peers, dict):
                continue
            
            # Process each peer
            for guid, peer_data in peers.items():
                if not isinstance(peer_data, dict):
                    continue
                
                peer_rec = PeerRecord(
                    bucket_id=bucket_id,
                    index=index,
                    origin_site=origin_site,
                    peer_guid=guid,
                    server_name=peer_data.get('server_name', ''),
                    bucket_flags=peer_data.get('bucket_flags', ''),
                    search_state=peer_data.get('search_state', ''),
                    status=peer_data.get('status', ''),
                    checksum=peer_data.get('checksum', ''),
                    checksum_state=peer_data.get('checksum_state', ''),
                    earliest_time=peer_data.get('earliest_time', ''),
                    latest_time=peer_data.get('latest_time', ''),
                    bucket_size_vote=peer_data.get('bucket_size_vote', '')
                )
                peer_records.append(peer_rec)
        
        return peer_records
    
    def _read_csv_input(self) -> List[PeerRecord]:
        """Read CSV input and normalize wide peer columns"""
        peer_records = []
        
        with open(self.args.input, 'r', encoding='utf-8') as f:
            reader = csv.DictReader(f)
            
            for row in reader:
                self.stats["total_buckets"] += 1
                
                # Extract bucket identifiers
                bucket_id = row.get('bucketID') or row.get('id') or row.get('title', '')
                index = row.get('index', '')
                
                # Extract index from bucket_id if not present
                if not index and bucket_id:
                    match = re.search(r'([^~]+)~\d+~', bucket_id)
                    if match:
                        index = match.group(1)
                
                origin_site = row.get('origin_site', 'default')
                
                # Discover peer GUIDs dynamically
                peer_guids = self._discover_peer_guids(row)
                
                # Normalize each peer into a record
                for guid in peer_guids:
                    peer_rec = self._extract_peer_record(row, bucket_id, index, origin_site, guid)
                    if peer_rec:
                        peer_records.append(peer_rec)
        
        return peer_records
    
    def _discover_peer_guids(self, row: Dict) -> Set[str]:
        """Dynamically discover peer GUIDs from column names"""
        guids = set()
        peer_pattern = re.compile(r'^peers\.([0-9A-F-]+)\.', re.IGNORECASE)
        
        for column in row.keys():
            match = peer_pattern.match(column)
            if match:
                guids.add(match.group(1))
        
        return guids
    
    def _extract_peer_record(self, row: Dict, bucket_id: str, index: str,
                            origin_site: str, guid: str) -> Optional[PeerRecord]:
        """Extract peer record from row"""
        # Check if this peer has any data
        bucket_flags = (row.get(f'peers.{guid}.bucket_flags') or '').strip()
        server_name = (row.get(f'peers.{guid}.server_name') or '').strip()
        search_state = (row.get(f'peers.{guid}.search_state') or '').strip()
        status = (row.get(f'peers.{guid}.status') or '').strip()
        
        # Skip if no meaningful data
        if not any([bucket_flags, server_name, search_state, status]):
            return None
        
        return PeerRecord(
            bucket_id=bucket_id,
            index=index,
            origin_site=origin_site,
            peer_guid=guid,
            server_name=server_name,
            bucket_flags=bucket_flags,
            search_state=search_state,
            status=status,
            checksum=(row.get(f'peers.{guid}.checksum') or '').strip(),
            checksum_state=(row.get(f'peers.{guid}.checksum_state') or '').strip(),
            earliest_time=(row.get(f'peers.{guid}.earliest_time') or '').strip(),
            latest_time=(row.get(f'peers.{guid}.latest_time') or '').strip(),
            bucket_size_vote=(row.get(f'peers.{guid}.bucket_size_vote') or '').strip()
        )
    
    def _select_primary_copies(self, peer_records: List[PeerRecord]) -> List[BackupRecord]:
        """Select primary copy for each bucket using prioritized logic"""
        # Group by bucket_id
        buckets = {}
        for rec in peer_records:
            if rec.bucket_id not in buckets:
                buckets[rec.bucket_id] = []
            buckets[rec.bucket_id].append(rec)
        
        backup_records = []
        
        for bucket_id, peers in buckets.items():
            selected, method, reason = self._select_best_peer(peers)
            
            if selected:
                self.stats["selected_primary"] += 1
                
                # Build backup paths
                bucket_name = self._extract_bucket_name(bucket_id)

                # Skip hot buckets — only back up db_ (warm/cold) buckets
                if bucket_name is None:
                    self.stats["unresolved"] += 1
                    continue

                source_path = f"{selected.server_name}:{self.args.base_remote_path}/{selected.index}/db/{bucket_name}"
                # Destination path is a placeholder; actual name is resolved at rsync time
                dest_path = os.path.join(
                    self.args.destination,
                    selected.index,
                    "db"
                )
                
                backup_rec = BackupRecord(
                    bucket_id=selected.bucket_id,
                    index=selected.index,
                    origin_site=selected.origin_site,
                    peer_guid=selected.peer_guid,
                    server_name=selected.server_name,
                    bucket_flags=selected.bucket_flags,
                    search_state=selected.search_state,
                    status=selected.status,
                    selected_as_primary=True,
                    primary_resolution_method=method,
                    backup_action="pending",
                    backup_source_path=source_path,
                    backup_destination_path=dest_path,
                    checksum=selected.checksum,
                    checksum_state=selected.checksum_state,
                    updated=datetime.now().isoformat(),
                    reason=reason
                )
                backup_records.append(backup_rec)
            else:
                self.stats["unresolved"] += 1
                self.logger.warning(f"Could not resolve primary for bucket: {bucket_id}")
        
        return backup_records
    
    def _select_best_peer(self, peers: List[PeerRecord]) -> Tuple[Optional[PeerRecord], str, str]:
        """
        Select best peer using prioritized logic:
        1. Exact primary flag match (0xffffffffffffffff)
        2. Searchable with bucket_flags present
        3. Searchable without flags
        4. Any peer with server_name
        """
        # Priority 1: Exact primary flag
        primary_peers = [p for p in peers if p.bucket_flags == PRIMARY_FLAG]
        
        if len(primary_peers) == 1:
            return primary_peers[0], "primary_flag_exact", "Single peer with primary flag"
        elif len(primary_peers) > 1:
            self.stats["ambiguous_primary"] += 1
            # Prefer Searchable among primaries
            searchable_primaries = [p for p in primary_peers if p.search_state == "Searchable"]
            if searchable_primaries:
                return searchable_primaries[0], "primary_flag_searchable", "Primary flag + searchable (ambiguous)"
            return primary_peers[0], "primary_flag_first", "Primary flag (ambiguous, took first)"
        
        # Priority 2: Searchable with flags present
        searchable_with_flags = [
            p for p in peers 
            if p.search_state == "Searchable" and p.bucket_flags and p.server_name
        ]
        if searchable_with_flags:
            return searchable_with_flags[0], "searchable_with_flags", "Searchable with bucket_flags"
        
        # Priority 3: Searchable
        searchable = [p for p in peers if p.search_state == "Searchable" and p.server_name]
        if searchable:
            return searchable[0], "searchable_fallback", "Searchable peer (no primary flag)"
        
        # Priority 4: Any peer with server_name
        with_server = [p for p in peers if p.server_name]
        if with_server:
            return with_server[0], "server_name_only", "Peer with server_name (last resort)"
        
        self.stats["missing_server_name"] += 1
        return None, "unresolved", "No peer with server_name found"
    
    def _extract_bucket_name(self, bucket_id: str) -> Optional[str]:
        """Extract bucket source glob pattern from bucket_id.

        Returns a glob string matching both:
          - db_TIMESTAMPS_NUM_GUID (warm/cold with timestamps)
          - NUM_GUID (just number and GUID)
        Skips rb_ and hot buckets by pattern.
        """
        if bucket_id.startswith('http'):
            bucket_id = bucket_id.split('/')[-1]

        parts = bucket_id.split('~')
        if len(parts) == 3:
            _index, number, guid = parts
            # Match both db_*_NUM_GUID and bare NUM_GUID patterns
            return f"*_{number}_{guid}"

        return None
    
    def _determine_actions(self, backup_records: List[BackupRecord]) -> List[BackupRecord]:
        """Determine which buckets need backup based on state"""
        actionable = []
        
        for rec in backup_records:
            state = self.state.get_bucket_state(rec.bucket_id)
            
            if not state:
                # New bucket
                rec.backup_action = "backup_new"
                rec.reason = "New bucket, never backed up"
                self.stats["queued_new"] += 1
                actionable.append(rec)
            elif state["status"] == "failed":
                # Retry failed
                rec.backup_action = "backup_retry"
                rec.reason = f"Retry failed backup (attempts: {state['attempt_count']})"
                self.stats["queued_changed"] += 1
                actionable.append(rec)
            elif state["checksum"] != rec.checksum and rec.checksum:
                # Changed checksum
                rec.backup_action = "backup_changed"
                rec.reason = "Checksum changed"
                self.stats["queued_changed"] += 1
                actionable.append(rec)
            elif state["peer_guid"] != rec.peer_guid:
                # Primary moved
                rec.backup_action = "backup_moved"
                rec.reason = f"Primary moved from {state['peer_guid'][:8]} to {rec.peer_guid[:8]}"
                self.stats["queued_changed"] += 1
                actionable.append(rec)
            else:
                # No change needed
                rec.backup_action = "skip_unchanged"
                rec.reason = "Already backed up, unchanged"
                self.stats["skipped_unchanged"] += 1
        
        return actionable
    
    def _execute_backups(self, records: List[BackupRecord]):
        """Execute rsync backup for records"""
        rsync_commands = []
        
        for rec in records:
            self.stats["attempted"] += 1
            
            # Build rsync command
            rsync_cmd = self._build_rsync_command(rec)
            
            if rsync_cmd is None:
                self.stats["failed"] += 1
                self.state.update_bucket_state(
                    rec.bucket_id, rec.peer_guid, rec.server_name,
                    rec.backup_destination_path, rec.checksum, "failed", "Bucket directory not found"
                )
                continue
            
            rsync_cmd, resolved_dest = rsync_cmd
            rsync_commands.append(rsync_cmd)
            
            if self.args.dry_run:
                self.logger.info(f"[DRY-RUN] {rsync_cmd}")
                continue
            
            # Create destination directory (using resolved name, not the wildcard placeholder)
            Path(resolved_dest).mkdir(parents=True, exist_ok=True)

            # Execute rsync
            try:
                self.logger.info(f"Backing up: {rec.bucket_id} from {rec.server_name}")
                result = subprocess.run(
                    rsync_cmd,
                    shell=True,
                    capture_output=True,
                    text=True,
                    timeout=3600  # 1 hour timeout
                )
                
                if result.returncode == 0:
                    self.stats["succeeded"] += 1
                    self.state.update_bucket_state(
                        rec.bucket_id, rec.peer_guid, rec.server_name,
                        rec.backup_destination_path, rec.checksum, "success"
                    )
                    self.logger.info(f"Success: {rec.bucket_id}")
                else:
                    self.stats["failed"] += 1
                    error_msg = result.stderr[:500] if result.stderr else "Unknown error"
                    self.state.update_bucket_state(
                        rec.bucket_id, rec.peer_guid, rec.server_name,
                        rec.backup_destination_path, rec.checksum, "failed", error_msg
                    )
                    self.logger.error(f"Failed: {rec.bucket_id} - {error_msg}")
                    
            except subprocess.TimeoutExpired:
                self.stats["failed"] += 1
                self.state.update_bucket_state(
                    rec.bucket_id, rec.peer_guid, rec.server_name,
                    rec.backup_destination_path, rec.checksum, "failed", "Timeout"
                )
                self.logger.error(f"Timeout: {rec.bucket_id}")
            except Exception as e:
                self.stats["failed"] += 1
                self.state.update_bucket_state(
                    rec.bucket_id, rec.peer_guid, rec.server_name,
                    rec.backup_destination_path, rec.checksum, "failed", str(e)
                )
                self.logger.error(f"Error: {rec.bucket_id} - {e}")
        
        # Save commands if requested
        if self.args.commands_out and rsync_commands:
            self._save_commands(rsync_commands)
    
    def _find_bucket_dir(self, server: str, base_path: str, pattern: str) -> Optional[str]:
        """Find actual bucket directory on indexer using SSH.
        
        Returns db_TIMESTAMPS_NUM_GUID or NUM_GUID buckets. Skips rb_ and hot_ buckets.
        """
        try:
            remote_cmd = f"ls -d {base_path}/{pattern} 2>/dev/null | grep -v -E '^{base_path}/(rb_|hot_)' | head -1"
            cmd = ["ssh", f"splunk@{server}", remote_cmd]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            if result.returncode == 0 and result.stdout.strip():
                full_path = result.stdout.strip()
                return full_path
            else:
                self.logger.debug(f"Bucket not found (or is rb_/hot_): {pattern} on {server}")
        except Exception as e:
            self.logger.warning(f"SSH error for {pattern} on {server}: {e}")
        return None

    def _build_rsync_command(self, rec: BackupRecord) -> Optional[Tuple[str, str]]:
        """Build rsync command for a backup record.

        Returns a tuple of (rsync_command, resolved_dest_path) or None if the
        bucket directory cannot be found on the remote indexer.
        """
        opts = self.args.rsync_opts
        
        # Extract server and path from source
        if ':' in rec.backup_source_path:
            server, path = rec.backup_source_path.split(':', 1)
            
            # If path contains wildcard, find actual directory
            if '*' in path:
                actual_path = self._find_bucket_dir(server, os.path.dirname(path), os.path.basename(path))
                if actual_path:
                    source = f"splunk@{server}:{actual_path}"
                    # Extract the real bucket directory name from resolved path
                    bucket_dir = os.path.basename(actual_path)
                    dest = os.path.join(rec.backup_destination_path, bucket_dir)
                else:
                    self.logger.error(f"Cannot resolve bucket directory: {path} on {server}")
                    return None
            else:
                source = f"splunk@{server}:{path}"
                dest = rec.backup_destination_path
        else:
            source = rec.backup_source_path
            dest = rec.backup_destination_path
        
        return f"rsync {opts} {source}/ {dest}/", dest
    
    def _save_commands(self, commands: List[str]):
        """Save rsync commands to shell script"""
        with open(self.args.commands_out, 'w') as f:
            f.write("#!/bin/bash\n")
            f.write("# Splunk Primary Bucket Backup Commands\n")
            f.write(f"# Generated: {datetime.now().isoformat()}\n\n")
            for cmd in commands:
                f.write(f"{cmd}\n")
        
        # Make executable
        os.chmod(self.args.commands_out, 0o755)
        self.logger.info(f"Saved {len(commands)} commands to: {self.args.commands_out}")
    
    def _generate_outputs(self):
        """Generate manifest CSV and summary JSON"""
        # Generate manifest CSV
        if self.args.manifest_out and hasattr(self, 'backup_records'):
            self._generate_manifest()
        
        # Generate summary JSON
        if self.args.summary_out:
            self._generate_summary()
    
    def _generate_manifest(self):
        """Generate CSV manifest of backup records"""
        with open(self.args.manifest_out, 'w', newline='') as f:
            fieldnames = [
                'bucket_id', 'index', 'origin_site', 'peer_guid', 'server_name',
                'bucket_flags', 'search_state', 'status', 'selected_as_primary',
                'primary_resolution_method', 'backup_action', 'backup_source_path',
                'backup_destination_path', 'checksum', 'checksum_state',
                'updated', 'reason'
            ]
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            
            for rec in self.backup_records:
                writer.writerow(asdict(rec))
        
        self.logger.info(f"Manifest written to: {self.args.manifest_out}")
    
    def _generate_summary(self):
        """Generate JSON summary report"""
        summary = {
            "execution_time": datetime.now().isoformat(),
            "mode": self.args.mode,
            "input_file": str(self.args.input),
            "destination": str(self.args.destination),
            "statistics": self.stats,
            "configuration": {
                "base_remote_path": self.args.base_remote_path,
                "rsync_opts": self.args.rsync_opts,
                "execute": self.args.execute,
                "dry_run": self.args.dry_run
            }
        }
        
        with open(self.args.summary_out, 'w') as f:
            json.dump(summary, f, indent=2)
        
        self.logger.info(f"Summary written to: {self.args.summary_out}")


def main():
    """Main entry point"""
    parser = argparse.ArgumentParser(
        description="Splunk Indexer Cluster Primary Bucket Backup Tool",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Dry-run backup from full.csv
  %(prog)s --input full.csv --destination /backup/splunk --dry-run
  
  # Execute one-time backup
  %(prog)s --input full.csv --destination /backup/splunk --execute --mode once
  
  # Run as service with 1-hour interval
  %(prog)s --input full.csv --destination /backup/splunk --execute --mode service --interval 3600
  
  # Generate commands script only
  %(prog)s --input full.csv --destination /backup/splunk --commands-out backup_commands.sh
        """
    )
    
    # Required arguments
    parser.add_argument('--input', type=str, default='full.json',
                       help='Path to CSV or JSON input file (default: full.json)')
    parser.add_argument('--destination', type=str, required=True,
                       help='Root backup destination directory')
    
    # State and mode
    parser.add_argument('--state-file', type=str, default='backup_state.db',
                       help='State file for incremental backup (default: backup_state.db)')
    parser.add_argument('--mode', type=str, choices=['once', 'service'], default='once',
                       help='Execution mode: once or service (default: once)')
    parser.add_argument('--interval', type=int, default=DEFAULT_INTERVAL,
                       help=f'Service mode interval in seconds (default: {DEFAULT_INTERVAL})')
    
    # Backup configuration
    parser.add_argument('--base-remote-path', type=str, default=DEFAULT_BASE_REMOTE_PATH,
                       help=f'Base Splunk bucket path on indexers (default: {DEFAULT_BASE_REMOTE_PATH})')
    parser.add_argument('--rsync-opts', type=str, default=DEFAULT_RSYNC_OPTS,
                       help=f'Rsync options (default: {DEFAULT_RSYNC_OPTS})')
    
    # Execution control
    parser.add_argument('--execute', action='store_true',
                       help='Actually execute rsync (default: false)')
    parser.add_argument('--dry-run', action='store_true',
                       help='Print commands without executing')
    
    # Output files
    parser.add_argument('--manifest-out', type=str, default='backup_manifest.csv',
                       help='Output CSV manifest path (default: backup_manifest.csv)')
    parser.add_argument('--summary-out', type=str, default='backup_summary.json',
                       help='Output JSON summary path (default: backup_summary.json)')
    parser.add_argument('--commands-out', type=str,
                       help='Optional shell script output path for rsync commands')
    parser.add_argument('--log-file', type=str,
                       help='Optional log file path')
    
    # REST API (for future enhancement)
    parser.add_argument('--rest-url', type=str,
                       help='Splunk cluster manager REST base URL')
    parser.add_argument('--rest-token', type=str,
                       help='Bearer token for REST authentication')
    parser.add_argument('--rest-username', type=str,
                       help='Username for REST authentication')
    parser.add_argument('--rest-password', type=str,
                       help='Password for REST authentication')
    parser.add_argument('--rest-endpoint', type=str,
                       default='/services/cluster/master/buckets',
                       help='REST endpoint path (default: /services/cluster/master/buckets)')
    
    args = parser.parse_args()
    
    # Validate input file exists
    if not os.path.exists(args.input):
        print(f"Error: Input file not found: {args.input}", file=sys.stderr)
        sys.exit(1)
    
    # Run tool
    tool = SplunkBackupTool(args)
    tool.run()


if __name__ == "__main__":
    main()
