#!/usr/bin/env bash
# Idempotent install; first installation tries pull, offline fallback, no timers.
set -euo pipefail
local_only=false
case "${1:-}" in
    --local-only) local_only=true ;;
    "") ;;
    *) printf 'Usage: %s [--local-only]\n' "$0" >&2; exit 2 ;;
esac
repo_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
config_dir="${XDG_CONFIG_HOME:-$HOME/.config}"
mkdir -p "$HOME/.local/bin" "$config_dir/codex-sync" "$config_dir/fish/conf.d"
for command in codex-sync codex-setup; do
    install -m 755 "$repo_dir/scripts/codex-sync/$command" "$HOME/.local/bin/$command"
done
install -m 755 "$repo_dir/scripts/delegation/hermes-delegate" "$HOME/.local/bin/hermes-delegate"
assets_dir="${XDG_DATA_HOME:-$HOME/.local/share}/codex-tools/delegation"
mkdir -p "$assets_dir/agents"
install -m 644 "$repo_dir/scripts/delegation/agent_setup.py" "$repo_dir/scripts/delegation/instructions.md" "$assets_dir/"
for role in explorer reviewer tester researcher; do
    install -m 644 "$repo_dir/scripts/delegation/agents/$role.toml" "$assets_dir/agents/"
done
if [[ ! -e "$config_dir/codex-sync/config.json" ]]; then
    install -m 600 "$repo_dir/scripts/codex-sync/config.json" "$config_dir/codex-sync/config.json"
fi
install -m 644 "$repo_dir/scripts/codex-sync/path.fish" "$config_dir/fish/conf.d/codex-sync-path.fish"
# Login/interactive bash and zsh are also supported; preserve user settings.
for rc in "$HOME/.profile" "$HOME/.bashrc" "${ZDOTDIR:-$HOME}/.zshrc"; do
    if ! grep -q '^# imperative-dots codex-sync PATH$' "$rc" 2>/dev/null; then
        cat >> "$rc" <<'PATH_BLOCK'

# imperative-dots codex-sync PATH
case ":$PATH:" in
    *:"$HOME/.local/bin":*) ;;
    *) export PATH="$HOME/.local/bin:$PATH" ;;
esac
PATH_BLOCK
    fi
done
for dependency in python3 ssh rsync; do
    if ! command -v "$dependency" >/dev/null; then
        printf '[codex-sync] Missing %s; install: sudo pacman -S python openssh rsync\n' "$dependency" >&2
    fi
done
# Bootstrap is attempted once per endpoint/CODEX_HOME; local-only never calls sync.
if [[ "$local_only" == false ]] && ! "$HOME/.local/bin/codex-sync" --bootstrap; then
    printf '[codex-sync] Bootstrap unavailable; installed command remains usable.\n' >&2
fi
# Registration uses only public defaults; missing CLI or failed MCP setup is nonfatal.
setup_options=()
if [[ "$local_only" == true ]]; then setup_options+=(--local-only); fi
if ! "$HOME/.local/bin/codex-setup" "${setup_options[@]}"; then
    printf '[codex-setup] Setup incomplete; dotfiles installation will continue.\n' >&2
fi
if ! "$HOME/.local/bin/codex-setup" --agents "${setup_options[@]}"; then
    printf '[codex-setup] Agent defaults not applied; retry codex-setup --agents in your terminal.\n' >&2
fi
printf '[codex-sync] Installed in ~/.local/bin; no automatic synchronization enabled.\n'
