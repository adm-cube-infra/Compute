"""Only two fixed messages are understood. Fetch a generation before acknowledging it."""

import re, subprocess, signal, sys, time, json
from pathlib import Path


sys.path.insert(0, "/usr/local/lib/cube-node")
from replica import readback, synchronize


def audit():
    try:
        before = synchronize()
        audit_result = subprocess.run(
            [
                "/usr/bin/flock",
                "-w",
                "10",
                "/run/cube-sessions.lock",
                "/usr/local/sbin/cube-ssh",
                "sessions",
            ],
            check=True,
            timeout=35,
            stdout=subprocess.PIPE,
            text=True,
        )
        after = readback()
        state = audit_result.stdout.strip().split("\n")[-1].removeprefix("CUBE_EXIT ")
        if before == after and state in ("ok", "draining", "conditional"):
            return after, state
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as err:
        print("node verification failed", type(err).__name__, flush=True)
    return None


if sys.argv[1:] == ["--local"]:
    proof = audit()
    if not proof:
        sys.exit(1)
    marker = Path("/run/cube-local-proof.json")
    tmp = marker.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(dict(proof=proof[0], result=proof[1], run=time.time_ns()))
    )
    tmp.chmod(0o600)
    tmp.replace(marker)
    sys.exit(0)

node = Path("/etc/cube-push/node").read_text().strip()
assert re.fullmatch("[a-z0-9]{1,16}", node)
cmd = [
    "/usr/bin/ssh",
    "-T",
    "-F",
    "/dev/null",
    "-oBatchMode=yes",
    "-oIdentitiesOnly=yes",
    "-oStrictHostKeyChecking=yes",
    "-oUserKnownHostsFile=/etc/cube-push/hosts",
    "-oServerAliveInterval=5",
    "-oServerAliveCountMax=2",
    "-oConnectTimeout=5",
    "-i",
    "/etc/cube-push/key",
    "cube-watch" + node + "@192.0.2.229",
]
with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as stream:
    try:
        while True:
            signal.alarm(25)
            msg = stream.stdout.readline(64)
            signal.alarm(0)
            if msg == b"PING\n":
                reply = b"PONG\n"
            elif re.fullmatch(rb"CHECK [0-9a-f]{16} [1-9][0-9]{0,15}\n", msg):
                serial = msg[6:-1]
                proof = audit()
                reply = (
                    proof[1].upper().encode() + b" " + serial + b" " + proof[0].encode()
                    if proof
                    else b"FAIL " + serial
                ) + b"\n"
                print("check", serial.decode(), "readback", bool(proof), flush=True)
            else:
                break
            stream.stdin.write(reply)
            stream.stdin.flush()
    finally:
        stream.terminate()
