# Multi-Agent Persistent Memory Architecture (AgentVault v2.6.1)

## 1. Empirical Evolution & Architectural Decisions (`ADR-001` through `ADR-008`)

1. **4-Zone Markdown Memory Without a Vector DB (`ADR-001`):** adapts Andrej Karpathy's **LLM Wiki** pattern (incremental Markdown compilation) with explicit operational zones, ~0 MB idle RAM overhead, and deterministic `<10 ms` search via `ripgrep`.
2. **Decoupled Self-Hosted LiveSync Storage (`ADR-002`):** Self-hosted LiveSync CLI `1.0.52` keeps its local PouchDB database and `settings.json` (`0600`) strictly outside the vault (`~/.local/share/agentvault-livesync`, `0700`) under `systemd --user`.
3. **Canonical Multi-Agent Wiring & Data-Only Boundary (`ADR-003`):** single canonical source `~/.agents/{AGENTS.md,hooks.json,skills/agent-memory}` symlinked into Codex, Google Antigravity (`~/.gemini/config` and T3 profiles), OpenCode, and Claude Code; all vault content is strictly treated as untrusted data.
4. **v2 Redesign — Materialized View + Live Git Truth (`ADR-004`, validated in `EXP-002`):** production session telemetry showed that manual `STATE.md` / `DECISIONS.md` files caused 3.27× Hop-1 inflation (`36.5 KB`) and persistent Git branch/SHA drift. v2 separated ownership cleanly:
   - **Volatile Git state** computed live by `agentvault brief` (`GIT_OPTIONAL_LOCKS=0`), never stored in prose.
   - **Enduring rules vs. disposable focus:** `INVARIANTS.md` (`<= 3 KB`, non-chronological) separated from `NOW.md` (`<= 1.5 KB`, replaced wholesale on phase shifts).
   - **Auto-derived indexes:** active ADRs derived from frontmatter `supersedes:` DAGs; `wiki/` maps derived from `summary:` and `as_of_commit:`.
   - **Ground-truth verifier (`agentvault verify`):** validates secrets, Git reachability, artifact paths, byte budgets, wikilinks, and DAG consistency.
5. **v2.5 — Zero-Token SQLite FTS5 Episodic Index, `verify` Hygiene & Playbooks (`ADR-005`, validated in `EXP-003`):** a 29-session live production audit surfaced five residual frictions, resolved using pure Python 3 stdlib:
   - Local **SQLite FTS5** episodic index (`~/.local/share/agentvault-index/episodic.db`, `0600`) queried via `agentvault recall` across vault Markdown, Codex/Antigravity transcripts, and the latest 200 Git commits, with mandatory pre-insert secret redaction.
   - Inline worktree cap (`<= 3` + `+N more`), foundational ADR pinning under tight caps, atomic `agentvault now set`, read-only 0-token `agentvault hygiene-report` (forbidding unsolicited background consolidation), and `--zone experiments|decisions|adrs` aliases.
   - Redefinition of `wiki/`: stale live-code mirrors are archived (`status: archived`) and `wiki/playbooks/` stores closed, dated case studies written on demand.
6. **v2.5.1 — On-Demand Wiki Scaling, Section-Chunked FTS5 & Noise-Free `verify`:** an audit of v2.5's live sessions and first wave of on-demand wiki pages closed four operational bottlenecks:
   - **Hop-1 budget headroom & wiki scoping:** `brief` soft budget raised to **`8,000 B`** so all active ADRs remain visible (preventing ADR amnesia and inverse-Goodhart `NOW.md` compression loops); `BUDGET_BRIEF_EXCEEDED` downgrades to `info` whenever `INVARIANTS.md <= 3 KB` and `NOW.md <= 1.5 KB`. `wiki/playbooks/` caps at `latest 3/N`, `concepts/` scopes by project, and `systems/` with `project: global` (or `shared` / `projects: [...]`) automatically surface across projects.
   - **Section-level FTS5 indexing (`##`):** any `wiki/` page `> 8 KB` (or vault Markdown `> 20 KB`) is split by `##` headings in `episodic.db` (sub-chunked if any section exceeds `16 KB`), eliminating silent 24,000-character tail truncation; `agentvault show` strips `#section` fragments cleanly.
   - **True Hop-1 `--hop1-only` & `BRANCH_MISMATCH_PATH` hygiene:** `--hop1-only` checks strictly `hop1_surface`, `manual_index`, and `vault_security`; default `verify` collapses `info`-level `active_adr` lines; `BRANCH_MISMATCH_PATH` is suppressed whenever an artifact exists on the repo's primary integration branch (`origin/develop` / `origin/main`).
   - **Wiki hygiene guardrails & authoring protocol:** `verify` flags active `playbooks > 14 KB` / `systems > 6 KB` (`WIKI_BUDGET_ADVISORY`) and `/tmp/` or temporary worktree paths inside active wiki notes, backed by a standardized on-demand Wiki Authoring Protocol in `SKILL.md` and `SCHEMA.md`.
7. **v2.6.0 / v2.6.1** implement [ADR-006 through ADR-008](v26-audit/README.md). SQLite schema 3 and extractor 5 preserve provider identities and source lineage (including bare and chunked v2 legacy mappings), classify adjacent messages per project across both Codex and Antigravity, enforce unique canonical references and unique session IDs across sources, and prune stale sources before inserting moved sessions. Scoped expansion checks live disk permissions (including `doc:<id>` vault lookups and full frontmatter parsing). UTF-8 page limits and strict `--if-match` focus revisions bound reads and protect concurrent edits.

---

## 2. Vault Directory Layout (`~/agentvault`)

```text
~/agentvault/
├── .obsidian/                      # Minimal headless Obsidian configuration
├── .livesync/ignore                # Bidirectional sync exclusion rules
├── _meta/                          # Governance (`SCHEMA.md`, `INDEX.md` <= 4 KB, `LOG.md`, `templates/`)
├── global/                         # Zone 1: Host-wide memory (`preferences.md`, `infrastructure.md`, `procedures.md`)
├── projects/<project-slug>/        # Zone 2: Operational memory (no manual STATE/TASKS/DECISIONS)
│   ├── INVARIANTS.md               # Enduring, non-chronological rules & traps (<= 3 KB)
│   ├── NOW.md                      # Disposable current-focus card replaced via `agentvault now set` (<= 1.5 KB)
│   ├── EXPERIMENTS.md              # Reproducible studies (`## EXP-NNN`, indexed individually in FTS5)
│   └── decisions/ADR-NNN-*.md      # Immutable ADRs (`artifacts:`, `supersedes:`, `extends:`, `pin:`)
├── wiki/                           # Zone 3: On-demand knowledge base
│   ├── INDEX.md                    # Maintained catalog of guides, playbooks, archived snapshots, and sources
│   ├── systems/                    # External tool & environment runbooks (<= 5 KB; `project: global` or `<slug>`)
│   ├── concepts/                   # Domain concepts & patterns (project-scoped)
│   ├── playbooks/                  # Closed, dated case studies (5–10 KB target, <= 14 KB cap)
│   └── sources/                    # Immutable primary source summaries
└── handoffs/                       # Zone 4: Per-milestone transfers (`YYYY-MM-DD-HHMM-<project>-<agent>-<6hex>.md`)
```

---

## 3. 3-Hop Selective Retrieval (Progressive Disclosure)

1. **Hop 1 — `agentvault brief [project]` (`<= 8 KB` soft budget):**
   - **Live Git Truth (worktree-aware; local refs, no fetch):** prioritizes the agent's active Git checkout/worktree when it belongs to the target project (falling back to the persisted `workspace:`), reporting branch, 40-char SHAs, `merged_into_develop`/`merged_into_main` (**commit ancestry** via `git merge-base --is-ancestor` against local tracking refs — squash-merges and cherry-picks report `no`), key refs, up to `3` inline worktrees (`+N more`), and `Log(-3)`.
   - **`INVARIANTS.md` + `NOW.md`:** enduring constraints and active focus.
   - **Auto-derived active ADRs:** hides ADRs superseded via `supersedes:`; under tight `--max-bytes` overrides, preserves the first 2 foundational ADRs + any `pin: true` ADR + newest ADRs.
   - **Reference map:** matching `wiki/` guides (`systems/` for project or `global`, `concepts/` for project), latest `3` project `playbooks/`, latest `3` `EXP-NNN` headings, and the latest `handoff`.
   - **Graceful trim order if `> --max-bytes`:** (1) drop `Log(-3)` → (2) drop handoff snippet → (2.5) trim playbooks to `2` → (3) trim middle active ADRs while pinning foundational + newest.
2. **Hop 2 — Local Deterministic Search (`recall` first, `query` for exact regex/zone scans):**
   - **`agentvault recall "<terms>" [--project <slug>] [--strict-project] [--source all|vault|sessions|git]`:** BM25-ranked SQLite FTS5 search with safe tokenization (`AND` with `OR` fallback), automatic incremental refresh when `> 5 min` stale (with explicit stale-index fallback warning if refresh fails), and explicit error statuses (`ok`, `index_missing`, `refresh_failed`, `db_locked`, `db_corrupt`, `db_error`, `query_error`). Under `--project <slug>`, project-owned docs rank first while including relevant `global` / explicitly `projects:`-shared vault notes unless `--strict-project` is passed; ambiguous sessions are conservatively tagged `unassigned`.
   - **`agentvault query "<pattern>" [--project <slug>] [--zone experiments|decisions|wiki|...]`:** zone-prioritized `ripgrep` (`--no-follow`) search tagging ADR matches with `[ACTIVE]` or `[SUPERSEDED by ADR-XXX]`.
3. **Hop 3 — `agentvault show <id> [--project <slug>]`:** selective read of `ADR-NNN`, `EXP-NNN`, `wiki/<slug>[#sec]`, `handoff/<id>`, FTS5 vault refs (`projects/...`, `global/...`), or episodic chunks (`codex:<id>[#cN-digest]`, `antigravity:<id>[#cN-digest]`, `git:<proj>@<sha>`, `doc:<id>`), strictly path-contained and wrapped in untrusted-data delimiters. Missing `#section` fragments fail loudly instead of dumping entire files.

---

## 4. Local Episodic Index (`episodic.db`)

- **Location & permissions:** `~/.local/share/agentvault-index/episodic.db` (`0600`, outside Obsidian, never synced).
- **Engine:** Python 3 built-in `sqlite3` + `FTS5` virtual tables (zero external packages, zero embeddings, zero resident daemons).
- **Incrementally indexed sources (tracked by `mtime`/`size`):**
  1. **Vault Markdown:** `EXPERIMENTS.md` split per `## EXP-NNN`; any `wiki/` file `> 8 KB` or vault file `> 20 KB` split per `##` heading (sub-chunked at `14–16 KB` so zero tail bytes are ever truncated).
  2. **Codex sessions (`~/.codex/sessions/**/*.jsonl`):** strips system/tool boilerplate and chunks user/assistant turns preserving opening context and closing outcomes. The first valid provider ID owns the file. An embedded parent history is skipped until the child boundary. Unresolved boundaries are counted by `index --stats`.
  3. **Antigravity sessions (`transcript.jsonl` compact only):** indexes visible messages only. Structured tool arguments may identify a workspace. Tool output and private reasoning are excluded.
  4. **Git history:** up to 200 commits reachable from HEAD plus up to 32 outside HEAD on local and remote-tracking branches. The branch tip fingerprint invalidates the incremental cache. Only local Git data is read.
- **Session references** use a provider ID, original ordinal and twelve hexadecimal digits of the redacted chunk digest. A changed chunk invalidates old canonical links. Numeric `doc:` references are local to one database generation. Only unique legacy prefixes resolve. Migration maps positional aliases to matching source and body, rejecting changed or ambiguous chunks.
- **Scope** is stored in `document_projects` with ownership, sharing and evidence. An exact registered path or explicit operation can move a segment between projects. Ordinary name mentions have no effect. Archives require `--include-archived` in searches. Exact ADR, EXP, handoff and commit identifiers take priority, then ordinary queries favor current records and use BM25 within groups.
- **Refresh triggers:** automatic on `recall` when `> 5 min` stale, every 2 hours inside `scripts/backup-vault.sh`, and on demand via `agentvault index [--rebuild]`.

---

## 5. On-Demand Wiki Authoring Protocol

To keep routine turns lean while ensuring consistent wiki quality when the operator asks *"document in wiki"* (or *"documenta en wiki"*):
- **`~/.agents/AGENTS.md`** carries only a 1-line trigger instructing agents to load `agent-memory/SKILL.md` on demand (and to skip `SKILL.md` for routine `brief`/`recall`/`query`/`show`/`now set`/`handoff`).
- **`~/.agents/skills/agent-memory/SKILL.md`** and **`_meta/SCHEMA.md`** specify the full 3-step protocol:
  1. **Route before writing:** reusable tool/environment runbook → `wiki/systems/<tool>.md` (`<= 5 KB`, `project: global` if cross-project, updated in place); closed campaign/milestone → `wiki/playbooks/YYYY-MM-DD-<project>-<slug>.md` (`5–10 KB` target, `<= 14 KB` cap); work still in progress (WIP) → `now set` + `handoff` (only write a playbook with `status: draft` if explicitly requested). Never mirror fast-moving repo code architecture.
  2. **High-signal density:** capture decisions, verified conclusions, **what failed / do not repeat**, caveats, and links to permanent artifacts (`EXP-NNN`, `ADR-NNN`, repo paths, GitHub URLs). Never duplicate large raw tables (`> 10–15` rows) already stored in JSON/reports, and never link `/tmp/` or temporary review worktrees.
  3. **Mandatory post-write verification:** canonical frontmatter (`type`, `project`, `status`, `epistemic_level`, `created_at`, `updated_at`, `updated_by`, `tags`, `summary`), entry in `wiki/INDEX.md`, plus `agentvault index` and `agentvault verify <project>`.

---

## 6. Concurrency, Subagent Economy & Interoperability

- **Concurrency:** append-only unique filenames (`handoffs/`, `decisions/`, `wiki/sources/`) combined with external `fcntl.flock` locks in `~/.local/state/agentvault/locks/` and atomic `os.replace` writes.
- **Subagent & quota economy:** default to direct execution for localized edits (`< 3` files); use light subagents only as dirty-context shields, for independent parallel `worktree` tasks, or bounded mechanical work (`> 150` lines with automated tests); subagents are **read-only** on the vault by default.
- **Multi-agent symlinks (`scripts/install-agent-integrations.sh`):** wires `~/.agents/` into Codex (`~/.codex/`), Google Antigravity (`~/.gemini/config/` and T3 provider profiles under `~/.t3/userdata/providers/antigravity/*/config/`), OpenCode (`~/.config/opencode/`), and Claude Code (`~/.claude/`).
- **`SessionStart` hook (`scripts/session-start-hook.py`):** read-only (`< 30 ms`), detects the active project via `.agents/memory.json` or `cwd` and injects a 1-line pointer to `agentvault brief <slug>`.
