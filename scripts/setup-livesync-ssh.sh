#!/usr/bin/env bash
# Interactive SSH-only setup wizard for Self-hosted LiveSync CLI + CouchDB E2EE + Setup URI.
# Credentials are entered directly over SSH (TTY required), never logged or saved inside the vault.
# Designed for least-privilege non-admin CouchDB database users (never calls DELETE /<db>).
set -euo pipefail

if [ ! -t 0 ] || [ ! -t 1 ]; then
    echo "ERROR: This script MUST be run interactively via SSH (TTY required)." >&2
    echo "Do not pipe credentials from agent conversations, files, or logs." >&2
    exit 1
fi

# Ensure systemd --user works even when entered via `sudo -iu <agent-user>`
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
if [ -S "$XDG_RUNTIME_DIR/bus" ] && [ -z "${DBUS_SESSION_BUS_ADDRESS:-}" ]; then
    export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
fi

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
VAULT_DIR="${AGENTVAULT_DIR:-$HOME/agentvault}"
LIVESYNC_DB="${AGENTVAULT_LIVESYNC_DB:-$HOME/.local/share/agentvault-livesync}"
SETTINGS_FILE="$LIVESYNC_DB/settings.json"
LIVESYNC_BIN="${HOME}/.local/bin/livesync-cli"
COUCH_URI="${AGENTVAULT_COUCH_URI:-}"
COUCH_DB="${AGENTVAULT_COUCH_DB:-agentvault}"
COUCH_USER="${AGENTVAULT_COUCH_USER:-}"

umask 077
mkdir -p "$LIVESYNC_DB"
chmod 700 "$LIVESYNC_DB"

if [ ! -x "$LIVESYNC_BIN" ]; then
    echo "ERROR: livesync-cli not found at $LIVESYNC_BIN" >&2
    exit 1
fi
if [ ! -d "$VAULT_DIR" ]; then
    echo "ERROR: Vault directory not found at $VAULT_DIR" >&2
    exit 1
fi

if [ -z "$COUCH_URI" ]; then
    read -r -p "CouchDB endpoint URL (e.g. https://sync.example.com): " COUCH_URI
fi
COUCH_URI="${COUCH_URI%/}"
if [ -z "$COUCH_URI" ]; then
    echo "ERROR: CouchDB endpoint URL cannot be empty (set AGENTVAULT_COUCH_URI or enter interactively)." >&2
    exit 1
fi
if [ -z "$COUCH_USER" ]; then
    read -r -p "CouchDB non-admin database username: " COUCH_USER
fi
if [ -z "$COUCH_USER" ]; then
    echo "ERROR: CouchDB username cannot be empty (set AGENTVAULT_COUCH_USER or enter interactively)." >&2
    exit 1
fi

echo "================================================================"
echo " AgentVault — Secure LiveSync & E2EE Setup (SSH Interactive)"
echo "================================================================"
echo "Vault directory (synced):      $VAULT_DIR"
echo "LiveSync DB & config (local):  $LIVESYNC_DB  (mode 700, NOT synced)"
echo "CouchDB endpoint:              $COUCH_URI"
echo "CouchDB database:              $COUCH_DB"
echo "CouchDB user:                  $COUCH_USER (non-admin DB-scoped)"
echo ""

if [ -f "$SETTINGS_FILE" ] || [ -f "$LIVESYNC_DB/.livesync/reconstruction.json" ]; then
    echo "WARNING: Existing LiveSync state found in $LIVESYNC_DB"
    read -r -p "Reset local LiveSync DB/settings and reconfigure cleanly? [y/N]: " OVERWRITE
    case "$OVERWRITE" in
        [yY]|[yY][eE][sS]) ;;
        *) echo "Aborted without changes."; exit 0 ;;
    esac
fi

# Stop daemon if running to avoid LevelDB lock contention
if systemctl --user is-active --quiet agentvault-livesync.service 2>/dev/null; then
    echo "[INFO] Stopping running agentvault-livesync.service before reconfiguration..."
    systemctl --user stop agentvault-livesync.service
fi

# 1. CouchDB password (silent input)
read -r -s -p "1) Enter CouchDB password for '$COUCH_USER': " COUCH_PASS
echo ""
if [ -z "$COUCH_PASS" ]; then
    echo "ERROR: CouchDB password cannot be empty." >&2
    exit 1
fi

# 2. Verify CouchDB authentication & inspect doc_count via stdin curl config (password never in argv)
echo "[INFO] Verifying CouchDB credentials against $COUCH_URI/$COUCH_DB ..."
HTTP_TMP="$(mktemp)"
trap 'rm -f "$HTTP_TMP"' EXIT
HTTP_CODE="$(
    printf 'user = "%s:%s"\n' "$COUCH_USER" "$(printf '%s' "$COUCH_PASS" | sed 's/\\/\\\\/g; s/"/\\"/g')" \
    | curl -sS --max-time 15 -K - -o "$HTTP_TMP" -w '%{http_code}' "$COUCH_URI/$COUCH_DB"
)"

if [ "$HTTP_CODE" != "200" ]; then
    echo "ERROR: CouchDB authentication/access check failed (HTTP $HTTP_CODE)." >&2
    echo "Check your password and database permissions for '$COUCH_USER' on '$COUCH_DB'." >&2
    exit 1
fi

DOC_COUNT="$(jq -r '.doc_count // 0' "$HTTP_TMP" 2>/dev/null || echo 0)"
echo "[OK] Authenticated to CouchDB '$COUCH_DB' (current doc_count: $DOC_COUNT)."
rm -f "$HTTP_TMP"

# 3. Independent E2EE passphrase
echo ""
echo "2) End-to-End Encryption (E2EE) passphrase (MUST be independent from CouchDB password)."
read -r -s -p "   Enter E2EE passphrase (or press Enter to auto-generate a strong one): " E2EE_PASS
echo ""
E2EE_GENERATED=0
if [ -z "$E2EE_PASS" ]; then
    E2EE_PASS="$(node -e 'process.stdout.write(require("crypto").randomBytes(24).toString("base64url"))')"
    E2EE_GENERATED=1
    echo "   [INFO] Auto-generated a 192-bit random E2EE passphrase (will be shown ONCE at the end)."
else
    read -r -s -p "   Confirm E2EE passphrase: " E2EE_PASS_CONFIRM
    echo ""
    if [ "$E2EE_PASS" != "$E2EE_PASS_CONFIRM" ]; then
        echo "ERROR: E2EE passphrases do not match." >&2
        exit 1
    fi
fi

if [ "$E2EE_PASS" = "$COUCH_PASS" ]; then
    echo "ERROR: E2EE passphrase must be independent (different) from the CouchDB password." >&2
    exit 1
fi

# 4. Setup URI options
echo ""
echo "3) Setup URI options (used to onboard your personal Obsidian devices):"
read -r -p "   URI lifetime mode: [e]phemeral (7 days, recommended) or [p]ersistent? [e/p]: " URI_MODE_IN
case "${URI_MODE_IN:-e}" in
    p|P|persistent) URI_MODE="persistent" ;;
    *) URI_MODE="ephemeral" ;;
esac
read -r -s -p "   Optional Setup URI passphrase (press Enter to auto-generate): " URI_PASS
echo ""

# 5. Clean any stale local PouchDB / reconstruction state, then generate & apply canonical Setup URI
rm -rf "${LIVESYNC_DB:?}/.livesync" "${LIVESYNC_DB:?}"/*-livesync-v2* "${LIVESYNC_DB:?}/settings.json"

RESULT_JSON="$(
    jq -n \
        --arg host "$COUCH_URI" \
        --arg database "$COUCH_DB" \
        --arg user "$COUCH_USER" \
        --arg password "$COUCH_PASS" \
        --arg passphrase "$E2EE_PASS" \
        --arg uriPassphrase "$URI_PASS" \
        --arg uriMode "$URI_MODE" \
        '{host:$host, database:$database, user:$user, password:$password, passphrase:$passphrase, uriPassphrase:$uriPassphrase, uriMode:$uriMode}' \
    | node "$REPO_DIR/scripts/generate-setup-uri.mjs" --create
)"

SETUP_URI="$(printf '%s' "$RESULT_JSON" | jq -r '.setupURI')"
SETUP_PASS="$(printf '%s' "$RESULT_JSON" | jq -r '.setupPassphrase')"
ID_REC="$(printf '%s' "$RESULT_JSON" | jq -r '.idRecoveryCode // empty')"
USABLE_UNTIL="$(printf '%s' "$RESULT_JSON" | jq -r '.usableUntil // empty')"

"$LIVESYNC_BIN" init-settings "$SETTINGS_FILE" --force >/dev/null
printf '%s\n' "$SETUP_PASS" | "$LIVESYNC_BIN" "$LIVESYNC_DB" --settings "$SETTINGS_FILE" setup "$SETUP_URI" >/dev/null
chmod 600 "$SETTINGS_FILE"
echo "[OK] Applied canonical encrypted LiveSync configuration to $SETTINGS_FILE (chmod 600)."

# 6. Initial database bootstrap (non-admin CouchDB compatible: uses mirror + sync, never DELETE /<db>)
echo ""
SYNC_OK=1
if [ "$DOC_COUNT" -le 2 ]; then
    echo "[INFO] Remote CouchDB '$COUCH_DB' is fresh (doc_count=$DOC_COUNT)."
    echo "[INFO] Ensuring remote milestone is unlocked (non-admin document RW)..."
    "$LIVESYNC_BIN" "$LIVESYNC_DB" --settings "$SETTINGS_FILE" unlock-remote >/dev/null 2>&1 || true
    "$LIVESYNC_BIN" "$LIVESYNC_DB" --settings "$SETTINGS_FILE" mark-resolved >/dev/null 2>&1 || true

    echo "[INFO] Scanning local vault '$VAULT_DIR' into local PouchDB (mirror)..."
    if ! "$LIVESYNC_BIN" "$LIVESYNC_DB" --vault "$VAULT_DIR" --settings "$SETTINGS_FILE" mirror "$VAULT_DIR"; then
        SYNC_OK=0
    fi

    if [ "$SYNC_OK" -eq 1 ]; then
        echo "[INFO] Running initial encrypted replication to CouchDB '$COUCH_DB' (sync)..."
        if ! "$LIVESYNC_BIN" "$LIVESYNC_DB" --vault "$VAULT_DIR" --settings "$SETTINGS_FILE" sync; then
            SYNC_OK=0
        fi
    fi

    if [ "$SYNC_OK" -eq 1 ]; then
        echo "[OK] Initial E2EE replication completed without requiring CouchDB admin privileges."
    else
        echo "[WARN] Initial mirror/sync reported an error. Check output above before enabling sync." >&2
    fi
else
    echo "WARNING: Remote CouchDB '$COUCH_DB' already contains $DOC_COUNT document(s)."
    echo "Choose how to initialize synchronization (all options work without CouchDB admin):"
    echo "  1) mirror + sync — Merge local vault and remote DB bidirectionally (recommended)"
    echo "  2) fetch         — Reset local DB and pull remote state into local vault"
    echo "  3) skip          — Skip initial sync for now"
    read -r -p "Select [1/2/3]: " INIT_CHOICE
    case "$INIT_CHOICE" in
        1)
            "$LIVESYNC_BIN" "$LIVESYNC_DB" --settings "$SETTINGS_FILE" unlock-remote >/dev/null 2>&1 || true
            "$LIVESYNC_BIN" "$LIVESYNC_DB" --settings "$SETTINGS_FILE" mark-resolved >/dev/null 2>&1 || true
            "$LIVESYNC_BIN" "$LIVESYNC_DB" --vault "$VAULT_DIR" --settings "$SETTINGS_FILE" mirror "$VAULT_DIR" || SYNC_OK=0
            "$LIVESYNC_BIN" "$LIVESYNC_DB" --vault "$VAULT_DIR" --settings "$SETTINGS_FILE" sync || SYNC_OK=0
            ;;
        2)
            "$LIVESYNC_BIN" "$LIVESYNC_DB" --vault "$VAULT_DIR" --settings "$SETTINGS_FILE" fetch --force --write-settings || SYNC_OK=0
            ;;
        *)
            echo "[INFO] Skipping initial sync."
            SYNC_OK=0
            ;;
    esac
fi

# 7. Enable & start user systemd service for persistent bidirectional sync
echo ""
if [ "$SYNC_OK" -eq 1 ]; then
    echo "[INFO] Reloading systemd user daemon and starting agentvault-livesync.service..."
    systemctl --user daemon-reload
    systemctl --user enable --now agentvault-livesync.service
    sleep 2
    if systemctl --user is-active --quiet agentvault-livesync.service; then
        echo "[OK] agentvault-livesync.service is ACTIVE and enabled across reboots."
    else
        echo "WARNING: agentvault-livesync.service did not remain active. Check logs with:" >&2
        echo "  journalctl --user -u agentvault-livesync.service -n 50 --no-pager" >&2
    fi
else
    echo "[INFO] Skipped starting agentvault-livesync.service until sync issue is resolved."
fi

# 8. Display one-time secrets directly to SSH terminal (never saved to files/logs)
echo ""
echo "================================================================"
echo " SAVE THESE VALUES IN YOUR PASSWORD MANAGER NOW (SHOWN ONCE)"
echo "================================================================"
if [ "$E2EE_GENERATED" -eq 1 ]; then
    echo "Vault E2EE Passphrase:   $E2EE_PASS"
fi
if [ -n "$ID_REC" ]; then
    echo "ID Recovery Code:        $ID_REC"
fi
echo "Setup URI Mode:          $URI_MODE"
if [ -n "$USABLE_UNTIL" ]; then
    echo "Setup URI Usable Until:  $(node -e "console.log(new Date($USABLE_UNTIL).toISOString())")"
fi
echo "Setup URI Passphrase:    $SETUP_PASS"
echo ""
echo "Obsidian Setup URI:"
echo "$SETUP_URI"
echo "================================================================"
echo "Next on your personal Obsidian device:"
echo "  1. Create a new empty local vault (e.g. 'AgentVault') — DO NOT reuse your personal vault."
echo "  2. Install community plugin 'Self-hosted LiveSync'."
echo "  3. Open LiveSync Settings -> Setup -> 'Use the copied setup URI'."
echo "  4. Paste the Setup URI and enter the Setup URI Passphrase above."
echo "  5. Select 'Fetch' (Reset local & fetch from server) to pull the vault."
echo ""
echo "To generate a fresh Setup URI later for another device, run:"
echo "  $REPO_DIR/scripts/export-setup-uri-ssh.sh"

# Clear sensitive vars from shell memory before exit
unset COUCH_PASS E2EE_PASS E2EE_PASS_CONFIRM URI_PASS RESULT_JSON SETUP_URI SETUP_PASS ID_REC
