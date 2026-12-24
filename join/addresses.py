"""Apply a management address change to an already enrolled compute node."""

import fcntl
import ipaddress
import os
import re
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path

import yaml

CONTROLLER = "management-test.internal.example.org"
AGENT = "usr/local/lib/cube-agent.py"
API = "usr/local/lib/cube-node/connections.py"
FORWARD = "etc/systemd/system/cube-forward.service"
PUSH = "etc/cube-push/hosts"
STREAM = "etc/adm-accounting/hosts"
USAGE_HOST = "etc/adm-accounting/usage-host"
AUTH = "root/.ssh/authorized_keys"
CONFIG = "etc/cube-addresses.yaml"
RESTRICTED = re.compile(
    r'(?m)^restrict,from="([^"]+)",command="/usr/local/sbin/cube-links-node" ssh-ed25519 '
)


class Settings(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        data = super().construct_mapping(node, deep)
        if len(data) != len(node.value):
            raise ValueError("duplicate setting")
        return data


def read_settings(text):
    config = yaml.load(text, Loader=Settings)
    if not isinstance(config, dict) or set(config) != {"management"}:
        raise ValueError("expected only management in /etc/cube-addresses.yaml")
    target = config["management"]
    if target == CONTROLLER:
        records = socket.getaddrinfo(target, None, socket.AF_INET, socket.SOCK_STREAM)
        addresses = {r[4][0] for r in records}
        if len(addresses) != 1:
            raise ValueError(f"{target} must resolve to exactly one IPv4 address")
        addr = addresses.pop()
    elif isinstance(target, str):
        addr = target
    else:
        raise ValueError("expected management hostname or IPv4")
    try:
        ip = ipaddress.IPv4Address(addr)
    except ValueError as exc:
        raise ValueError(f"management must be {CONTROLLER} or an IPv4 address") from exc
    if ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local or int(ip) < 2**24:
        raise ValueError("expected unicast IPv4")
    return str(ip), target


def substitute(text, pattern, allowed, target, name):
    matches = list(re.finditer(pattern, text, re.M))
    if len(matches) != 1 or matches[0][1] not in allowed:
        raise ValueError("unexpected endpoint in " + name)
    match = matches[0]
    return text[:match.start(1)] + target + text[match.end(1):]


def plan(root):
    def read(name):
        path = root / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("expected regular file " + name)
        return path.read_bytes().decode("utf-8", "surrogateescape")

    ip, target = read_settings(read(CONFIG))
    auth = read(AUTH)
    sources = {m[1] for m in RESTRICTED.finditer(auth)}
    if len(sources) != 1:
        raise ValueError("expected one Cube SSH source")
    old = str(ipaddress.IPv4Address(sources.pop()))
    allowed = {CONTROLLER, old, ip}
    replacements = {
        AGENT: r'"cube-watch"\s*\+\s*node\s*\+\s*"@([^"]+)"',
        API: r'http\.client\.HTTPSConnection\("([^"]+)"',
        PUSH: r'^(?:\[)?([a-zA-Z0-9.-]+)(?:\]:\d+)?[ \t]+ssh-ed25519 ',
    }
    forward_host = r"usage\d+@([a-zA-Z0-9.-]+)(?=['\s]|$)"
    if (root / USAGE_HOST).exists() or (root / USAGE_HOST).is_symlink():
        # An independent Usage endpoint has its own DNS name and SSH host pin.
        usage = read(USAGE_HOST).strip()
        if (usage in allowed or len(usage) > 253
                or not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", usage)):
            raise ValueError("invalid independent Usage hostname")
        substitute(read(FORWARD), forward_host, {usage}, usage, FORWARD)
        substitute(read(STREAM), replacements[PUSH], {usage}, usage, STREAM)
    elif (root / FORWARD).exists() or (root / STREAM).exists():
        replacements[FORWARD] = forward_host
        replacements[STREAM] = replacements[PUSH]
    result = {}

    def change(name, src, dst):
        if src != dst:
            result[name] = (src, dst)

    for name, pattern in replacements.items():
        raw = read(name)
        updated = substitute(raw, pattern, allowed, target, name)
        if name in (AGENT, API):
            compile(updated, name, "exec")
        change(name, raw, updated)
    change(AUTH, auth, RESTRICTED.sub(lambda m: m[0].replace(old, ip, 1), auth))
    return result


def replace(path, text):
    info = path.stat()
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        try:
            file.write(text.encode("utf-8", "surrogateescape"))
            os.fchown(file.fileno(), info.st_uid, info.st_gid)
            os.fchmod(file.fileno(), info.st_mode & 0o777)
            file.flush()
            os.fsync(file.fileno())
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def run(*args):
    subprocess.run(args, check=True, timeout=60)


def activate(root, changes):
    if FORWARD in changes:
        run("systemctl", "daemon-reload")
    units = []
    if AUTH in changes:
        units.append("sssd")
    if changes.intersection((AGENT, PUSH, AUTH)):
        units.append("cube-agent")
    if (root / FORWARD).exists() and not (root / USAGE_HOST).exists() and changes.intersection((FORWARD, STREAM, AUTH)):
        units.append("cube-forward")
    if units:
        run("systemctl", "try-restart", *units)


def apply(root):
    changes = plan(root)
    if not changes:
        return
    folder = root / "var/backups/cube-addresses"
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    backup = Path(tempfile.mkdtemp(dir=folder))
    print("Backup", backup, flush=True)
    for name in changes:
        save = backup / name
        save.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / name, save)
    written = set()
    try:
        for name, (before, after) in changes.items():
            path = root / name
            if path.is_symlink() or path.read_bytes() != before.encode("utf-8", "surrogateescape"):
                raise RuntimeError("concurrent change to " + name)
            replace(path, after)
            written.add(name)
        activate(root, written)
    except Exception:
        for name in written:
            replace(root / name, changes[name][0])
        activate(root, written)
        raise


if __name__ == "__main__":
    os.umask(0o077)
    with open("/run/cube-addresses.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        apply(Path("/"))
