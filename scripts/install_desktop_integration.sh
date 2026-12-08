#!/usr/bin/env bash
# Installs the portable SDDM theme and integrates an existing awg0 VPN setup.
set -euo pipefail
repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
vpn_dir="$repo_dir/.config/hypr/scripts/quickshell/vpn"
theme_src="$repo_dir/.config/sddm/themes/hypr-lock-matched"
theme_dst=/usr/share/sddm/themes/hypr-lock-matched
user_name="$(id -un)"
[[ "$user_name" =~ ^[a-z_][a-z0-9_-]*$ ]] || { echo "Unsupported user name" >&2; exit 1; }
work_dir="$(mktemp -d)"
trap 'rm -rf -- "$work_dir"' EXIT

install_sddm() {
    command -v sddm-greeter-qt6 >/dev/null || { echo "SDDM Qt6 is missing; theme not installed" >&2; return 1; }
    mkdir -p "$work_dir/theme"
    cp "$theme_src"/{Main.qml,Colors.qml,metadata.desktop,qmldir,theme.conf} "$work_dir/theme/"
    local wallpaper="$HOME/.cache/quickshell/wallpaper_picker/current_wallpaper.png"
    if [[ -r "$wallpaper" ]]; then
        cp "$wallpaper" "$work_dir/theme/wallpaper.png"
    else
        cp "$repo_dir/.config/sddm/themes/matugen-minimal/wallpaper.jpg" "$work_dir/theme/wallpaper.jpg"
        sed -i 's/background=wallpaper.png/background=wallpaper.jpg/' "$work_dir/theme/theme.conf"
    fi
    local color_file="$HOME/.config/hypr/scripts/quickshell/qs_colors.json"
    if [[ -r "$color_file" ]]; then
        python3 - "$color_file" "$work_dir/theme/Colors.qml" <<'PYCOLORS'
import json,re,sys
from pathlib import Path
colors=json.loads(Path(sys.argv[1]).read_text())
names=('base','crust','mantle','text','subtext0','surface0','surface1','surface2','mauve','red','peach','blue','green')
if not all(re.fullmatch(r'#[0-9a-fA-F]{6}',colors.get(n,'')) for n in names): raise SystemExit('Invalid theme colors')
Path(sys.argv[2]).write_text('pragma Singleton\nimport QtQuick\nQtObject {\n'+''.join('    readonly property color '+n+': "'+colors[n]+'"\n' for n in names)+'}\n')
PYCOLORS
    fi
    # Load after common installer and distribution theme overrides, including ii-pixel.
    local override=/etc/sddm.conf.d/99-zz-hypr-lock-matched.conf
    printf '[Theme]\nCurrent=hypr-lock-matched\n' > "$work_dir/sddm.conf"
    if [[ -e "$override" ]] && ! cmp -s "$work_dir/sddm.conf" "$override"; then
        echo "SDDM override exists with different content; refusing to replace it" >&2; return 1
    fi
    sudo install -d -m 755 "$theme_dst" /etc/sddm.conf.d
    for f in "$work_dir"/theme/*; do sudo install -m 644 "$f" "$theme_dst/$(basename "$f")"; done
    sudo install -m 644 "$work_dir/sddm.conf" "$override"
    # Match the greeter's configuration order, including the final /etc/sddm.conf.
    sudo python3 - "$theme_dst" <<'PYSDDM'
import configparser
import sys
from pathlib import Path

files = sorted(Path('/usr/lib/sddm/sddm.conf.d').glob('*.conf'))
files += sorted(Path('/etc/sddm.conf.d').glob('*.conf'))
files.append(Path('/etc/sddm.conf'))
current = ''
directory = '/usr/share/sddm/themes'
sources = {}
for path in files:
    if not path.is_file():
        continue
    config = configparser.ConfigParser(interpolation=None, strict=False)
    with path.open() as stream:
        config.read_file(stream)
    theme = config['Theme'] if 'Theme' in config else {}
    if 'Current' in theme:
        current = theme['Current']
        sources['Current'] = path
    if 'ThemeDir' in theme:
        directory = theme['ThemeDir']
        sources['ThemeDir'] = path
if current != 'hypr-lock-matched' or Path(directory, current).resolve() != Path(sys.argv[1]).resolve():
    sys.exit(f"SDDM theme selection conflicts: Current={current} ({sources.get('Current')}); "
             f"ThemeDir={directory} ({sources.get('ThemeDir', 'default')})")
PYSDDM
    echo "SDDM theme installed; used on the next login. Wallpaper and colors are snapshots."
}

bootstrap_vpn() {
    sudo install -Dm755 "$vpn_dir/vpn_setup.py" /usr/local/libexec/quickshell-vpn-setup
    sudo install -Dm755 "$vpn_dir/vpn_split.py" /usr/local/libexec/quickshell-vpn-split.py
    sudo install -Dm644 "$vpn_dir/quickshell-vpn-split.service" /usr/local/libexec/quickshell-vpn-split.service.template
    echo "VPN configuration importer installed."
}

install_vpn() {
    if ! command -v awg-quick >/dev/null || ! sudo test -r /etc/amnezia/amneziawg/awg0.conf; then
        echo "VPN integration skipped: existing awg0 configuration not found. No VPN keys were changed."
        return 0
    fi
    for action in up down; do
        local target="/usr/local/bin/vpn-$action"
        if [[ ! -f "$target" ]]; then
            echo "VPN integration skipped: $target is missing; existing VPN configuration was not changed."
            return 0
        fi
        local content
        content="$(cat "$target")"
        local original; original="$(printf '#!/usr/bin/env bash\n/usr/bin/awg-quick %s awg0' "$action")"
        local installed
        if [[ "$action" == up ]]; then
            installed="$(printf '#!/usr/bin/env bash\nset -e\n/usr/bin/awg-quick up awg0\n/usr/bin/systemctl start quickshell-vpn-split.service')"
        else
            installed="$(printf '#!/usr/bin/env bash\nset -e\n/usr/bin/systemctl stop quickshell-vpn-split.service\n/usr/bin/awg-quick down awg0')"
        fi
        if [[ "$content" != "$original" && "$content" != "$installed" ]]; then
            echo "VPN integration skipped: $target is customized; refusing to overwrite it."
            return 0
        fi
    done
    python3 - "$vpn_dir/quickshell-vpn-split.service" "$work_dir/quickshell-vpn-split.service" "$HOME/.config/quickshell-vpn-addresses.json" <<'PYUNIT'
from pathlib import Path
import sys
path=sys.argv[3]
if any(c in path for c in ('\n','\r','\x00')): raise SystemExit('Unsupported home path')
quoted='"'+path.replace('\\','\\\\').replace('"','\\"')+'"'
s=Path(sys.argv[1]).read_text()
if s.count('@USER_CONFIG@') != 1: raise SystemExit('Unexpected unit template')
Path(sys.argv[2]).write_text(s.replace('@USER_CONFIG@',quoted))
PYUNIT
    printf '#!/usr/bin/env bash\nset -e\n/usr/bin/awg-quick up awg0\n/usr/bin/systemctl start quickshell-vpn-split.service\n' > "$work_dir/vpn-up"
    printf '#!/usr/bin/env bash\nset -e\n/usr/bin/systemctl stop quickshell-vpn-split.service\n/usr/bin/awg-quick down awg0\n' > "$work_dir/vpn-down"
    printf '%s ALL=(root) NOPASSWD: /usr/local/bin/vpn-up, /usr/local/bin/vpn-down\n' "$user_name" > "$work_dir/sudoers"
    sudo visudo -cf "$work_dir/sudoers" >/dev/null
    if sudo test -e /etc/sudoers.d/quickshell-vpn-split && ! sudo cmp -s "$work_dir/sudoers" /etc/sudoers.d/quickshell-vpn-split; then
        echo "VPN integration skipped: existing sudoers rule differs; refusing to overwrite it." >&2
        return 0
    fi
    if sudo test -e /etc/systemd/system/quickshell-vpn-split.service && ! sudo grep -Fq '/usr/local/libexec/quickshell-vpn-split.py' /etc/systemd/system/quickshell-vpn-split.service; then
        echo "VPN integration skipped: existing service differs; refusing to overwrite it." >&2
        return 0
    fi
    sudo install -Dm755 "$vpn_dir/vpn_split.py" /usr/local/libexec/quickshell-vpn-split.py
    sudo install -Dm644 "$work_dir/quickshell-vpn-split.service" /etc/systemd/system/quickshell-vpn-split.service
    for action in up down; do
        if ! sudo test -e "/usr/local/bin/vpn-$action.before-quickshell-split"; then
            sudo cp -p "/usr/local/bin/vpn-$action" "/usr/local/bin/vpn-$action.before-quickshell-split"
        fi
        sudo install -m 755 "$work_dir/vpn-$action" "/usr/local/bin/vpn-$action"
    done
    sudo install -m 440 "$work_dir/sudoers" /etc/sudoers.d/quickshell-vpn-split
    sudo systemctl daemon-reload
    echo "VPN integration installed; start VPN using the existing panel button."
}

case "${1:---all}" in
    --sddm) install_sddm ;;
    --vpn) bootstrap_vpn; install_vpn ;;
    --vpn-bootstrap) bootstrap_vpn ;;
    --shortcuts) python3 "$repo_dir/scripts/migrate_desktop_shortcuts.py" "$HOME/.config/hypr/settings.json" ;;
    --all) python3 "$repo_dir/scripts/migrate_desktop_shortcuts.py" "$HOME/.config/hypr/settings.json"; install_sddm; bootstrap_vpn; install_vpn ;;
    *) echo "Usage: $0 [--all|--sddm|--vpn|--vpn-bootstrap|--shortcuts]" >&2; exit 2 ;;
esac
