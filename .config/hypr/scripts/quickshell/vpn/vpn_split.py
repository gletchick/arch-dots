#!/usr/bin/env python3
"""Staged backend for VPN split routing. Nothing runs until explicitly installed.

Install as a root-owned file before running as root. The daemon expects a JSON
file containing a list of domain names. Run `plan` without root for a preview.
IPv4 only: IPv6 is deliberately left unchanged.
"""
import argparse
import fcntl
import ipaddress
import json
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import time
import tempfile
import threading
from pathlib import Path

IP = "/usr/bin/ip"
AWG = "/usr/bin/awg"
INTERFACE = "awg0"
TABLE = "51820"
SELECT_PRIORITY = 10980
BYPASS_PRIORITY = 10981
PROTOCOL = 186
DOMAIN = re.compile(r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
stop_event = threading.Event()

def command(*args, check=True):
    return subprocess.run(args, text=True, capture_output=True, check=check)

def rules():
    return json.loads(command(IP, "-N", "-j", "-4", "rule", "show").stdout)

def owned(rule):
    return str(rule.get("protocol", "")) == str(PROTOCOL)

def check_reserved():
    for rule in rules():
        if rule.get("priority") in (SELECT_PRIORITY, BYPASS_PRIORITY) and not owned(rule):
            raise RuntimeError("Routing priority already in use; refusing to modify it")

def delete_owned():
    check_reserved()
    # Delete the bypass first: during removal unmatched traffic returns to VPN.
    for priority in (BYPASS_PRIORITY, SELECT_PRIORITY):
        for rule in rules():
            if rule.get("priority") != priority or not owned(rule):
                continue
            args = [IP, "-4", "rule", "del", "priority", str(priority), "protocol", str(PROTOCOL)]
            if priority == SELECT_PRIORITY:
                args += ["to", rule["dst"], "lookup", TABLE]
            else:
                args += ["lookup", "main"]
            command(*args)

def interface_ready():
    link = command(IP, "-j", "link", "show", "dev", INTERFACE, check=False)
    if link.returncode:
        return False
    data = json.loads(link.stdout)
    if not data or "UP" not in data[0].get("flags", []):
        return False
    route = command(IP, "-j", "-4", "route", "show", "table", TABLE, "default", check=False)
    return route.returncode == 0 and any(x.get("dev") == INTERFACE for x in json.loads(route.stdout))

def vpn_endpoints():
    result = command(AWG, "show", INTERFACE, "endpoints", check=False)
    if result.returncode:
        raise RuntimeError("Cannot inspect VPN endpoint; refusing to change routes")
    endpoints = set()
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) != 2 or parts[1] == "(none)":
            continue
        address = parts[1].rsplit(":", 1)[0].strip("[]")
        try:
            endpoints.add(str(ipaddress.ip_address(address)))
        except ValueError:
            raise RuntimeError("Cannot interpret VPN endpoint") from None
    if not endpoints:
        raise RuntimeError("VPN endpoint is unavailable")
    return endpoints

def load_domains(path):
    # Bound input size and only accept strict domain names. No shell is involved.
    with open(path, "rb") as f:
        data = f.read(65537)
    if len(data) > 65536:
        raise ValueError("Address list is too large")
    values = json.loads(data)
    if isinstance(values, dict):
        values = values.get("domains")
    if not isinstance(values, list) or len(values) > 200:
        raise ValueError("Expected a list of at most 200 domains")
    domains = []
    for item in values:
        if not isinstance(item, str) or not DOMAIN.fullmatch(item.lower().rstrip(".")):
            raise ValueError("Invalid domain in address list")
        value = item.lower().rstrip(".")
        if value not in domains:
            domains.append(value)
    return domains

def resolve(domains):
    result = set()
    for domain in domains:
        try:
            infos = socket.getaddrinfo(domain, None, socket.AF_INET, socket.SOCK_STREAM)
        except socket.gaierror as e:
            raise RuntimeError("DNS failed for " + domain + ": " + str(e)) from e
        for info in infos:
            address = ipaddress.ip_address(info[4][0])
            if not address.is_global:
                raise ValueError("Domain resolves to a non-public IPv4 address: " + domain)
            result.add(str(address))
    if len(result) > 1024:
        raise ValueError("Too many IPv4 addresses")
    return result

def reconcile(addresses):
    check_reserved()
    addresses = addresses - vpn_endpoints()
    existing = rules()
    selected = {r.get("dst", "").split("/")[0] for r in existing
                if r.get("priority") == SELECT_PRIORITY and owned(r)}
    # Install new destinations before removing old ones; bypass is installed last.
    for address in sorted(addresses - selected):
        command(IP, "-4", "rule", "add", "priority", str(SELECT_PRIORITY), "to", address + "/32", "lookup", TABLE, "protocol", str(PROTOCOL))
    for address in sorted(selected - addresses):
        command(IP, "-4", "rule", "del", "priority", str(SELECT_PRIORITY), "to", address + "/32", "lookup", TABLE, "protocol", str(PROTOCOL))
    bypass = [r for r in rules() if r.get("priority") == BYPASS_PRIORITY and owned(r)]
    if not bypass:
        command(IP, "-4", "rule", "add", "priority", str(BYPASS_PRIORITY), "lookup", "main", "protocol", str(PROTOCOL))

def require_trusted_root():
    if os.geteuid() != 0:
        raise RuntimeError("Root privileges are required")
    info = os.stat(os.path.realpath(__file__))
    if info.st_uid != 0 or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise RuntimeError("Install this helper as a root-owned, non-writable system file first")

def stop_signal(signum, frame):
    stop_event.set()

def daemon(path):
    require_trusted_root()
    signal.signal(signal.SIGTERM, stop_signal)
    signal.signal(signal.SIGINT, stop_signal)
    next_refresh = 0.0
    try:
        while not stop_event.is_set():
            try:
                if not interface_ready():
                    delete_owned()
                    next_refresh = 0
                elif time.monotonic() >= next_refresh:
                    domains = load_domains(path)
                    addresses = resolve(domains)
                    reconcile(addresses)
                    next_refresh = time.monotonic() + 60
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as e:
                print("vpn-split:", e, file=sys.stderr, flush=True)
                # Revert to awg-quick's normal full-tunnel policy on failure.
                try:
                    delete_owned()
                except Exception as cleanup_error:
                    print("vpn-split cleanup:", cleanup_error, file=sys.stderr, flush=True)
                next_refresh = time.monotonic() + 15
            stop_event.wait(3)
    finally:
        delete_owned()

def save_list(path, data, revision):
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target.with_name(target.name + ".lock")
    with open(lock_path, "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            with open(target, encoding="utf-8") as f:
                current = json.load(f)
            if isinstance(current, dict) and current.get("revision", -1) >= revision:
                return
        except (FileNotFoundError, ValueError, TypeError):
            pass
        values = json.loads(data)
        payload = json.dumps({"revision": revision, "domains": values}, ensure_ascii=False)
        fd, tmp = tempfile.mkstemp(prefix=".vpn-addresses-", dir=target.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
            load_domains(tmp)
            os.replace(tmp, target)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "run", "stop", "save"))
    parser.add_argument("--config", default=os.path.expanduser("~/.config/quickshell-vpn-addresses.json"))
    parser.add_argument("--data", default="[]")
    parser.add_argument("--revision", type=int, default=0)
    args = parser.parse_args()
    if args.action == "plan":
        domains = load_domains(args.config)
        print(json.dumps({"domains": domains, "ipv4": sorted(resolve(domains)), "interface": INTERFACE, "table": TABLE, "ipv6": "unchanged"}, ensure_ascii=False, indent=2))
    elif args.action == "run":
        daemon(args.config)
    elif args.action == "save":
        save_list(args.config, args.data, args.revision)
    else:
        require_trusted_root()
        delete_owned()

if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print("vpn-split:", exc, file=sys.stderr)
        sys.exit(1)
