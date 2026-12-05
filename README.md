<img src="assets/icon.svg" width="64" height="64" alt="">

# AgentVault (`v2.5.1`) — Persistent Multi-Agent Memory

A persistent, shared, end-to-end encrypted (E2EE), provider-agnostic memory system for AI coding agents (**Codex**, **Google Antigravity** via T3 Code, and ready for **OpenCode** and **Claude Code**).

AgentVault combines a **4-zone Markdown vault** synced to **Obsidian** (via Self-hosted LiveSync + CouchDB), **live-computed Git truth**, a **zero-token local SQLite FTS5 episodic index**, and an **on-demand wiki authoring protocol** — implemented in pure Python 3 stdlib with zero background LLMs, zero vector databases, and zero external Python packages.

---

## Why AgentVault?

Most agent memory setups fail in two predictable ways:
1. **Context bloat & drift:** prose `STATE.md` / `DECISIONS.md` files grow unbounded, contradict `git status`, and burn thousands of tokens on every session start.
2. **Write-only wikis & lost sessions:** agents rarely maintain live code-mirror wikis, while interrupted or un-handed-off sessions disappear into raw transcript logs.

AgentVault solves both structurally (validated across 89+ real production sessions from `v1` → `v2.5.1`):
- **Hop 1 (`agentvault brief`, `<= 8 KB`):** replaces manual status files with a materialized view combining live Git state (`GIT_OPTIONAL_LOCKS=0`), enduring rules (`INVARIANTS.md <= 3 KB`), a disposable focus card (`NOW.md <= 1.5 KB`), auto-derived active ADRs, and a compact reference map.
- **Hop 2 (`agentvault recall` / `query`, 0 LLM tokens):** local SQLite FTS5 BM25 search over the vault (splitting `EXPERIMENTS.md` and long `wiki/` pages by `##` headings), Codex/Antigravity transcripts, and Git history — recovering unrecorded sessions instantaneously at zero token cost.
- **Hop 3 (`agentvault show`):** targeted read of a single `ADR-NNN`, `EXP-NNN`, `wiki/<slug>[#section]`, or `handoff/<id>`, wrapped in explicit untrusted-data delimiters.

---

## Architecture at a Glance

```text
  AI Agents (Codex / Antigravity / OpenCode / Claude Code)
       │  canonical symlinks (~/.agents/{AGENTS.md, hooks.json, skills/agent-memory})
       ▼
  CLI `agentvault` (Python 3 stdlib, no daemons, no local LLMs)
       ├── Hop 1: `brief [project]` (<= 8 KB soft budget)
       │     ├── Live Git Truth (branch, 40-char SHAs, merged_into_*, <= 3 worktrees)
       │     ├── INVARIANTS.md (<= 3 KB) + NOW.md (<= 1.5 KB)
       │     ├── Auto-derived active ADRs (`supersedes:` DAG hides superseded ones)
       │     └── Reference map (`wiki/` guides + latest 3 playbooks + 3 EXPs + handoff)
       ├── Hop 2: `recall "<q>"` (SQLite FTS5 BM25, 0 tokens) / `query "<q>"` (ripgrep)
       └── Hop 3: `show <ADR|EXP|wiki/<slug>[#sec]|handoff/<id>>` (Data-Only delimited)
       │
       ├──► Markdown Vault (~/agentvault) ──► LiveSync CLI (systemd) ──► CouchDB (E2EE) ──► Obsidian
       ├──► Episodic Index (~/.local/share/agentvault-index/episodic.db, 0600, NOT synced)
       │     └── Indexes: Vault (EXPs & wiki >8 KB split by `##`), Codex/AG transcripts, latest 200 Git commits
       └──► Local Backups (~/.local/share/agentvault-backups/, Git history + 14-day tar.gz, every 2h)
```

---

## Core Design Principles

1. **3-Hop Progressive Disclosure:** agents never load the entire vault. They orient via `brief`, search via `recall` (preferred) or `query`, and read exact records via `show`.
2. **Strict Data Ownership:**
   - **Volatile Git state:** computed live by `brief`, never written in prose.
   - **Enduring rules vs. disposable focus:** `INVARIANTS.md` (`<= 3 KB`, non-chronological) is separated from `NOW.md` (`<= 1.5 KB`, atomically replaced via `agentvault now set`).
   - **Auto-derived indexes:** no manual `STATE.md`, `TASKS.md`, or `DECISIONS.md`; active ADRs derive from frontmatter `supersedes:` chains.
3. **On-Demand Wiki Authoring (No Live Code Mirrors):** when the operator says *"document in wiki"* (or *"documenta en wiki"*), the agent loads `agent-memory/SKILL.md` on demand (0 token overhead on routine turns) and routes cleanly to:
   - `wiki/systems/<tool>.md` (`<= 5 KB`, `project: global` if cross-project) for reusable tool/environment runbooks.
   - `wiki/playbooks/YYYY-MM-DD-<project>-<slug>.md` (`5–10 KB` target, `<= 14 KB` cap) for **closed** campaign/milestone case studies (work-in-progress stays in `NOW.md` + `handoff`, or `status: draft` only if explicitly requested).
4. **Zero Unsolicited Consolidation ("Dreaming"):** `agentvault hygiene-report` is a deterministic, read-only, 0-token diagnostic — never auto-consolidates memory under fixed API/subscription quotas without explicit human approval.
5. **Data-Only Prompt-Injection Boundary:** every retrieval command wraps output in untrusted-data delimiters; credentials, LiveSync `settings.json` (`0600`), and `episodic.db` (`0600`) live strictly outside the synced vault.

---

## Component & Path Map (Reference Linux Deployment)

| Component | Path | Synced to CouchDB | Purpose |
| :--- | :--- | :---: | :--- |
| **Obsidian Vault** | `~/agentvault` | Yes (E2EE) | Shared Markdown memory (4 zones + governance). |
| **Control Repo (this repo)** | `<repo-dir>` | **No** | `bin/agentvault` CLI, scripts, test suite, and `config/` templates. |
| **`agentvault` CLI v2.5.1** | `~/.local/bin/agentvault` | **No** | Symlink to `bin/agentvault` (`brief`, `recall`, `query`, `show`, `now set`, `verify`, `hygiene-report`, `index`, `handoff`, `init-project`, `lock`, `backup`, `conflicts`). |
| **SQLite FTS5 Episodic Index** | `~/.local/share/agentvault-index/episodic.db` (`0600`) | **No** | Zero-token local FTS5 index across vault, Codex/AG sessions, and Git, with pre-insert secret redaction. |
| **LiveSync DB & Settings** | `~/.local/share/agentvault-livesync` (`0700`) | **No** | Decoupled PouchDB state and `settings.json` (`0600`) holding CouchDB credentials & E2EE passphrase. |
| **Local Backups** | `~/.local/share/agentvault-backups` (`0700`) | **No** | Local Git snapshot repo + 14-day `.tar.gz` archives; each run incrementally refreshes `episodic.db`. |
| **Concurrency Locks** | `~/.local/state/agentvault/locks` (`0700`) | **No** | External `flock` lockfiles for safe concurrent writes. |
| **LiveSync CLI (`1.0.52`)** | `~/.local/bin/livesync-cli` | **No** | Official headless Self-hosted LiveSync daemon (Node `v22+`). |
| **Canonical Agent Wiring** | `~/.agents/` *(templates in `config/agents/`)* | **No** | Single source (`AGENTS.md`, `hooks.json`, `skills/agent-memory/SKILL.md`) symlinked into all providers. |
| **`systemd --user` Units** | `~/.config/systemd/user/agentvault-*.{service,timer}` *(templates in `config/systemd/`)* | **No** | Persistent bidirectional sync daemon and 2-hour backup timer (`Linger=yes`). |

---

## Repository Layout

```text
.
├── bin/agentvault                      # Full v2.5.1 CLI (Python 3 stdlib, ~3.5k LOC)
├── config/
│   ├── agents/                         # Portable templates for ~/.agents/{AGENTS.md,hooks.json,skills/agent-memory/SKILL.md}
│   └── systemd/                        # Portable templates for systemd --user units
├── docs/
│   ├── architecture.md                 # Full v2.5.1 architecture, 4 zones, FTS5 design, and wiki protocol
│   ├── installation.md                 # Host setup, SSH LiveSync bootstrap, and Obsidian device onboarding
│   ├── operations-and-maintenance.md   # Daily CLI workflows, backups, recovery, and conflict resolution
│   └── security-model.md               # Secret isolation, E2EE, FTS5 redaction, and Data-Only boundary
└── scripts/
    ├── backup-vault.sh                 # Git snapshot + 14-day tar.gz + incremental episodic.db refresh
    ├── install-agent-integrations.sh   # Idempotent symlink wiring for Codex, AG/T3, OpenCode, and Claude
    ├── session-start-hook.py           # Read-only SessionStart pointer hook (<30 ms)
    ├── setup-livesync-ssh.sh           # Interactive SSH TTY bootstrap for CouchDB creds, E2EE & Setup URI
    ├── export-setup-uri-ssh.sh         # Interactive SSH Setup URI exporter for new Obsidian devices
    ├── generate-setup-uri.mjs          # Official Setup URI generator using @vrtmrz/livesync-commonlib
    └── verify-system.sh                # Reproducible verification suite (isolated sandbox)
```

---

## Quick Command Reference

```bash
# Hop 1: orient with Live Git Truth (<= 8 KB soft budget)
agentvault brief [project]

# Hop 2: zero-token FTS5 episodic recall (preferred) or zone-scoped ripgrep
agentvault recall "query terms" --project <slug> [--source all|vault|sessions|git]
agentvault query "regex" --project <slug> [--zone experiments|decisions|wiki|...]

# Hop 3: targeted read (supports #section fragments on wiki/)
agentvault show <ADR-NNN|EXP-NNN|wiki/<slug>[#sec]|handoff/<id>> --project <slug>

# Atomic NOW.md update and per-milestone handoff
agentvault now set --project <slug> --agent <codex|antigravity> --file /path/to/now.md
agentvault handoff --project <slug> --agent <codex|antigravity> --title "Milestone summary"

# Verification, episodic indexing, and 0-token hygiene diagnostic
agentvault verify [project] --hop1-only          # Fast & clean: hop1_surface + manual_index + security
agentvault verify [project] [--drift|--all]      # Full actionable audit + wiki hygiene guardrails
agentvault hygiene-report [project]              # Read-only 0-token diagnostic (never auto-consolidates)
agentvault index [--rebuild]                     # Refresh ~/.local/share/agentvault-index/episodic.db

# Run the reproducible verification suite (isolated sandbox)
bash scripts/verify-system.sh
```

---

## Documentation

- [Architecture & Design Evolution (v1 → v2.5.1)](docs/architecture.md)
- [Installation, SSH LiveSync Bootstrap & Obsidian Setup](docs/installation.md)
- [Operations, Maintenance, Backups & Conflict Resolution](docs/operations-and-maintenance.md)
- [Security Model, E2EE & Prompt-Injection Defense](docs/security-model.md)

---

## License

Released under the [MIT License](LICENSE).
