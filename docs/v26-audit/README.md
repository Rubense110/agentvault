# AgentVault v2.6.0 release audit

[Machine-readable aggregates](metrics.json) accompany this report. Source transcripts, local identifiers, repository paths, raw queries and database files stay on the operator's machine. Production keeps the four-zone Markdown layout, stdlib Python, SQLite FTS5, existing backup timer and local sync service.

## EXP-004 · Production baseline

The observation period covers 6–19 December 2026 UTC. The review counted 51 sessions with commands, including 16 delegated runs. 39 sessions used the CLI. There were 12 handoffs and 9 rejected focus updates among 48 attempts. Sixteen delegation prompts averaged 6,477 bytes with a median of 6,337.5 bytes. The local backup history showed 170 executions, 28 Git snapshots and 14 daily archives. Thirteen local sync start failures on 7 December preceded successful starts. Remote replication was outside this audit.

The stored v2.5.2 control contained 1,404 documents. Seventeen ambiguous reference groups produced 27 duplicate entries. Opening each indexed reference returned 27 incorrect document identities, 16 missing bodies and two blocked expansions. These counts overlap. A replay found 54 parseable searches across 49 distinct project and term pairs. One progress banner accounts for the 55th textual mention. Both versions returned 50 AND searches with hits, three OR fallbacks with hits and one empty result. Replay measures retrieval on a later corpus. It cannot establish the historical relevance of every result.

## Decisions

### ADR-006 · Identity and migration

[DECISION] Use schema 3 and extractor 4. Keep full provider IDs and parent information. Ignore embedded parent history until the child boundary. Compare Codex filenames and extracted IDs during validation. An uncertain boundary is reported separately. Use `#cN-digest` with the original ordinal and redacted content digest. During a v2 upgrade, carry over mappings for old numbered references only when source and body match uniquely. An ambiguous prefix or changed mapping must prompt another lookup. A fresh rebuild with no previous database cannot reconstruct a lost alias map.

Each build uses a private database and validates source counts, unique references, SQLite integrity, foreign keys and FTS consistency before atomic replacement. Incremental changes commit in a transaction. The index is disposable. Durable notes remain in Markdown.

### ADR-007 · Project scope, relevance and coverage

[DECISION] Classify adjacent visible messages by project using registered workspaces, paths and operations. Store shared relationships separately. Keep ambiguous sources unassigned. Strict retrieval selects directly owned documents. An archived page requires explicit search opt-in or direct retrieval. Prefer exact identifiers and current records, with BM25 for textual scoring. Exclude an active session explicitly with `--exclude-session`.

Preserve up to 200 HEAD commits and add up to 32 branch-only commits per repository, including branches checked out in other worktrees. Exclude internal refs and detached worktree histories outside those sets. One combined window displaced five control targets. Set `AGENTVAULT_INDEX_BRANCH_COMMITS=0` to disable the extra window.

With segmented extraction the 64 and 128 chunk ceilings omitted 87 and seven chunks respectively. At 256 the measured corpus fit without sampling. Keep the bounded 256 default and expose omissions with `index --stats`. Original ordinal positions survive sampling. No automatic summaries are generated.

### ADR-008 · Context budgets, concurrency and quota

[DECISION] Default to 8,000 UTF-8 bytes for orientation, 6,000 for expansion and 5,000 for search. Keep complete trust delimiters around each human-readable page. Return complete structured JSON. Use `--outline` and anchors before reading whole notes. `now set --dry-run` estimates the 1,500-byte serialized budget. `--if-match` checks the observed revision under lock. `--verify` runs security and Hop 1 checks after replacement. A post-write failure is explicit.

Delegate with a goal, scope, references, constraints, validation and deliverable, usually in 1–2 KB. Use references for evidence and request further recall only when needed. The installed protocol preserves local path and model choices. This is guidance for cooperating agents.

## EXP-005 · Comparative validation

The release comparison preserves a fixed set of 444 control targets, including superseded decisions. The candidate ranked all 444 first, up from 438. Both returned all 444 in the first five. The candidate also found six additional targets. The paired rebuilds used the same 305 source keys. One live Codex file changed between reads and two repositories gained branch-only coverage. Three sources had no visible content. Eighteen sources lacked a confident primary project. See the separate paired rebuild counts and timing samples in `metrics.json`.

The reference check compares full in-process `show` output with indexed bodies and document identities. The contract check exercises shared and global permissions, verifies original session IDs against filenames and reconstructs every playbook from bounded CLI pages. It verified five playbooks in 18 pages, 70 shared expansions and 28 global expansions. All seven project briefs fit. The portable suite exercised legacy aliases, changed content, simultaneous writers, failed rebuilds, redaction, archive filters, worktrees, backup failure isolation and pagination. All 38 tests and 18 integration checks passed. The rollback rehearsal restored a v2 database and opened a scoped result with the previous executable and refresh disabled.

| Assessment | v2.5.2 rebuild | v2.6.0 rebuild |
|---|---:|---:|
| Indexed documents | 1,427 | 1,635 |
| Duplicate entries | 27 | 0 |
| Incorrect document identities | 27 | 0 |
| Missing bodies | 16 | 0 |
| Blocked expansions | 2 | 0 |
| Omitted session chunks | 14 | 0 |
| First result on fixed target set | 438/444 | 444/444 |

The isolated real-corpus benchmark measured 230 ms median hot recall, 243 ms expansion, 344 ms orientation and 555 ms Hop 1 verification on the memory project. The full index took 7.03 s and occupied 7.26 MiB. Resource samples include separate synthetic measurements and a three-run CLI p95. No additional service or Python dependency was installed.

### Reproduce locally

Use an isolated checkout of this release. Set `control_cli` to the previous executable and `control_db` to a private, consistent offline snapshot. The real-corpus commands below read registered local sources. The replay command additionally needs a compatible T3 projection database and only parses recorded inputs. Never evaluate recorded shell commands. Restrict local reports and redact them before sharing.

```bash
set -eu
umask 077
scratch=$(mktemp -d)
export AGENTVAULT_LOCKS_DIR="$scratch/locks"
export AGENTVAULT_BACKUP_DIR="$scratch/backups"
export AGENTVAULT_INDEX_DB="$scratch/candidate.db"
cp "$control_db" "$AGENTVAULT_INDEX_DB"
bash scripts/verify-system.sh --unit --integration
python3 scripts/audit_v26/evaluate.py "$control_db" --cli "$control_cli"
bin/agentvault index
bin/agentvault index --stats --json
python3 scripts/audit_v26/evaluate.py "$AGENTVAULT_INDEX_DB" --baseline "$control_db" --check
python3 scripts/audit_v26/contracts.py "$AGENTVAULT_INDEX_DB"
python3 scripts/audit_v26/replay.py "$AGENTVAULT_INDEX_DB"
python3 scripts/audit_v26/limits.py
python3 scripts/benchmark_resources.py --runs 3 --include-real-isolated
```

Review targeted recall cases and every missing control target before switching. The scripts report derived aggregates. Timing samples include process startup except for in-process ranking. Three runs provide a smoke test. Concurrent CPU load and new sessions affect comparisons.

## Upgrade and rollback

1. Leave the installed CLI and hook on v2.5.2 while validating an isolated candidate. Confirm a recent local backup. Save the previous executable, instructions, hook, backup script and compatible index under owner-only access outside the vault.
2. Coordinate writers using `backup.lock` followed by `episodic-index.lock`. Use a separate lock directory and database for candidate indexing. Check for changes to production code, protocol and control snapshot. Rebuild from the latest control if needed.
3. Fast-forward the installation, replace the validated database on the same filesystem and merge the protocol changes selectively. Check `agentvault --version`, `index --stats`, a scoped lookup, `verify knowledge --strict`, `verify --hop1-only --strict` and `bash scripts/verify-system.sh --host`. Confirm the backup uses the installed CLI. Check remote publication separately.
4. To roll back, coordinate the same writers, restore the previous executable, hook, backup script and protocol, then atomically restore the compatible database or rebuild it with the previous CLI. Verify scoped recall with refresh disabled. Preserve all legitimate Markdown writes made since the switch. Reconcile source control with a forward correction.

## Installation checks on 20 December 2026

[VERIFIED] The installed v2.6.0 CLI opened schema 3 with extractor 4. All 20 host checks passed, including provider links, the session hook, aliases, the local sync service and the backup timer. Project verification passed in strict mode. The full Hop 1 and security check reported zero findings. The same 30 historical warnings remained across 18 files. Local backup and index refresh succeeded together. The saved focus card and a new ADR matched their originals byte for byte. The previous installation remains recoverable from a protected local snapshot.

## v2.6.1 corrective patch (20 December 2026)

A post-release audit against the preserved v2.5.2 control database and targeted synthetic regressions exposed eight corrective defects plus one `--exclude-session` edge case. AgentVault v2.6.1 bumps `extractor_version` to `5` (keeping SQLite `schema_version = 3`) and resolves all of them before opening EXP-006:

1. **Legacy episodic compatibility (`legacy_chunks` + `_show_episodic_ref`):** Preserve both chunked (`#cN`) and bare v2 session references, mark v2 base prefixes shared by multiple sources as ambiguous (`NULL`), and resolve `legacy_chunks` before prefix matching. On all 1,776 scoped and unscoped replays of the 888 v2.5.2 episodic rows, `legacy_wrong_session` dropped from `8` to `0`, silent `legacy_changed` dropped from `4` to `0`, and exact `legacy_same` recoveries increased from `1,232` to `1,288`.
2. **Incremental session archive moves (`run_episodic_index`):** Discover sources first and prune stale keys before upserting new or moved sources, preventing `UNIQUE constraint failed: docs.ref` when Codex moves a session from `sessions/` to `archived_sessions/`.
3. **Multi-project isolation:** Track per-message `workspace` changes on Antigravity `SYSTEM_MESSAGE` switches, match Codex `turn_context.cwd` worktrees via `_match_path_to_project`, parse full YAML frontmatter without a 2,048-byte cutoff, delegate `show doc:<id>` vault rows to live disk containment/scope checks, and resolve handoff filenames against all known vault project slugs with tail-boundary validation.
4. **Transient missing directories:** On incremental `index` (not `--rebuild`), preserve existing source keys for temporarily unavailable roots (non-symlink missing dirs) and defer `scope_key` advancement until all roots are visible.
5. **Cross-project Codex message deduplication:** Key Codex message deduplication by `(message_sig, scope)` while keeping same-turn `response_item`/`event_msg` echo suppression, preventing repeated messages across projects from being dropped.
6. **Duplicate session UUIDs with different content:** Enforce uniqueness of canonical session base IDs across distinct `source_key`s inside the indexing transaction before commit.
7. **Strict `--if-match` and `--exclude-session`:** Check `args.if_match is not None` so `--if-match ""` triggers revision conflict (exit 4); restrict `--exclude-session` to session sources and non-empty IDs.
8. **Case-insensitive `status: archived` parity:** Normalize `status` with `.strip().lower()` across `query`, `recall`, `show`, and `index`, and apply archive filtering consistently across vault zones in `query`.

The evaluator (`scripts/audit_v26/evaluate.py --baseline <old_db> --check`) now verifies legacy episodic round-trips and fails on any `legacy_wrong_session > 0`. Portable unit tests expanded from 38 to 43 (`tests/test_v26.py`), and `scripts/install-agent-integrations.sh` now accepts any `AgentVault v2.6.x` protocol header.

## Existing document warnings

Thirty warnings in 18 existing notes predate the release. Preserve immutable decisions. Resolve the six unreachable commit references against retained history and the four absent artifact paths against moves or removals. Replace temporary locations in follow-up decisions for nine temporary paths and six worktree paths. Review the two external dependencies for portable evidence and three oversized wiki pages for sectioning. Generate the private per-file inventory using `agentvault verify --json` and filter `findings` for severity `warning`. No automatic cleanup is part of the migration.

## EXP-006 · Observation protocol

[PROPOSAL] After 10–14 days of normal use, repeat the aggregate comparison using explicit UTC bounds for `replay.py --start ... --end ...`. Inspect rejected focus writes (target below 5%), comparable delegation prompts (mean at most 2,500 bytes, median at most 2,000), truncations, cross-provider continuity, archive leaks, self-retrieval and subagent writes. Investigate any incorrect expansion immediately. Keep normal use undisturbed between audits. These outcomes require new production evidence.
