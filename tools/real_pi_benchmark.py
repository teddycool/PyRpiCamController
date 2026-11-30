#!/usr/bin/env python3
"""Repeatable Raspberry Pi benchmark client for PyRpiCamController.

This script uses SSH and the existing Web/API endpoints. It does not store
credentials and expects SSHPASS to be set by the caller.
"""

import argparse
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any


def run_ssh(host: str, user: str, command: str, timeout: int = 30) -> str:
    ssh = [
        "ssh",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ConnectTimeout=10",
        f"{user}@{host}",
        command,
    ]
    env = os.environ.copy()
    if env.get("SSHPASS"):
        ssh = ["sshpass", "-e"] + ssh
    result = subprocess.run(ssh, capture_output=True, text=True, timeout=timeout, env=env)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"SSH command failed: {result.returncode}")
    return result.stdout


def post_setting(host: str, user: str, field: str, value: Any) -> dict[str, Any]:
    payload = repr({field: value})
    script = (
        "import json,urllib.request; "
        f"payload=json.dumps({payload}).encode(); "
        "req=urllib.request.Request('http://127.0.0.1/api/settings',"
        "data=payload,headers={'Content-Type':'application/json'},method='POST'); "
        "print(urllib.request.urlopen(req,timeout=10).read().decode())"
    )
    output = run_ssh(host, user, f"python3 -c {json.dumps(script)}")
    return json.loads(output)


def apply_restart(host: str, user: str) -> dict[str, Any]:
    output = run_ssh(
        host,
        user,
        "python3 -c \"import json,urllib.request; req=urllib.request.Request('http://127.0.0.1/api/service/apply-and-restart',data=b'{}',headers={'Content-Type':'application/json'},method='POST'); print(urllib.request.urlopen(req,timeout=20).read().decode())\"",
        timeout=30,
    )
    return json.loads(output)


def get_json_url(host: str, user: str, path: str) -> dict[str, Any]:
    output = run_ssh(host, user, f"curl -sS http://127.0.0.1{path}")
    return json.loads(output)


def snapshot(host: str, user: str) -> dict[str, Any]:
    command = r'''python3 - <<'PY'
import glob, json, os, re, subprocess, time
result = {"timestamp": time.time()}
try:
    result["thermal_milli_c"] = int(open('/sys/class/thermal/thermal_zone0/temp').read().strip())
except Exception:
    pass
try:
    result["load_1m"] = os.getloadavg()[0]
except Exception:
    pass
try:
    result["disk"] = {"free_bytes": os.statvfs('/home/pi/shared').f_bavail * os.statvfs('/home/pi/shared').f_frsize}
except Exception:
    pass
try:
    lines = subprocess.check_output(["ps", "-eo", "pid,etimes,%cpu,%mem,rss,vsz,stat,cmd", "--sort=-%cpu"], text=True).splitlines()[1:]
    result["processes"] = lines[:12]
except Exception:
    pass
for path in ["/tmp/cam_runtime_status.json"]:
    try:
        result["runtime_status"] = json.load(open(path))
    except Exception:
        pass
print(json.dumps(result))
PY'''
    output = run_ssh(host, user, command)
    return json.loads(output)


def sample_stream(host: str, user: str, duration: int) -> dict[str, Any]:
    command = f'''set -e
rm -f /tmp/real_pi_stream.mjpeg
(timeout {duration + 5}s curl -sS http://127.0.0.1:8554/stream.mjpg -o /tmp/real_pi_stream.mjpeg >/dev/null 2>&1 &) || true
sleep 3
before=$(stat -c%s /tmp/real_pi_stream.mjpeg 2>/dev/null || echo 0)
sleep {duration}
after=$(stat -c%s /tmp/real_pi_stream.mjpeg 2>/dev/null || echo 0)
echo "stream_bytes_before=$before stream_bytes_after=$after"
'''
    run_ssh(host, user, command, timeout=duration + 30)
    result = snapshot(host, user)
    result["stream_status"] = get_json_url(host, user, "/api/stream/status")
    result["stream_file_size_bytes"] = int(run_ssh(host, user, "stat -c%s /tmp/real_pi_stream.mjpeg 2>/dev/null || echo 0").strip())
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", required=True)
    parser.add_argument("--user", default="pi")
    parser.add_argument("--scenario", choices=["snapshot", "stream"], required=True)
    parser.add_argument("--duration", type=int, default=30)
    parser.add_argument("--resolution", nargs=2, type=int)
    parser.add_argument("--mode", choices=["Cam", "Stream"])
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    if args.mode:
        print(json.dumps(post_setting(args.host, args.user, "Mode", args.mode)))
    if args.resolution:
        print(json.dumps(post_setting(args.host, args.user, "Cam.resolution" if args.mode == "Cam" else "Stream.resolution", args.resolution)))
    if args.apply:
        print(json.dumps(apply_restart(args.host, args.user)))
        time.sleep(8)

    if args.scenario == "snapshot":
        report = snapshot(args.host, args.user)
    else:
        report = sample_stream(args.host, args.user, args.duration)

    rendered = json.dumps(report, indent=2, sort_keys=True)
    print(rendered)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
