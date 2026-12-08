#!/usr/bin/env python3
"""Migrate known default shortcuts without overwriting user-defined bindings."""
import argparse
import json
import shutil
from pathlib import Path

def migrate(data):
    binds = data.get("keybinds")
    if not isinstance(binds, list):
        raise ValueError("keybinds must be a list")
    def occupied(mods, key, ignore=None):
        return any(b is not ignore and b.get("mods") == mods and b.get("key", "").upper() == key for b in binds)
    changed = False
    for b in binds:
        if b.get("mods") == "$mainMod" and b.get("key", "").upper() == "P" and "toggle movies" in b.get("command", ""):
            if not occupied("$mainMod SHIFT", "P", b):
                b["mods"] = "$mainMod SHIFT"; changed = True
            else:
                print("Skipped movies shortcut: Super+Shift+P is occupied")
    for b in binds:
        if b.get("mods") == "$mainMod" and b.get("key", "").upper() == "SPACE" and b.get("command") == "playerctl play-pause":
            if not occupied("$mainMod", "P", b):
                b["key"] = "P"; changed = True
            else:
                print("Skipped player shortcut: Super+P is occupied")
    for mods, key, cmd in [
        ("$mainMod SHIFT", "V", "bash ~/.config/hypr/scripts/qs_manager.sh toggle vpn"),
        ("$mainMod", "G", "bash ~/.config/hypr/scripts/quickshell/network/vpn_panel_logic.sh toggle"),
        ("$mainMod SHIFT", "D", "steam -applaunch 570"),
    ]:
        if occupied(mods, key):
            if not any(b.get("mods") == mods and b.get("key", "").upper() == key and b.get("command") == cmd for b in binds):
                print("Skipped occupied shortcut:", mods, key)
        else:
            binds.append({"type":"bind", "mods":mods, "key":key, "dispatcher":"exec", "command":cmd}); changed=True
    return changed

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("settings", type=Path)
    args=parser.parse_args()
    if not args.settings.exists():
        print("No settings.json; defaults will be used")
        return
    data=json.loads(args.settings.read_text(encoding="utf-8"))
    if migrate(data):
        backup=args.settings.with_name(args.settings.name + ".before-desktop-shortcuts")
        if not backup.exists(): shutil.copy2(args.settings,backup)
        tmp=args.settings.with_name(args.settings.name + ".desktop-shortcuts.tmp")
        tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        tmp.replace(args.settings)
        print("Shortcuts updated; original saved as",backup)
    else:
        print("Shortcuts already up to date")
if __name__ == "__main__": main()
