# Repository Instructions: `agentvault`

- **Shared Memory Project Slug:** `knowledge` (configured locally in `.agents/memory.json`)
- **Vault:** `~/agentvault` (override via `AGENTVAULT_DIR`)
- **Quick Start:** Run `agentvault brief knowledge` before making changes; replace `projects/knowledge/NOW.md` via `agentvault now set --verify` on phase shifts, add ADRs in `decisions/` with `supersedes:`/`artifacts:`, and run `agentvault verify` + `agentvault handoff` on milestone completion.
- **v2.6 validation:** Run `bash scripts/verify-system.sh --unit --integration` before deployment. See `docs/v26-audit/README.md` for isolated comparison and rollback. Keep real indexes and raw audit output outside Git.
- **Security:** Never commit CouchDB passwords, E2EE passphrases, Setup URIs, personal hostnames/URLs, or `settings.json` to this repository or to `~/agentvault`.
