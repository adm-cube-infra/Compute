"""Only manage the connector owned by this installation."""

import sys, os, hashlib, subprocess
from pathlib import Path

sys.path.insert(0, "/usr/local/lib/cube-node")
from connections import api

secret = Path("/etc/cube-push/tunnel")
stamp = Path("/etc/cube-push/tunnel.sha")
unit = "cloudflared" if Path("/etc/cube-push/adopted-cloudflared").exists() else "cube-cloudflared"


def run(*args):
    subprocess.run(args, timeout=50, check=True)


token = api("tunnel")["token"]
if token:
    assert len(token) > 32 and token.isascii() and token.isprintable()
    tmp = secret.with_suffix(".new")
    tmp.write_text(token)
    tmp.chmod(0o600)
    tmp.replace(secret)
    run("systemctl", "restart", "cube-external")
    run("systemctl", "restart", unit)
    run("systemctl", "enable", "cube-external", unit)
    stamp.write_text(hashlib.sha256(token.encode()).hexdigest())
else:
    run("systemctl", "disable", "--now", unit, "cube-external")
    secret.unlink(missing_ok=True)
    stamp.unlink(missing_ok=True)
