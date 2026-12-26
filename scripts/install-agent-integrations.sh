#!/usr/bin/env bash
# Idempotently wires canonical ~/.agents/{AGENTS.md,hooks.json,skills/*}
# into Codex, Google Antigravity (~/.gemini/config & T3 Code GEMINI_HOME),
# OpenCode, and Claude Code, and installs ~/.local/bin/agentvault.
set -euo pipefail

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
CANONICAL_AGENTS="$HOME/.agents/AGENTS.md"
CANONICAL_SKILLS_DIR="$HOME/.agents/skills"
CANONICAL_HOOKS="$HOME/.agents/hooks.json"

link_safe() {
    local src="$1"
    local dst="$2"
    mkdir -p "$(dirname -- "$dst")"
    if [ -L "$dst" ]; then
        ln -sfn "$src" "$dst"
    elif [ -e "$dst" ]; then
        echo "[SKIP] Existing non-symlink file/dir preserved: $dst"
        return 0
    else
        ln -s "$src" "$dst"
    fi
    echo "[OK]   $dst -> $src"
}

link_skills() {
    local dst_dir="$1"
    [ -d "$CANONICAL_SKILLS_DIR" ] || return 0
    local skill_dir skill_name
    for skill_dir in "$CANONICAL_SKILLS_DIR"/*; do
        [ -d "$skill_dir" ] || continue
        skill_name="$(basename -- "$skill_dir")"
        link_safe "$skill_dir" "$dst_dir/$skill_name"
    done
}

# Preserve local provider, path and model choices during upgrades.
if [[ ! -e "$CANONICAL_AGENTS" && ! -L "$CANONICAL_AGENTS" ]]; then
    install -D -m 0644 "$REPO_DIR/config/agents/AGENTS.md" "$CANONICAL_AGENTS"
elif ! grep -Eq 'AgentVault v2\.6(\.[0-9]+)?\b' "$CANONICAL_AGENTS"; then
    echo "[WARN] Existing protocol preserved. Merge v2.6 changes from config/agents/AGENTS.md." >&2
fi

# 1. CLI wrappers in ~/.local/bin
chmod +x "$REPO_DIR/bin/agentvault" "$REPO_DIR/scripts/"*.sh "$REPO_DIR/scripts/session-start-hook.py" "$REPO_DIR/scripts/quota_guard.py" 2>/dev/null || true
link_safe "$REPO_DIR/bin/agentvault" "$HOME/.local/bin/agentvault"

# 2. Codex CLI
link_safe "$CANONICAL_AGENTS" "$HOME/.codex/AGENTS.md"
link_skills "$HOME/.codex/skills"

# 3. Google Antigravity (standard ~/.gemini/config)
link_safe "$CANONICAL_AGENTS" "$HOME/.gemini/config/AGENTS.md"
link_safe "$CANONICAL_AGENTS" "$HOME/.gemini/config/GEMINI.md"
link_skills "$HOME/.gemini/config/skills"
link_safe "$CANONICAL_HOOKS" "$HOME/.gemini/config/hooks.json"

# 4. Google Antigravity inside T3 Code (all provider profile dirs under ~/.t3/userdata/providers/antigravity/*)
if [ -d "$HOME/.t3/userdata/providers/antigravity" ]; then
    for prof in "$HOME/.t3/userdata/providers/antigravity"/*; do
        if [ -d "$prof/config" ]; then
            link_safe "$CANONICAL_AGENTS" "$prof/config/AGENTS.md"
            link_safe "$CANONICAL_AGENTS" "$prof/config/GEMINI.md"
            link_skills "$prof/config/skills"
            link_safe "$CANONICAL_HOOKS" "$prof/config/hooks.json"
        fi
    done
fi

# 5. OpenCode (future-ready)
link_safe "$CANONICAL_AGENTS" "$HOME/.config/opencode/AGENTS.md"
link_skills "$HOME/.config/opencode/skills"

# 6. Claude Code (future-ready)
link_safe "$CANONICAL_AGENTS" "$HOME/.claude/CLAUDE.md"
link_skills "$HOME/.claude/skills"

echo "[DONE] Multi-agent integrations wired cleanly."
