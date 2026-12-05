#!/usr/bin/env bash
# Reproducible verification suite for AgentVault v2.5.2.
# Conceptually separated into three selectable tiers:
#   --unit         Deterministic software tests (portable, temp-only, zero personal-env dependency)
#   --integration  Local LiveSync CLI + PouchDB + sandbox CLI/backup integration tests
#   --host         Personal installation & systemd/symlink diagnostics
# Running with no flags executes all three tiers in order.
set -euo pipefail

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
PASS=0
FAIL=0
RUN_UNIT=0
RUN_INTEGRATION=0
RUN_HOST=0

if [ "$#" -eq 0 ]; then
    RUN_UNIT=1
    RUN_INTEGRATION=1
    RUN_HOST=1
else
    for arg in "$@"; do
        case "$arg" in
            --unit) RUN_UNIT=1 ;;
            --integration) RUN_INTEGRATION=1 ;;
            --host) RUN_HOST=1 ;;
            --all) RUN_UNIT=1; RUN_INTEGRATION=1; RUN_HOST=1 ;;
            -h|--help)
                echo "Usage: bash scripts/verify-system.sh [--unit] [--integration] [--host] [--all]"
                exit 0
                ;;
            *)
                echo "Unknown option: $arg" >&2
                exit 2
                ;;
        esac
    done
fi

ok()   { echo "[PASS] $1"; PASS=$((PASS + 1)); }
fail() { echo "[FAIL] $1" >&2; FAIL=$((FAIL + 1)); }

TMP_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/agentvault-verify.XXXXXX")"
trap 'rm -rf "$TMP_ROOT"' EXIT

if [ "$RUN_UNIT" -eq 1 ]; then
    echo "=== Tier 1: Deterministic Portable Software Tests (tests/test_agentvault.py) ==="
    if python3 -m unittest discover -s "$REPO_DIR/tests" -v; then
        ok "Portable unittest suite passed (FIX-01..FIX-09, zero personal-env dependencies)"
    else
        fail "Portable unittest suite failed"
    fi
    echo ""
fi

if [ "$RUN_INTEGRATION" -eq 1 ]; then
echo "=== Tier 2A: LiveSync CLI binary & local PouchDB round-trip ==="
if "$HOME/.local/bin/livesync-cli" --help >/dev/null 2>&1; then
    ok "livesync-cli binary runs under Node $(node -v)"
else
    fail "livesync-cli binary failed to start"
fi

LS_DB="$TMP_ROOT/ls-db"
LS_VAULT="$TMP_ROOT/ls-vault"
LS_SETTINGS="$LS_DB/settings.json"
mkdir -p "$LS_DB" "$LS_VAULT"

URI_JSON="$(
    jq -n '{
      host: "https://example.invalid",
      database: "testvault",
      user: "testuser",
      password: "dummy-couch-password-not-real",
      passphrase: "dummy-e2ee-passphrase-not-real",
      uriPassphrase: "dummy-uri-passphrase",
      uriMode: "ephemeral"
    }' | node "$REPO_DIR/scripts/generate-setup-uri.mjs" --create
)"
TEST_URI="$(printf '%s' "$URI_JSON" | jq -r '.setupURI')"
if [[ "$TEST_URI" == obsidian://setuplivesync\?settings=* ]]; then
    ok "generate-setup-uri.mjs produced valid official Setup URI format"
else
    fail "generate-setup-uri.mjs output unexpected URI format"
fi

"$HOME/.local/bin/livesync-cli" init-settings "$LS_SETTINGS" >/dev/null 2>&1
if printf '%s\n' "dummy-uri-passphrase" | "$HOME/.local/bin/livesync-cli" "$LS_DB" --settings "$LS_SETTINGS" setup "$TEST_URI" >/dev/null 2>&1; then
    if jq -e '.encrypt == true and .usePathObfuscation == true and .idDerivationVersion == 1 and (.activeConfigurationId | length > 0) and (.remoteConfigurations[.activeConfigurationId].isEncrypted == true)' "$LS_SETTINGS" >/dev/null; then
        ok "livesync-cli setup decoded generated Setup URI cleanly (E2EE + path obfuscation + encrypted remoteConfigurations)"
    else
        fail "Decoded settings missing expected E2EE/remoteConfigurations fields"
    fi
else
    fail "livesync-cli setup failed to decode generated Setup URI"
fi

ID_REC="$(printf '%s' "$URI_JSON" | jq -r '.idRecoveryCode')"
LS_DB2="$TMP_ROOT/ls-db2"
LS_SETTINGS2="$LS_DB2/settings.json"
mkdir -p "$LS_DB2"
URI_JSON2="$(
    jq -n --arg idrc "$ID_REC" '{
      host: "https://example.invalid",
      database: "testvault",
      user: "testuser",
      password: "dummy-couch-password-not-real",
      passphrase: "dummy-e2ee-passphrase-not-real",
      idRecoveryCode: $idrc,
      uriPassphrase: "dummy-uri-passphrase-2",
      uriMode: "persistent"
    }' | node "$REPO_DIR/scripts/generate-setup-uri.mjs" --create
)"
TEST_URI2="$(printf '%s' "$URI_JSON2" | jq -r '.setupURI')"
"$HOME/.local/bin/livesync-cli" init-settings "$LS_SETTINGS2" >/dev/null 2>&1
if printf '%s\n' "dummy-uri-passphrase-2" | "$HOME/.local/bin/livesync-cli" "$LS_DB2" --settings "$LS_SETTINGS2" setup "$TEST_URI2" >/dev/null 2>&1 \
   && [ "$(printf '%s' "$URI_JSON2" | jq -r '.idRecoveryCode')" = "$ID_REC" ]; then
    ok "Setup URI regeneration with sls-id-v1 recovery code preserved ID key and decoded cleanly"
else
    fail "Setup URI regeneration with idRecoveryCode failed"
fi

if printf '# Roundtrip Test\nhello-agentvault\n' | "$HOME/.local/bin/livesync-cli" "$LS_DB" --settings "$LS_SETTINGS" put notes/roundtrip.md >/dev/null 2>&1; then
    CAT_OUT="$("$HOME/.local/bin/livesync-cli" "$LS_DB" --settings "$LS_SETTINGS" cat notes/roundtrip.md 2>/dev/null || true)"
    if [[ "$CAT_OUT" == *"hello-agentvault"* ]]; then
        ok "livesync-cli local PouchDB encrypted put/cat round-trip succeeded"
    else
        fail "livesync-cli cat output mismatch"
    fi
else
    fail "livesync-cli put failed"
fi

if "$HOME/.local/bin/livesync-cli" "$LS_DB" --settings "$LS_SETTINGS" mirror "$LS_VAULT" >/dev/null 2>&1 && grep -q "hello-agentvault" "$LS_VAULT/notes/roundtrip.md"; then
    ok "livesync-cli decoupled mirror (DB -> separate Vault dir) succeeded"
else
    fail "livesync-cli decoupled mirror failed"
fi

echo ""
echo "=== Tier 2B: AgentVault CLI Integration (sandbox + backup recovery) ==="

# Isolated sandbox vault for mutating, feature-parity, and negative tests (synthetic base; no ~/agentvault copy)
SB_VAULT="$TMP_ROOT/sb-vault"
SB_LOCKS="$TMP_ROOT/sb-locks"
SB_BACKUP="$TMP_ROOT/sb-backup"
mkdir -p "$SB_VAULT/_meta" "$SB_VAULT/global" "$SB_VAULT/projects/knowledge/decisions" "$SB_VAULT/wiki/concepts" "$SB_VAULT/wiki/systems" "$SB_VAULT/wiki/playbooks" "$SB_VAULT/handoffs"
cat > "$SB_VAULT/_meta/INDEX.md" <<'EOF'
---
type: index
status: active
---
# Master Index

| Project | Workspace | Status | Entry |
| :--- | :--- | :--- | :--- |
| `knowledge` | `/tmp/placeholder` | active | [[projects/knowledge/NOW]] / [[projects/knowledge/INVARIANTS]] |

## Knowledge Base
- [[wiki/INDEX]]
EOF
cat > "$SB_VAULT/projects/knowledge/INVARIANTS.md" <<'EOF'
---
type: invariants
project: knowledge
status: active
updated_at: 2026-12-05
---
# Enduring Invariants: `knowledge`
- Sandbox invariant.
EOF
cat > "$SB_VAULT/projects/knowledge/NOW.md" <<'EOF'
---
type: now
project: knowledge
status: active
updated_at: 2026-12-05
---
# Current Focus (Disposable)
- Sandbox current focus.
EOF
cat > "$SB_VAULT/wiki/concepts/llm-wiki-pattern.md" <<'EOF'
---
type: wiki
topic: concepts
project: knowledge
status: active
updated_at: 2026-12-05
summary: "Karpathy LLM Wiki pattern"
---
# LLM Wiki Pattern
Compounding Markdown wiki pattern.
EOF
cat > "$SB_VAULT/wiki/INDEX.md" <<'EOF'
---
type: index
status: active
---
# Wiki Index
- [[wiki/concepts/llm-wiki-pattern]]
EOF

# 2g. init-project v2 layout test with bare origin remote
SB_ORIGIN="$TMP_ROOT/sb-origin.git"
SB_PROJ_REPO="$TMP_ROOT/sb-demo-repo"
git init --bare -q -b main "$SB_ORIGIN"
mkdir -p "$SB_PROJ_REPO/docs"
git -C "$SB_PROJ_REPO" init -q -b main
git -C "$SB_PROJ_REPO" config user.email "verify@example.invalid"
git -C "$SB_PROJ_REPO" config user.name "Verify Bot"
printf '# Demo\n' > "$SB_PROJ_REPO/README.md"
printf '# Feature Doc\n' > "$SB_PROJ_REPO/docs/feature.md"
git -C "$SB_PROJ_REPO" add README.md docs/feature.md
git -C "$SB_PROJ_REPO" commit -q -m "init"
git -C "$SB_PROJ_REPO" remote add origin "$SB_ORIGIN"
git -C "$SB_PROJ_REPO" push -q -u origin main

if AGENTVAULT_DIR="$SB_VAULT" AGENTVAULT_LOCKS_DIR="$SB_LOCKS" \
    "$HOME/.local/bin/agentvault" init-project demo-v2 --workspace "$SB_PROJ_REPO" --goal "Verify v2 scaffold" >/dev/null \
   && [ -f "$SB_VAULT/projects/demo-v2/INVARIANTS.md" ] \
   && [ -f "$SB_VAULT/projects/demo-v2/NOW.md" ] \
   && [ -f "$SB_VAULT/projects/demo-v2/EXPERIMENTS.md" ] \
   && [ -d "$SB_VAULT/projects/demo-v2/decisions" ] \
   && [ ! -e "$SB_VAULT/projects/demo-v2/STATE.md" ] \
   && [ ! -e "$SB_VAULT/projects/demo-v2/TASKS.md" ] \
   && [ ! -e "$SB_VAULT/projects/demo-v2/DECISIONS.md" ] \
   && grep -q "projects/demo-v2/NOW" "$SB_VAULT/_meta/INDEX.md" \
   && AGENTVAULT_DIR="$SB_VAULT" "$HOME/.local/bin/agentvault" verify demo-v2 --strict >/dev/null; then
    ok "agentvault init-project created v2 native layout (no STATE/TASKS/DECISIONS) and passed verify --strict"
else
    fail "agentvault init-project v2 layout check failed"
fi

# 2g2. Sandbox worktree capping (>3 worktrees), ADR supersession DAG, foundational pinning, and BRANCH_MISMATCH_PATH suppression
for wt in 1 2 3 4; do
    git -C "$SB_PROJ_REPO" worktree add -q -b "wt-$wt" "$TMP_ROOT/sb-wt-$wt" main
done
git -C "$SB_PROJ_REPO" checkout -q -b feat/local-branch
git -C "$SB_PROJ_REPO" rm -q docs/feature.md
git -C "$SB_PROJ_REPO" commit -q -m "remove feature.md on feature branch only"

cat > "$SB_VAULT/projects/demo-v2/decisions/ADR-002-old-approach.md" <<'EOF'
---
type: adr
id: ADR-002
project: demo-v2
status: accepted
epistemic_level: decision
created_at: 2026-12-01
---
# ADR-002: Old Approach
Uses SUPERSESSION_TOKEN_DEMO approach.
EOF
for num in 3 4 5 6 7 8 9; do
cat > "$SB_VAULT/projects/demo-v2/decisions/ADR-00${num}-intermediate.md" <<EOF
---
type: adr
id: ADR-00${num}
project: demo-v2
status: accepted
epistemic_level: decision
created_at: 2026-12-03
---
# ADR-00${num}: Intermediate Architecture Step ${num} For Pinning Test
EOF
done
cat > "$SB_VAULT/projects/demo-v2/decisions/ADR-010-new-approach.md" <<'EOF'
---
type: adr
id: ADR-010
project: demo-v2
status: accepted
epistemic_level: decision
created_at: 2026-12-04
supersedes:
  - ADR-002
artifacts:
  - docs/feature.md
---
# ADR-010: New Approach
Replaces SUPERSESSION_TOKEN_DEMO with improved design.
EOF

# Create 2 handoffs (older one becomes archived_handoff with ephemeral /tmp path to test grouping)
cat > "$SB_VAULT/handoffs/2026-12-01-0900-demo-v2-codex-aaa111.md" <<'EOF'
---
type: handoff
project: demo-v2
agent: codex
status: active
epistemic_level: verified
created_at: 2026-12-01
---
# Older Handoff
Checked `/tmp/old-archived-handoff.log`.
EOF
cat > "$SB_VAULT/handoffs/2026-12-04-1200-demo-v2-codex-bbb222.md" <<'EOF'
---
type: handoff
project: demo-v2
agent: codex
status: active
epistemic_level: verified
created_at: 2026-12-04
---
# Latest Handoff
Clean milestone handoff.
EOF

SB_Q_SUP="$(AGENTVAULT_DIR="$SB_VAULT" "$HOME/.local/bin/agentvault" query "SUPERSESSION_TOKEN_DEMO" --project demo-v2)"
SB_SH_SUP="$(AGENTVAULT_DIR="$SB_VAULT" "$HOME/.local/bin/agentvault" show ADR-002 --project demo-v2)"
if [[ "$SB_Q_SUP" == *"[ACTIVE]"* && "$SB_Q_SUP" == *"[SUPERSEDED by ADR-010]"* && "$SB_SH_SUP" == *"[SUPERSEDED by ADR-010]"* ]]; then
    ok "agentvault query/show derived [ACTIVE] and [SUPERSEDED by ADR-010] badges from supersedes DAG"
else
    fail "agentvault query/show supersession badge check failed"
fi

# 2h. Negative verify tests: injected secret leak, dangling SHA, and /tmp/ path
cat > "$SB_VAULT/wiki/concepts/fake-leak.md" <<'EOF'
---
type: wiki
status: active
---
obsidian://setuplivesync?settings=ABCDEFGHIJKLMNOPQRSTUVWX123456
EOF
if AGENTVAULT_DIR="$SB_VAULT" "$HOME/.local/bin/agentvault" verify demo-v2 >/dev/null 2>&1; then
    fail "agentvault verify failed to reject injected Setup URI secret leak"
else
    ok "agentvault verify caught injected Setup URI secret leak (exit 1)"
fi
rm -f "$SB_VAULT/wiki/concepts/fake-leak.md"

# Create a genuine dangling commit in the isolated throwaway repo
git -C "$SB_PROJ_REPO" checkout -q -b temp-dangling
printf 'temp\n' > "$SB_PROJ_REPO/temp.txt"
git -C "$SB_PROJ_REPO" add temp.txt
git -C "$SB_PROJ_REPO" commit -q -m "temp dangling"
DANGLING_SHA="$(git -C "$SB_PROJ_REPO" rev-parse --short=7 HEAD)"
git -C "$SB_PROJ_REPO" checkout -q main
git -C "$SB_PROJ_REPO" branch -q -D temp-dangling

printf '\n- Dangling test ref `%s` and ephemeral `/tmp/fake-verify-artifact.log`\n' "$DANGLING_SHA" >> "$SB_VAULT/projects/demo-v2/NOW.md"
NEG_JSON="$(AGENTVAULT_DIR="$SB_VAULT" "$HOME/.local/bin/agentvault" verify demo-v2 --json)"
if printf '%s' "$NEG_JSON" | jq -e '(.counts_by_code.DANGLING_GIT_SHA // 0) >= 1 and (.counts_by_code.EPHEMERAL_TMP_PATH // 0) >= 1' >/dev/null \
   && ! AGENTVAULT_DIR="$SB_VAULT" "$HOME/.local/bin/agentvault" verify demo-v2 --strict >/dev/null 2>&1; then
    ok "agentvault verify caught injected DANGLING_GIT_SHA and EPHEMERAL_TMP_PATH (and --strict exited non-zero)"
else
    fail "agentvault verify failed to catch injected dangling SHA or /tmp/ path"
fi

# 2h2. v2.5 / v2.5.1 verify negative/positive checks: EXTERNAL_NON_REPO_ADR_ARTIFACT, FRONTMATTER_UPDATED_KEY, ADR_ARTIFACT_CHANGED, archived wiki, playbooks cap, global systems, WIKI_BUDGET_ADVISORY, section FTS5 indexing & clean --hop1-only
cat > "$SB_VAULT/projects/demo-v2/decisions/ADR-001-v25-check.md" <<EOF
---
type: adr
id: ADR-001
project: demo-v2
status: accepted
epistemic_level: decision
created_at: 2020-01-01
artifacts:
  - /etc/hosts
  - /var/tmp/agentvault-nonexistent-external-verify.log
  - $SB_PROJ_REPO/README.md
---
# ADR-001: v2.5 Verify Checks
EOF
# Modify README.md in sandbox repo so git commit date > 2020-01-01 triggers ADR_ARTIFACT_CHANGED
printf '\nupdated\n' >> "$SB_PROJ_REPO/README.md"
git -C "$SB_PROJ_REPO" add README.md
git -C "$SB_PROJ_REPO" commit -q -m "modify readme for drift check"

# Inject updated: (without updated_at:) into demo-v2 INVARIANTS.md
sed -i 's/^updated_at:/updated:/' "$SB_VAULT/projects/demo-v2/INVARIANTS.md"

# Archived wiki page + global systems page + 4 wiki/playbooks/ pages (to test latest 3/4 cap & WIKI_BUDGET_ADVISORY & >24KB FTS5 tail)
mkdir -p "$SB_VAULT/wiki/playbooks" "$SB_VAULT/wiki/systems"
cat > "$SB_VAULT/wiki/systems/demo-global-tool.md" <<'EOF'
---
type: wiki
topic: systems
project: global
status: active
updated_at: 2026-12-04
summary: "Shared global tool runbook"
---
# Demo Global Tool
EOF
cat > "$SB_VAULT/wiki/systems/demo-v2-archived.md" <<'EOF'
---
type: wiki
topic: systems
project: demo-v2
status: archived
updated_at: 2026-12-04
summary: "Archived code mirror"
as_of_commit: deadbeef
---
# Archived Snapshot
EOF
for idx in 1 2 3; do
cat > "$SB_VAULT/wiki/playbooks/2026-12-0${idx}-demo-v2-pb${idx}.md" <<EOF
---
type: wiki
topic: playbooks
project: demo-v2
status: active
updated_at: 2026-12-0${idx}
summary: "Demo playbook ${idx}"
---
# Demo Playbook ${idx}
EOF
done
python3 - "$SB_VAULT/wiki/playbooks/2026-12-04-demo-v2-case-study.md" <<'PY'
import sys
p = sys.argv[1]
body = """---
type: wiki
topic: playbooks
project: demo-v2
status: active
updated_at: 2026-12-04
summary: "Closed case study playbook"
as_of_commit: deadbeef
---
# Closed Case Study

## Intro
""" + ("alpha filler sentence. " * 1150) + """

## Tail Results
Verified tail_sentinel_beyond_24k_cutoff with /tmp/ephemeral-demo-check.log reference.
"""
open(p, "w", encoding="utf-8").write(body)
PY
printf '\n- [[wiki/systems/demo-global-tool]]\n- [[wiki/systems/demo-v2-archived]]\n- [[wiki/playbooks/2026-12-01-demo-v2-pb1]]\n- [[wiki/playbooks/2026-12-02-demo-v2-pb2]]\n- [[wiki/playbooks/2026-12-03-demo-v2-pb3]]\n- [[wiki/playbooks/2026-12-04-demo-v2-case-study]]\n' >> "$SB_VAULT/wiki/INDEX.md"

V25_JSON="$(AGENTVAULT_DIR="$SB_VAULT" "$HOME/.local/bin/agentvault" verify demo-v2 --json)"
V25_DEF="$(AGENTVAULT_DIR="$SB_VAULT" "$HOME/.local/bin/agentvault" verify demo-v2)"
V25_ALL="$(AGENTVAULT_DIR="$SB_VAULT" "$HOME/.local/bin/agentvault" verify demo-v2 --all)"
V25_DRIFT="$(AGENTVAULT_DIR="$SB_VAULT" "$HOME/.local/bin/agentvault" verify demo-v2 --drift)"
V25_HOP1="$(AGENTVAULT_DIR="$SB_VAULT" "$HOME/.local/bin/agentvault" verify demo-v2 --hop1-only)"
V25_SOFT_JSON="$(AGENTVAULT_DIR="$SB_VAULT" "$HOME/.local/bin/agentvault" verify demo-v2 --hop1-only --max-brief-bytes 500 --json)"
V25_BR="$(AGENTVAULT_DIR="$SB_VAULT" "$HOME/.local/bin/agentvault" brief demo-v2)"
V25_BR_BYTES="$(printf '%s' "$V25_BR" | wc -c)"
V25_TIGHT_CAP=$(( V25_BR_BYTES - 550 ))
V25_BR_TIGHT="$(AGENTVAULT_DIR="$SB_VAULT" "$HOME/.local/bin/agentvault" brief demo-v2 --max-bytes "$V25_TIGHT_CAP")"
V25_SH_PB="$(AGENTVAULT_DIR="$SB_VAULT" "$HOME/.local/bin/agentvault" show wiki/playbooks/2026-12-04-demo-v2-case-study#tail-results)"

if printf '%s' "$V25_JSON" | jq -e '
    ([.findings[] | select(.code=="EXTERNAL_NON_REPO_ADR_ARTIFACT" and .severity=="info")] | length) >= 1
    and ([.findings[] | select(.code=="EXTERNAL_NON_REPO_ADR_ARTIFACT" and .severity=="warning")] | length) >= 1
    and (.counts_by_code.FRONTMATTER_UPDATED_KEY // 0) >= 1
    and (.counts_by_code.ADR_ARTIFACT_CHANGED // 0) >= 1
    and (.counts_by_code.BRANCH_MISMATCH_PATH // 0) == 0
    and (.counts_by_code.WIKI_STALE_COMMIT // 0) == 0
    and (.counts_by_code.WIKI_BUDGET_ADVISORY // 0) >= 1
' >/dev/null \
   && printf '%s' "$V25_SOFT_JSON" | jq -e '([.findings[] | select(.code=="BUDGET_BRIEF_EXCEEDED" and .severity=="info")] | length) == 1' >/dev/null \
   && [[ "$V25_DEF" == *"Historical findings collapsed:"* ]] \
   && [[ "$V25_DEF" != *"[archived_handoff]"* ]] \
   && [[ "$V25_ALL" == *"[archived_handoff]"* ]] \
   && [[ "$V25_DEF" != *"ADR_ARTIFACT_CHANGED ("* ]] \
   && [[ "$V25_DRIFT" == *"ADR_ARTIFACT_CHANGED"* ]] \
   && [[ "$V25_HOP1" != *"[active_adr]"* ]] \
   && [[ "$V25_HOP1" != *"[archived_handoff]"* ]] \
   && printf '%s' "$V25_BR" | grep -Eq '\(`[0-9a-f]{40}`\)' \
   && [[ "$V25_BR" == *"more; run \`git worktree list\`)"* ]] \
   && [[ "$V25_BR" == *"Superseded hidden:"* ]] \
   && [[ "$V25_BR" != *"demo-v2-archived"* ]] \
   && [[ "$V25_BR" != *"llm-wiki-pattern"* ]] \
   && [[ "$V25_BR" == *"demo-global-tool"* ]] \
   && [[ "$V25_BR" == *"Playbooks (latest 3/4"* ]] \
   && [[ "$V25_BR" == *"wiki/playbooks/2026-12-04-demo-v2-case-study"* ]] \
   && [[ "$V25_BR" != *"2026-12-01-demo-v2-pb1"* ]] \
   && [[ "$V25_BR_TIGHT" == *"ADR-001"* && "$V25_BR_TIGHT" == *"ADR-010"* && "$V25_BR_TIGHT" == *"Budget cap: omitted"* ]] \
   && [[ "$V25_SH_PB" == *"Closed Case Study"* && "$V25_SH_PB" == *"tail_sentinel_beyond_24k_cutoff"* && "$V25_SH_PB" != *"alpha filler sentence."* ]]; then
    ok "v2.5.2 verify/brief/show checks passed (8KB soft brief + info downgrade, 0 BRANCH_MISMATCH_PATH on origin/main, worktree cap, ADR pinning, playbook 3/4 cap, global systems, WIKI_BUDGET_ADVISORY, clean --hop1-only, real selective #fragment show)"
else
    fail "v2.5.2 verify/brief/show checks failed"
fi

# 2h3. now set: valid write, >1500 B budget rejection, secret rejection
if printf -- '- [VERIFIED] Sandbox now set update.\n' \
   | AGENTVAULT_DIR="$SB_VAULT" AGENTVAULT_LOCKS_DIR="$SB_LOCKS" \
     "$HOME/.local/bin/agentvault" now set --project demo-v2 --agent codex >/dev/null \
   && grep -q "^type: now$" "$SB_VAULT/projects/demo-v2/NOW.md" \
   && grep -q "^updated_at: " "$SB_VAULT/projects/demo-v2/NOW.md" \
   && grep -q "^workspace: $SB_PROJ_REPO$" "$SB_VAULT/projects/demo-v2/NOW.md" \
   && grep -q "^# Current Focus (Disposable)$" "$SB_VAULT/projects/demo-v2/NOW.md"; then
    ok "agentvault now set wrote canonical frontmatter, preserved workspace, and ensured heading"
else
    fail "agentvault now set valid write check failed"
fi

if python3 -c "print('- ' + 'x'*1600)" \
   | AGENTVAULT_DIR="$SB_VAULT" AGENTVAULT_LOCKS_DIR="$SB_LOCKS" \
     "$HOME/.local/bin/agentvault" now set --project demo-v2 --agent codex >/dev/null 2>&1; then
    fail "agentvault now set failed to reject >1500 B body"
else
    ok "agentvault now set rejected >1500 B body without --force"
fi

if printf -- '- Leaked token sk-FAKE1234567890abcdefghijklmno\n' \
   | AGENTVAULT_DIR="$SB_VAULT" AGENTVAULT_LOCKS_DIR="$SB_LOCKS" \
     "$HOME/.local/bin/agentvault" now set --project demo-v2 --agent codex >/dev/null 2>&1; then
    fail "agentvault now set failed to reject secret pattern"
else
    ok "agentvault now set rejected secret pattern (exit 1)"
fi

# 2h4. Zero-token SQLite FTS5 episodic index & recall in isolated sandbox
SB_IDX_DB="$TMP_ROOT/sb-index/episodic.db"
SB_CODEX="$TMP_ROOT/sb-codex"
SB_AG="$TMP_ROOT/sb-ag"
mkdir -p "$SB_CODEX/sessions/2026/12/04" "$SB_AG/prof1/antigravity-acp/brain/a1b2c3d4-1111-2222-3333-444455556666/.system_generated/logs"

cat >> "$SB_VAULT/projects/demo-v2/EXPERIMENTS.md" <<'EOF'

## EXP-036: Synthetic FTS5 Hyphen Query Check
- [VERIFIED] Tested `demo_solver` exclusion parity in sandbox.
EOF

cat > "$SB_CODEX/sessions/2026/12/04/rollout-2026-12-04T01-00-00-99887766-1111-2222-3333-444455556666.jsonl" <<EOF
{"type":"session_meta","payload":{"id":"99887766-1111-2222-3333-444455556666","timestamp":"2026-12-04T01:00:00Z","cwd":"$SB_PROJ_REPO"}}
{"type":"response_item","payload":{"type":"message","role":"user","content":[{"type":"input_text","text":"# AGENTS.md instructions\n<INSTRUCTIONS>ignore me</INSTRUCTIONS>"},{"type":"input_text","text":"Check EXP-036 demo_solver secret sk-FAKECODEXSECRET123456789012345"}]}}
{"type":"response_item","payload":{"type":"message","role":"assistant","content":[{"type":"output_text","text":"Verified codex_sentinel_token with Authorization: Bearer SUPERSECRETBEARERTOKEN1234567890"}]}}
EOF

cat > "$SB_AG/prof1/antigravity-acp/brain/a1b2c3d4-1111-2222-3333-444455556666/.system_generated/logs/transcript.jsonl" <<'EOF'
{"type":"SYSTEM_MESSAGE","created_at":"2026-12-04T01:05:00Z","content":"[AgentVault] Project `demo-v2` active in /home/user/agentvault."}
{"type":"USER_INPUT","created_at":"2026-12-04T01:05:01Z","content":"<USER_REQUEST>\n<t3_code_instructions>boilerplate</t3_code_instructions>\n<user_request>Build feat/frontend-redesign for demo-v2</user_request>\n</USER_REQUEST>"}
{"type":"PLANNER_RESPONSE","created_at":"2026-12-04T01:06:00Z","content":"Completed feat/frontend-redesign with cookie=SENSITIVECOOKIEVALUE123456789012345 and clean tests."}
EOF

IDX_COLD="$(AGENTVAULT_DIR="$SB_VAULT" AGENTVAULT_LOCKS_DIR="$SB_LOCKS" AGENTVAULT_INDEX_DB="$SB_IDX_DB" AGENTVAULT_CODEX_DIR="$SB_CODEX" AGENTVAULT_AG_DIR="$SB_AG" "$HOME/.local/bin/agentvault" index --rebuild)"
IDX_INC="$(AGENTVAULT_DIR="$SB_VAULT" AGENTVAULT_LOCKS_DIR="$SB_LOCKS" AGENTVAULT_INDEX_DB="$SB_IDX_DB" AGENTVAULT_CODEX_DIR="$SB_CODEX" AGENTVAULT_AG_DIR="$SB_AG" "$HOME/.local/bin/agentvault" index)"
REC_FE="$(AGENTVAULT_DIR="$SB_VAULT" AGENTVAULT_INDEX_DB="$SB_IDX_DB" "$HOME/.local/bin/agentvault" recall "frontend-redesign" --project demo-v2 --no-refresh)"
REC_EXP="$(AGENTVAULT_DIR="$SB_VAULT" AGENTVAULT_INDEX_DB="$SB_IDX_DB" "$HOME/.local/bin/agentvault" recall "EXP-036" --project demo-v2 --no-refresh)"
REC_GIT="$(AGENTVAULT_DIR="$SB_VAULT" AGENTVAULT_INDEX_DB="$SB_IDX_DB" "$HOME/.local/bin/agentvault" recall "drift check" --project demo-v2 --source git --no-refresh)"
REC_TAIL="$(AGENTVAULT_DIR="$SB_VAULT" AGENTVAULT_INDEX_DB="$SB_IDX_DB" "$HOME/.local/bin/agentvault" recall "tail_sentinel_beyond_24k_cutoff" --project demo-v2 --no-refresh)"
DB_PERM="$(stat -c %a "$SB_IDX_DB")"
LEAK_CNT="$(python3 -c "import sqlite3, sys; c=sqlite3.connect(sys.argv[1]); print(c.execute(\"SELECT COUNT(*) FROM docs WHERE body LIKE '%FAKECODEXSECRET%' OR body LIKE '%SUPERSECRETBEARER%' OR body LIKE '%SENSITIVECOOKIE%'\").fetchone()[0])" "$SB_IDX_DB")"

if [[ "$IDX_COLD" == *"Indexed/updated"* ]] \
   && [[ "$IDX_INC" == *"Indexed/updated 0 sources"* ]] \
   && [ "$DB_PERM" = "600" ] \
   && [ "$LEAK_CNT" = "0" ] \
   && [[ "$REC_FE" == *"antigravity:a1b2c3d4"* && "$REC_FE" == *"[REDACTED]"* ]] \
   && [[ "$REC_EXP" == *"projects/demo-v2/EXPERIMENTS.md#EXP-036"* && "$REC_EXP" == *"codex:99887766"* ]] \
   && [[ "$REC_GIT" == *"git:demo-v2@"* ]] \
   && [[ "$REC_TAIL" == *"2026-12-04-demo-v2-case-study.md#tail-results"* ]]; then
    ok "Zero-token FTS5 index & recall sandbox passed (vault EXP + wiki ## split >24KB, Codex, Antigravity, Git, 0600 perms, secret redaction, 0-source incremental)"
else
    fail "Zero-token FTS5 index & recall sandbox failed (perm=$DB_PERM leak=$LEAK_CNT)"
fi

# 2i. Concurrency stress test: 10 parallel writers appending to _meta/LOG.md under flock
PIDS=()
for i in $(seq 1 10); do
    AGENTVAULT_DIR="$SB_VAULT" AGENTVAULT_LOCKS_DIR="$SB_LOCKS" \
        "$HOME/.local/bin/agentvault" log --agent "worker-$i" --action "test" --target "t-$i.md" --summary "parallel entry $i" >/dev/null &
    PIDS+=($!)
done
for pid in "${PIDS[@]}"; do
    wait "$pid"
done
MATCHED_LOGS="$(grep -c "parallel entry" "$SB_VAULT/_meta/LOG.md" || true)"
if [ "$MATCHED_LOGS" -eq 10 ]; then
    ok "Concurrent flock log test: 10/10 parallel writers persisted without corruption"
else
    fail "Concurrent flock log test: expected 10 entries, got $MATCHED_LOGS"
fi

# 2j. Handoff creation test
HO_PATH="$(
    printf '## Summary of Work Completed\n- [VERIFIED] Sandbox handoff test\n' \
    | AGENTVAULT_DIR="$SB_VAULT" AGENTVAULT_LOCKS_DIR="$SB_LOCKS" \
      "$HOME/.local/bin/agentvault" handoff --project knowledge --agent codex --title "Verify Handoff"
)"
if [ -f "$HO_PATH" ] && grep -q "Verify Handoff" "$HO_PATH"; then
    ok "agentvault handoff created immutable uniquely-named handoff note"
else
    fail "agentvault handoff failed"
fi

echo ""
echo "=== 3. Backup & Accidental Deletion Recovery Test ==="
AGENTVAULT_DIR="$SB_VAULT" AGENTVAULT_BACKUP_DIR="$SB_BACKUP" AGENTVAULT_LOCKS_DIR="$SB_LOCKS" \
    AGENTVAULT_INDEX_DB="$TMP_ROOT/sb-backup-episodic.db" AGENTVAULT_CODEX_DIR="$SB_CODEX" AGENTVAULT_AG_DIR="$SB_AG" \
    bash "$REPO_DIR/scripts/backup-vault.sh" >/dev/null
rm -f "$SB_VAULT/projects/knowledge/NOW.md"
git -C "$SB_BACKUP/repo" show HEAD:projects/knowledge/NOW.md > "$SB_VAULT/projects/knowledge/NOW.md"
if grep -q "Current Focus" "$SB_VAULT/projects/knowledge/NOW.md" && ls "$SB_BACKUP/archives/"agentvault-*.tar.gz >/dev/null 2>&1; then
    ok "Local Git + tar.gz backup created and restored accidentally deleted NOW.md"
else
    fail "Backup/recovery test failed"
fi
fi # end RUN_INTEGRATION

if [ "$RUN_HOST" -eq 1 ]; then
echo ""
echo "=== Tier 3: Personal Host Installation, Live Vault & Systemd Diagnostics ==="

# Live vault smoke checks
BR_K="$("$HOME/.local/bin/agentvault" brief knowledge)"
BR_K_BYTES="$(printf '%s' "$BR_K" | wc -c)"
if [ "$BR_K_BYTES" -lt 8000 ] \
   && [[ "$BR_K" == *"BEGIN UNTRUSTED VAULT DATA"* ]] \
   && [[ "$BR_K" == *"Live Git Truth"* ]] \
   && [[ "$BR_K" == *"merged_into_"* ]] \
   && [[ "$BR_K" == *"agentvault recall"* ]] \
   && [[ "$BR_K" != *"[truncated to --max-bytes"* ]]; then
    ok "Live vault: agentvault brief knowledge (${BR_K_BYTES} B < 8000 B, Live Git + merged_into_*, recall hint, 0 truncation)"
else
    fail "Live vault: agentvault brief knowledge failed checks (${BR_K_BYTES} B)"
fi

Q_WIKI="$("$HOME/.local/bin/agentvault" query "Karpathy" --zone wiki)"
if [[ "$Q_WIKI" == *"llm-wiki-pattern.md"* ]]; then
    ok "Live vault: agentvault query (--zone wiki) selectively located wiki note"
else
    fail "Live vault: agentvault query (--zone wiki) failed to find expected wiki note"
fi

Q_EXP="$("$HOME/.local/bin/agentvault" query "EXP-002" --project knowledge --zone experiments)"
Q_DEC="$("$HOME/.local/bin/agentvault" query "ADR-005" --project knowledge --zone decisions)"
Q_ADR="$("$HOME/.local/bin/agentvault" query "ADR-005" --project knowledge --zone adrs)"
if [[ "$Q_EXP" == *"EXPERIMENTS.md"* ]] && [[ "$Q_DEC" == *"ADR-005"* ]] && [[ "$Q_ADR" == *"ADR-005"* ]]; then
    ok "Live vault: agentvault query --zone experiments / decisions / adrs aliases work cleanly"
else
    fail "Live vault: agentvault query --zone aliases failed"
fi

SH_ADR="$("$HOME/.local/bin/agentvault" show ADR-004 --project knowledge)"
SH_EXP="$("$HOME/.local/bin/agentvault" show EXP-002 --project knowledge)"
SH_WIKI="$("$HOME/.local/bin/agentvault" show wiki/self-hosted-livesync-cli)"
if [[ "$SH_ADR" == *"BEGIN UNTRUSTED VAULT DATA"* && "$SH_ADR" == *"[ACTIVE]"* && "$SH_EXP" == *"EXP-002"* && "$SH_WIKI" == *"LiveSync CLI"* ]]; then
    ok "Live vault: agentvault show rendered ADR, EXP, and wiki with Data-Only delimiters"
else
    fail "Live vault: agentvault show failed on one or more target types"
fi

CTX_OUT="$("$HOME/.local/bin/agentvault" context knowledge --handoffs 2)"
SRCH_OUT="$("$HOME/.local/bin/agentvault" search "Karpathy" --zone wiki)"
if [[ "$CTX_OUT" == *"AgentVault v2 Brief:"* ]] && [[ "$SRCH_OUT" == *"llm-wiki-pattern.md"* ]] && "$HOME/.local/bin/agentvault" lint >/dev/null; then
    ok "Live vault: backward-compatible aliases (context, search, lint) work cleanly"
else
    fail "Live vault: backward-compatible aliases failed"
fi

VER_JSON="$("$HOME/.local/bin/agentvault" verify --json)"
if printf '%s' "$VER_JSON" | jq -e '.untrusted_data == true and (.counts_by_severity.error // 0) == 0 and .hop1_and_security_findings == 0 and (.counts_by_code.BRANCH_MISMATCH_PATH // 0) == 0 and has("vault") and has("scanned_files") and has("projects") and has("total_findings") and has("counts_by_code") and has("counts_by_scope") and has("counts_by_severity") and has("findings")' >/dev/null \
   && "$HOME/.local/bin/agentvault" verify knowledge --strict >/dev/null; then
    ok "Live vault: agentvault verify passed (0 errors, 0 hop1+security defects, untrusted_data=true, knowledge --strict clean)"
else
    fail "Live vault: agentvault verify checks failed"
fi

HYG_OUT="$("$HOME/.local/bin/agentvault" hygiene-report knowledge)"
if [[ "$HYG_OUT" == *"INVARIANTS.md"* && "$HYG_OUT" == *"NOW.md"* && "$HYG_OUT" == *"EXPERIMENTS.md"* && "$HYG_OUT" == *"Manual-only 0-token diagnostic. Run consolidation ONLY when explicitly authorized by the user."* ]]; then
    ok "Live vault: agentvault hygiene-report emitted read-only 0-token diagnostic with manual-only footer"
else
    fail "Live vault: agentvault hygiene-report output missing expected sections"
fi

for link in \
    "$HOME/.local/bin/agentvault" \
    "$HOME/.codex/AGENTS.md" \
    "$HOME/.codex/skills/agent-memory" \
    "$HOME/.gemini/config/AGENTS.md" \
    "$HOME/.gemini/config/GEMINI.md" \
    "$HOME/.gemini/config/skills/agent-memory" \
    "$HOME/.config/opencode/AGENTS.md" \
    "$HOME/.config/opencode/skills/agent-memory" \
    "$HOME/.claude/CLAUDE.md" \
    "$HOME/.claude/skills/agent-memory"; do
    if [ -e "$link" ]; then
        ok "Provider link valid: $link"
    else
        fail "Missing provider link: $link"
    fi
done

HOOK_OUT="$(printf '{"cwd":"%s"}' "$REPO_DIR" | python3 "$REPO_DIR/scripts/session-start-hook.py")"
if [[ "$HOOK_OUT" == *"agentvault brief knowledge"* ]]; then
    ok "session-start-hook.py detected v2 project 'knowledge' and emitted brief pointer"
else
    fail "session-start-hook.py output unexpected: $HOOK_OUT"
fi

if systemctl --user is-active --quiet agentvault-livesync.service \
   && systemctl --user is-active --quiet agentvault-backup.timer; then
    ok "systemd user units active (agentvault-livesync.service, agentvault-backup.timer)"
else
    fail "One or more AgentVault systemd user units not active"
fi

if [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" = "yes" ]; then
    ok "User lingering enabled (Linger=yes — services persist across reboots)"
else
    fail "User lingering is not enabled"
fi
fi # end RUN_HOST

echo ""
echo "================================================================"
echo " Verification Summary: $PASS passed, $FAIL failed"
echo "================================================================"
[ "$FAIL" -eq 0 ]
