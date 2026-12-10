#!/usr/bin/env python3
"""Measure awww startup without changing its wallpaper or cache."""
import json
import subprocess
import threading
import time

TAG = "hypr-startup-timing"

def mark(event):
    subprocess.run(["logger", "-t", TAG, "--", event],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

def observe(process):
    deadline = time.monotonic() + 15
    ready = False
    seen = set()
    while process.poll() is None and time.monotonic() < deadline:
        try:
            result = subprocess.run(["awww", "query", "--json"], capture_output=True,
                                    text=True, timeout=1, check=False)
            if result.returncode == 0:
                if not ready:
                    mark("awww_socket_ready")
                    ready = True
                data = json.loads(result.stdout)
                monitors = [item for group in data.values() if isinstance(group, list)
                            for item in group if isinstance(item, dict)]
                for monitor in monitors:
                    name = str(monitor.get("name", "unknown"))
                    displaying = monitor.get("displaying") or {}
                    if name not in seen and isinstance(displaying, dict) and displaying.get("image"):
                        seen.add(name)
                        mark("awww_image_reported monitor=" + name)
                if monitors and all(str(m.get("name", "unknown")) in seen for m in monitors):
                    mark("awww_all_current_outputs_report_image")
                    return
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
        time.sleep(0.1)
    mark("awww_probe_finished_without_all_images")

def main():
    mark("awww_launch_requested")
    try:
        process = subprocess.Popen(["awww-daemon"])
    except OSError as error:
        mark("awww_launch_failed " + type(error).__name__)
        return 1
    mark("awww_process_started pid=" + str(process.pid))
    threading.Thread(target=observe, args=(process,), daemon=True).start()
    code = process.wait()
    mark("awww_process_exit code=" + str(code))
    return code

if __name__ == "__main__":
    raise SystemExit(main())
