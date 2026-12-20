# Operations, Maintenance, Backups & Recovery (AgentVault v2.6.1)

## v2.6 quick reference

Read human output one page at a time. Defaults in UTF-8 bytes are 8,000 for `brief`, 5,000 for `query` and `recall` and 6,000 for `show`. Keep the arguments and input stable between pages. Use `--max-bytes` to change human output size, `--page N` for continuation, `--full` for the entire selected output and `--limit` to control complete JSON results. Use `--outline` on Markdown to find anchors.

```bash
agentvault recall "migration" --project my-project --include-archived
agentvault recall "migration" --project my-project --exclude-session "$session_id"
agentvault show projects/my-project/NOW.md
agentvault now set --project my-project --agent codex --dry-run < focus.md
agentvault now set --project my-project --agent codex --if-match "$revision" --verify < focus.md
agentvault index --stats --json
agentvault status
```

Copy the revision from `show`. Exit 4 signals a stale revision. Re-read before retrying. Exit 3 on ambiguous episodic references requires a fresh, scoped lookup. A failed post-write verification reports that the replacement already happened. Use `&&` between dependent commands. Use `--rebuild` after changing extraction caps to resample existing content.

A backup can succeed while indexing fails. Check the independent refresh message, last index success and local service state. Remote replication remains unverified by these checks.

## 1. Daily Workflow (Agents & Operator)

### 3-Hop Retrieval
- **Hop 1 — Orientation & Live Git Truth (`<= 8 KB` budget):**
  ```bash
  agentvault brief [slug]                # backward-compatible alias: agentvault context [slug]
  agentvault brief [slug] --all-decisions
  ```
- **Hop 2 — Local FTS5 Recall (preferred) or Zone-Scoped `ripgrep`:**
  ```bash
  agentvault recall "free-text query" --project my-project
  agentvault recall "free-text query" --project my-project --strict-project
  agentvault recall "migration" --source vault --limit 5
  agentvault query "EXP-012" --project my-project --zone experiments
  agentvault query "ADR-005" --project knowledge --zone decisions
  ```
- **Hop 3 — Selective Read (real `#section` extraction + episodic expansion, wrapped in untrusted-data delimiters):**
  ```bash
  agentvault show ADR-005 --project knowledge
  agentvault show EXP-003 --project knowledge
  agentvault show wiki/systems/self-hosted-livesync-cli
  agentvault show wiki/playbooks/2026-12-01-my-project-release-audit#results
  agentvault show handoff/a1b2c3 --project my-project
  agentvault show codex:a1b2c3d4#c2 --project my-project
  ```

### Operational Writes
- **Atomically replace `NOW.md` (`<= 1,500 B`, enforces frontmatter and rejects secret patterns):**
  ```bash
  cat <<'EOF' | agentvault now set --verify --project knowledge --agent codex
  - [VERIFIED] Current verified milestone state.
  - **Next:** Concrete next step.
  EOF
  # Or from a file: agentvault now set --verify --project knowledge --agent codex --file /path/to/now.md
  ```
- **Record a milestone handoff (1 per milestone/transfer; intermediate sessions are covered by `recall`):**
  ```bash
  cat <<'EOF' | agentvault handoff --project knowledge --agent codex --title "Milestone summary"
  ## Summary of Work Completed
  - [VERIFIED] Summary and verification results.

  ## Unfinished Work & Exact Next Steps
  1. Concrete next action.
  EOF
  ```
- **Onboard a new project (native v2.5 layout):**
  ```bash
  agentvault init-project my-project --workspace /abs/path/to/repo --goal "Primary project goal"
  ```
  Creates `INVARIANTS.md`, `NOW.md`, `EXPERIMENTS.md`, and `decisions/`. Add `.agents/memory.json` (`{"project": "my-project", "vault": "~/agentvault"}`) in the repo root (gitignored if you prefer not to commit local paths) for automatic project detection in the `SessionStart` hook.

### On-Demand Wiki Documentation
When the operator says *"document in wiki"* (or *"documenta en wiki"*) before closing a thread, the agent loads `agent-memory/SKILL.md` and follows the **Wiki Authoring Protocol** (`config/agents/skills/agent-memory/SKILL.md`):
1. Routes to `wiki/systems/<tool>.md` (`<= 5 KB`, `project: global` if cross-project) or a closed `wiki/playbooks/YYYY-MM-DD-<project>-<slug>.md` (`5–10 KB` target, `<= 14 KB` cap); keeps open WIP in `now set` + `handoff` (or `status: draft` only on explicit confirmation).
2. Updates `~/agentvault/wiki/INDEX.md`.
3. Runs `agentvault index` and `agentvault verify <project>`, resolving any `WIKI_BUDGET_ADVISORY`, `EPHEMERAL_TMP_PATH`, or `ORPHAN_WIKI` findings.

### Verification, Episodic Indexing & Hygiene Diagnostics
```bash
agentvault verify [project] --hop1-only         # Clean & fast: hop1_surface + manual_index + security
agentvault verify [project]                     # Actionable audit + wiki guardrails (collapses history & ADR info)
agentvault verify [project] --drift             # Expands git-aware ADR drift (ADR_ARTIFACT_CHANGED)
agentvault verify [project] --all               # Expands all historical scopes
agentvault verify knowledge --strict --json     # Full backward-compatible JSON output
agentvault hygiene-report [project]             # Read-only 0-token diagnostic (never consolidates automatically)
agentvault index [--rebuild]                    # Incremental refresh (or full rebuild) of episodic.db
agentvault status
```

---

## 2. Backups & Accidental Deletion Recovery

`agentvault-backup.timer` runs `scripts/backup-vault.sh` every 2 hours and stores backups **outside the synced vault**, under `~/.local/share/agentvault-backups/` (`chmod 700`):

1. **Local Git repository (`repo/`):** complete file-by-file commit history with UTC timestamps.
2. **Daily archives (`archives/agentvault-YYYY-MM-DD.tar.gz`):** automatic 14-day retention.
3. **Episodic index refresh:** runs `agentvault index --quiet` after each snapshot to keep `episodic.db` up to date.

### Restore a deleted or corrupted file from local Git backup

```bash
# Inspect file history
git -C ~/.local/share/agentvault-backups/repo log --oneline -n 10 -- projects/knowledge/NOW.md

# Restore the latest good version
git -C ~/.local/share/agentvault-backups/repo show HEAD:projects/knowledge/NOW.md > ~/agentvault/projects/knowledge/NOW.md
```

`agentvault-livesync.service` automatically detects the restored file via `chokidar` and syncs it back to CouchDB.

### Restore an earlier revision from PouchDB / CouchDB (LiveSync)

> **Single-writer rule:** always stop `agentvault-livesync.service` before running direct `livesync-cli` commands against `~/.local/share/agentvault-livesync`.

```bash
systemctl --user stop agentvault-livesync.service
livesync-cli ~/.local/share/agentvault-livesync --settings ~/.local/share/agentvault-livesync/settings.json info projects/knowledge/NOW.md
livesync-cli ~/.local/share/agentvault-livesync --settings ~/.local/share/agentvault-livesync/settings.json pull-rev projects/knowledge/NOW.md /tmp/now-old.md <REV>
systemctl --user start agentvault-livesync.service
```

---

## 3. Detecting & Resolving LiveSync Conflicts

```bash
systemctl --user stop agentvault-livesync.service
agentvault conflicts
# If a note shows '*', inspect its conflicting revisions:
livesync-cli ~/.local/share/agentvault-livesync --settings ~/.local/share/agentvault-livesync/settings.json info <path/to/note.md>
livesync-cli ~/.local/share/agentvault-livesync --settings ~/.local/share/agentvault-livesync/settings.json cat-rev <path/to/note.md> <REV>
# Pick or merge the winning revision and resolve:
livesync-cli ~/.local/share/agentvault-livesync --settings ~/.local/share/agentvault-livesync/settings.json resolve <path/to/note.md> <WINNING_REV>
systemctl --user start agentvault-livesync.service
```

---

## 4. Service Maintenance, Testing & Config Versioning

- **Run the reproducible verification suite (isolated sandbox):**
  ```bash
  bash scripts/verify-system.sh
  ```
- **Follow LiveSync daemon logs:** `journalctl --user -u agentvault-livesync.service -f`
- **Restart after editing `~/agentvault/.livesync/ignore`:** `systemctl --user restart agentvault-livesync.service`
- **Re-wire multi-agent symlinks:**
  ```bash
  bash scripts/install-agent-integrations.sh
  ```
- **Version control for `~/.agents/` and `systemd` units:** keep portable templates in `config/` and customize host-specific paths locally in `~/.agents/` and `~/.config/systemd/user/`.
- **Upgrade Self-hosted LiveSync CLI:** stop `agentvault-livesync.service`, run `agentvault backup`, pull & rebuild in `~/.local/src/obsidian-livesync`, verify `~/.local/bin/livesync-cli --help`, and restart the service.
