#!/usr/bin/env bash
# Generates a fresh Obsidian Setup URI for adding another personal device later.
# Prompts interactively over SSH for credentials + the sls-id-v1:... ID recovery code
# saved in your password manager during initial setup, so the new device uses the exact same
# E2EE passphrase and idDerivationKey without touching local host state.
set -euo pipefail

if [ ! -t 0 ] || [ ! -t 1 ]; then
    echo "ERROR: Run interactively over SSH (TTY required)." >&2
    exit 1
fi

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
COUCH_URI="${AGENTVAULT_COUCH_URI:-}"
COUCH_DB="${AGENTVAULT_COUCH_DB:-agentvault}"
COUCH_USER="${AGENTVAULT_COUCH_USER:-}"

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
echo " AgentVault — Generate Fresh Obsidian Setup URI (SSH Only)"
echo "================================================================"
echo "CouchDB endpoint: $COUCH_URI / $COUCH_DB ($COUCH_USER)"
echo ""

read -r -s -p "1) CouchDB password for '$COUCH_USER': " COUCH_PASS
echo ""
read -r -s -p "2) Vault E2EE passphrase: " E2EE_PASS
echo ""
read -r -s -p "3) ID Recovery Code (sls-id-v1:...): " ID_REC_IN
echo ""

read -r -p "4) URI lifetime mode: [e]phemeral (7 days, recommended) or [p]ersistent? [e/p]: " URI_MODE_IN
case "${URI_MODE_IN:-e}" in
    p|P|persistent) URI_MODE="persistent" ;;
    *) URI_MODE="ephemeral" ;;
esac
read -r -s -p "5) Optional Setup URI passphrase (press Enter to auto-generate): " URI_PASS
echo ""

RESULT_JSON="$(
    jq -n \
        --arg host "$COUCH_URI" \
        --arg database "$COUCH_DB" \
        --arg user "$COUCH_USER" \
        --arg password "$COUCH_PASS" \
        --arg passphrase "$E2EE_PASS" \
        --arg idRecoveryCode "$ID_REC_IN" \
        --arg uriPassphrase "$URI_PASS" \
        --arg uriMode "$URI_MODE" \
        '{host:$host, database:$database, user:$user, password:$password, passphrase:$passphrase, idRecoveryCode:$idRecoveryCode, uriPassphrase:$uriPassphrase, uriMode:$uriMode}' \
    | node "$REPO_DIR/scripts/generate-setup-uri.mjs" --create
)"

SETUP_URI="$(printf '%s' "$RESULT_JSON" | jq -r '.setupURI')"
SETUP_PASS="$(printf '%s' "$RESULT_JSON" | jq -r '.setupPassphrase')"

echo ""
echo "================================================================"
echo " Fresh Obsidian Setup URI (NOT logged to disk)"
echo "================================================================"
echo "Setup URI Mode:       $URI_MODE"
echo "Setup URI Passphrase: $SETUP_PASS"
echo ""
echo "$SETUP_URI"
echo "================================================================"
unset COUCH_PASS E2EE_PASS ID_REC_IN URI_PASS RESULT_JSON SETUP_URI SETUP_PASS
