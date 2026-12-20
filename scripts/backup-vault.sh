#!/usr/bin/env bash
# Automated local backup of ~/agentvault into ~/.local/share/agentvault-backups
# Completely outside the synced vault directory so backups never sync to CouchDB.
# Maintains:
#   1. Local Git repository (per-file version history & instant diff/restore)
#   2. Daily compressed tar.gz archives with 14-day retention
set -euo pipefail

VAULT_DIR="${AGENTVAULT_DIR:-$HOME/agentvault}"
BACKUP_ROOT="${AGENTVAULT_BACKUP_DIR:-$HOME/.local/share/agentvault-backups}"
REPO_DIR="$BACKUP_ROOT/repo"
ARCHIVE_DIR="$BACKUP_ROOT/archives"
LOCKS_DIR="${AGENTVAULT_LOCKS_DIR:-$HOME/.local/state/agentvault/locks}"
RETENTION_DAYS="${AGENTVAULT_BACKUP_RETENTION_DAYS:-14}"

if [ ! -d "$VAULT_DIR" ]; then
    echo "Error: vault directory not found: $VAULT_DIR" >&2
    exit 1
fi

mkdir -p "$BACKUP_ROOT" "$REPO_DIR" "$ARCHIVE_DIR" "$LOCKS_DIR"
chmod 700 "$BACKUP_ROOT" "$LOCKS_DIR"

exec 9>"$LOCKS_DIR/backup.lock"
flock -x 9

if [ ! -d "$REPO_DIR/.git" ]; then
    git -C "$REPO_DIR" init -q -b main
    git -C "$REPO_DIR" config user.name "AgentVault Backup"
    git -C "$REPO_DIR" config user.email "agentvault-backup@localhost"
fi

# Mirror vault contents cleanly into backup git working tree (excluding .git, temp/lock files)
python3 - "$VAULT_DIR" "$REPO_DIR" <<'PY'
import os, shutil, sys
from pathlib import Path

src = Path(sys.argv[1]).resolve()
dst = Path(sys.argv[2]).resolve()

SKIP_DIRS = {".git", ".livesync"}
SKIP_SUFFIXES = (".tmp", ".temp", ".swp", ".swo", ".lock")

# Remove stale files/dirs in dst (except .git)
for root, dirs, files in os.walk(dst, topdown=False):
    r = Path(root)
    if ".git" in r.parts:
        continue
    rel = r.relative_to(dst)
    for f in files:
        if not (src / rel / f).exists():
            (r / f).unlink()
    for d in dirs:
        if d == ".git":
            continue
        if not (src / rel / d).is_dir():
            shutil.rmtree(r / d)

# Copy current files from src (never follow symlinks into backup mirror)
for root, dirs, files in os.walk(src, followlinks=False):
    r = Path(root)
    safe_dirs = []
    for d in dirs:
        if d in SKIP_DIRS:
            continue
        dp_src = r / d
        if dp_src.is_symlink():
            print(f"[WARN] backup skipping symlink directory: {dp_src.relative_to(src)}", file=sys.stderr)
            continue
        safe_dirs.append(d)
    dirs[:] = safe_dirs
    rel = r.relative_to(src)
    (dst / rel).mkdir(parents=True, exist_ok=True)
    for f in files:
        if f.endswith(SKIP_SUFFIXES) or f == "workspace.json" or f == "workspace-mobile.json":
            continue
        sp = r / f
        if sp.is_symlink():
            print(f"[WARN] backup skipping symlink file: {sp.relative_to(src)}", file=sys.stderr)
            continue
        try:
            sp.resolve(strict=True).relative_to(src)
        except (OSError, ValueError):
            print(f"[WARN] backup skipping path outside vault: {sp.relative_to(src)}", file=sys.stderr)
            continue
        dp = dst / rel / f
        if not dp.exists() or sp.stat().st_mtime_ns != dp.stat().st_mtime_ns or sp.stat().st_size != dp.stat().st_size:
            shutil.copy2(sp, dp)
PY

git -C "$REPO_DIR" add -A
if ! git -C "$REPO_DIR" diff --cached --quiet; then
    TS="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    git -C "$REPO_DIR" commit -q -m "snapshot: $TS"
    echo "[OK] Created Git backup commit: snapshot: $TS"
else
    echo "[OK] No vault changes since last Git backup."
fi

# Daily compressed archive (one per UTC day) + prune older than RETENTION_DAYS
DAY="$(date -u +%Y-%m-%d)"
ARCHIVE_PATH="$ARCHIVE_DIR/agentvault-$DAY.tar.gz"
if [ ! -f "$ARCHIVE_PATH" ]; then
    TMP_ARCHIVE="$ARCHIVE_DIR/.agentvault-$DAY.$$.tmp.tar.gz"
    tar -czf "$TMP_ARCHIVE" \
        --exclude='.git' \
        --exclude='.livesync' \
        --exclude='*.tmp' \
        --exclude='*.lock' \
        -C "$(dirname -- "$VAULT_DIR")" "$(basename -- "$VAULT_DIR")"
    mv "$TMP_ARCHIVE" "$ARCHIVE_PATH"
    chmod 600 "$ARCHIVE_PATH"
    echo "[OK] Created daily archive: $ARCHIVE_PATH"
fi

find "$ARCHIVE_DIR" -maxdepth 1 -type f -name 'agentvault-*.tar.gz' -mtime +"$RETENTION_DAYS" -delete

# Refresh zero-token SQLite FTS5 episodic index incrementally (unless disabled)
CLI="${AGENTVAULT_CLI:-$HOME/.local/bin/agentvault}"
if [ "${AGENTVAULT_INDEX_DB:-}" != "disabled" ]; then
    if [ -x "$CLI" ] && "$CLI" index --quiet; then
        echo "[OK] Index refresh completed."
    else
        echo "[WARN] Backup completed but index refresh failed." >&2
    fi
fi
