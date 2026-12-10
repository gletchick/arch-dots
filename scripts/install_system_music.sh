#!/usr/bin/env bash
# Install only the native Quickshell player; no Flutter releases or credentials.
set -euo pipefail

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}"
DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}"
PLAYER_DIR="$CONFIG_DIR/hypr/scripts/quickshell/music/sync_player"
UNIT_SOURCE="$REPO_DIR/systemd/user/quickshell-music.service"
PYTHON_BIN=python3
if [[ -x "$DATA_DIR/quickshell/music-sync/venv/bin/python3" ]]; then
    PYTHON_BIN="$DATA_DIR/quickshell/music-sync/venv/bin/python3"
fi
for tool in python3 mpv ffprobe ffmpeg playerctl; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        printf '[music] Missing dependency: %s\n' "$tool" >&2
        exit 1
    fi
done
[[ -f "$PLAYER_DIR/service.py" ]] || { printf '[music] Quickshell configuration is not installed.\n' >&2; exit 1; }
"$PYTHON_BIN" - "$PLAYER_DIR" <<'PY'
import sys
sys.path.insert(0, sys.argv[1])
try:
    import grpc
    from gi.repository import Gio, GLib
    import remote
    if remote._PROTO_IMPORT_ERROR is not None:
        raise remote._PROTO_IMPORT_ERROR
except Exception as error:
    raise SystemExit('[music] Install dependencies: sudo pacman -S --needed python-grpcio python-protobuf python-gobject mpv ffmpeg\n' + type(error).__name__)
PY

mkdir -p "$CONFIG_DIR/systemd/user" "$HOME/.local/bin" "$DATA_DIR/applications"
install -m 644 "$UNIT_SOURCE" "$CONFIG_DIR/systemd/user/quickshell-music.service"
cat > "$HOME/.local/bin/quickshell-music" <<'LAUNCHER'
#!/usr/bin/env bash
exec bash "${XDG_CONFIG_HOME:-$HOME/.config}/hypr/scripts/qs_manager.sh" open music
LAUNCHER
chmod 755 "$HOME/.local/bin/quickshell-music"
python3 - "$HOME/.local/bin/quickshell-music" "$DATA_DIR/applications/quickshell-music.desktop" <<'PY'
from pathlib import Path
import sys
launcher = sys.argv[1].replace('\\', '\\\\').replace('"', '\\"').replace('`', '\\`').replace('$', '\\$')
Path(sys.argv[2]).write_text('[Desktop Entry]\nType=Application\nName=Music Sync (Quickshell)\n'
    'Comment=System music library and synchronized playlists\nExec="'+launcher+'"\n'
    'Icon=audio-x-generic\nTerminal=false\nCategories=Audio;AudioVideo;Player;\n')
PY
systemctl --user daemon-reload
systemctl --user enable --now quickshell-music.service
printf '[music] Native player installed. Open with Super+Q.\n'
