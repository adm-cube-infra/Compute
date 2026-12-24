"""Render a private, self-contained deployment tree without editing the checkout."""

import argparse
import ipaddress
import os
import re
import shutil
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent


class Strict(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = super().construct_mapping(node, deep)
        if len(result) != len(node.value):
            raise ValueError("duplicate YAML key")
        return result


def read(path):
    return yaml.load(path.read_text(), Loader=Strict)


def check(ok, key):
    if not ok:
        raise ValueError("Invalid setting: " + key)


def shape(cfg, example, key="config"):
    if type(example) is float:
        check(type(cfg) in (int, float), key)
        return
    check(type(cfg) is type(example), key)
    if isinstance(cfg, dict):
        check(cfg.keys() == example.keys(), key + " (missing or unknown fields)")
        for k, v in example.items():
            shape(cfg[k], v, key + "." + k)
    elif isinstance(cfg, str):
        check(not any(ord(x) < 32 for x in cfg), key)
        if key.endswith("_file") and cfg:
            check(Path(cfg).is_absolute(), key)
    elif type(cfg) is int:
        check(1 <= cfg <= 65535, key)


def word(value):
    check(re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", value), "identifier")
    return value


def path(value):
    check(
        re.fullmatch(r"(/[a-zA-Z0-9_.-]+)+", value) and ".." not in Path(value).parts,
        "absolute path",
    )
    return value


def domain(value):
    check(
        len(value) <= 235
        and all(
            re.fullmatch("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", x)
            for x in value.split(".")
        ),
        "hostname",
    )
    return value


def secret(filename):
    if not filename:
        return ""
    value = Path(filename).read_text().rstrip("\r\n")
    check(value and all(c.isprintable() for c in value), "secret file")
    return value


def write(name, text):
    target = OUT / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    target.chmod(0o600)


def edit(name, pairs):
    target = OUT / name
    data = target.read_text()
    for old in pairs:
        check(old in data, "template " + str(name) + " " + old)
    pattern = "|".join(re.escape(x) for x in sorted(pairs, key=len, reverse=True))
    target.write_text(re.sub(pattern, lambda m: str(pairs[m.group()]), data))


def envfile(name, values):
    def quote(v):
        s = str(v)
        check("'" not in s and "\\" not in s and "\n" not in s, "env file value")
        return "'" + s + "'"

    write(name, "".join(k + "=" + quote(v) + "\n" for k, v in values.items()))


def generate(cfg):
    site = cfg["site"]
    # The first render needs an address for local listeners and source ACLs.
    endpoint = site["management_ip"]
    if endpoint == "management" + site["host_suffix"] + "." + site["internal_domain"]:
        import socket
        try:
            ips = {row[4][0] for row in socket.getaddrinfo(domain(endpoint), None, socket.AF_INET)}
        except socket.gaierror as exc:
            raise ValueError("cannot resolve management hostname") from exc
        check(len(ips) == 1, "management hostname must resolve to one IPv4")
        endpoint = ips.pop()
    addr = str(ipaddress.IPv4Address(endpoint))
    check(site["transport"] in ("dns", "ip"), "site.transport")
    suffix = site["host_suffix"]
    check(re.fullmatch("(?:-[a-z0-9-]{1,24})?", suffix), "host_suffix")
    internal = domain(site["internal_domain"])
    external = domain(site["external_domain"])
    check(internal != external, "distinct domains")
    names = {
        "-test.internal.example.org": suffix + "." + internal,
        "-test.external.example.org": suffix + "." + external,
        "internal.example.org": internal,
        "external.example.org": external,
        "192.0.2.229": addr,
    }
    for item in INPUTS:
        src = ROOT / item
        check(
            not src.is_symlink() and not any(x.is_symlink() for x in src.rglob("*")),
            item,
        )
        if src.is_file():
            shutil.copy2(src, OUT / item)
        else:
            shutil.copytree(
                src,
                OUT / item,
                ignore=shutil.ignore_patterns(
                    "__pycache__",
                    ".DS_Store",
                    ".ruff_cache",
                    ".pytest_cache",
                    "*.pyc",
                    "*.key",
                    "*.pem",
                    ".env*",
                    "secrets",
                    "*.whl",
                    "*.asc",
                    "id_ed25519*",
                    "variables.env",
                ),
            )
    for f in OUT.rglob("*"):
        check(not f.is_symlink(), str(f))
        if f.is_file() and "vendor" not in f.parts:
            text = f.read_text()
            pairs = {k: v for k, v in names.items() if k in text}
            if pairs:
                edit(f, pairs)
    ldap = cfg["ldap"]
    ssh = cfg["ssh"]
    join = cfg["join"]
    port = ssh["tunnel_port"]
    check(port > 1023 and ssh["local_external_gid"] >= 1000, "SSH port or GID")
    check(
        ssh["report_seconds"] < 20 and ssh["first_report_seconds"] < 20,
        "report interval",
    )
    recovery = ssh["recovery_user"]
    check(re.fullmatch(r"[a-z_][a-z0-9_.-]{0,31}", recovery), "recovery_user")
    edit("join/install.py", {'recovery = "user"': f'recovery = "{recovery}"'})
    edit("ssh/activate", {"recovery=user": "recovery=" + recovery})
    edit(
        "ssh/sshd.conf",
        {
            "Port 2222": f"Port {port}",
            "PasswordAuthentication yes": "PasswordAuthentication "
            + ("yes" if ssh["tunnel_password_login"] else "no"),
        },
    )
    edit("join/external", {"2222": port, "31200": ssh["local_external_gid"]})
    edit(
        "ssh/connections.py",
        {"0100007F:08AE": f"0100007F:{port:04X}", "uses 2222": f"uses {port}"},
    )
    edit(
        "ssh/cube-sessions.timer",
        {
            "OnActiveSec=2": "OnActiveSec=" + str(ssh["first_report_seconds"]),
            "OnUnitActiveSec=7": "OnUnitActiveSec=" + str(ssh["report_seconds"]),
        },
    )
    check(
        re.fullmatch(r"dc=[a-zA-Z0-9-]+(,dc=[a-zA-Z0-9-]+)*", ldap["base_dn"]),
        "base_dn",
    )
    reader = ldap["reader"]
    check(
        isinstance(reader, str) and len(reader) <= 31
        and re.fullmatch(r"CUBE_[A-Z0-9]+(?:_[A-Z0-9]+)*", reader)
        and reader not in {"CUBE_STATUS_READER", "CUBE_POSIX_ROLES", "CUBE_WEB_LOGOUT"},
        "invalid Cube LDAP service name",
    )
    dn = {"dc=cube,dc=test": ldap["base_dn"], "CUBE_LDAP_READER": word(ldap["reader"])}
    directory = path(join["directory"])
    edit("ssh/activate", {"dc=cube,dc=test": ldap["base_dn"], "/root/lab/pre-cache": directory})
    host = "id" + suffix + "." + internal
    edit(
        "ssh/sssd.conf",
        {
            **dn,
            "ldaps://" + host: "ldaps://" + host + ":" + str(ldap["port"]),
            "min_id = 27": "min_id = " + str(ldap["min_uid"]),
            "entry_cache_timeout = 15": "entry_cache_timeout = "
            + str(ldap["entry_cache_seconds"]),
            "ldap_network_timeout = 3": "ldap_network_timeout = "
            + str(ldap["network_timeout_seconds"]),
        },
    )
    portal = "portal" + suffix + "." + internal
    entry = domain(join["portal_host"] or portal)
    edit("join/install.py", {"/root/lab/pre-cache": directory, portal: entry})
    mgmt_port = join["management_ssh_port"]
    edit("agent/agent.py", {'"-T",': f'"-T", "-p", "{mgmt_port}",'})
    controller = domain("management" + suffix + "." + internal)
    if site["transport"] == "ip":
        for name in ("agent/agent.py", "ssh/connections.py", "join/configure", "join/forward.service"):
            edit(name, {controller: addr})
        controller = addr
    write("join/cube-addresses.yaml", f"management: {controller}\n")
    host = controller if mgmt_port == 22 else f"[{controller}]:{mgmt_port}"
    edit(
        "join/configure",
        {
            "write_text('" + controller + " '": "write_text('" + host + " '",
            "Path('forward').read_text().replace('usage1@','usage'+c['watch']+'@')": "Path('cube-compute/join/forward.service').read_text().replace('CUSER@','usage'+c['watch']+'@')",
            "node+'\\n')\n    Path('/etc/adm-accounting/secrets/collector')": "node+'\\nADM_DB_PORT="
            + str(join["local_db_port"])
            + "\\n')\n    Path('/etc/adm-accounting/secrets/collector')",
        },
    )
    edit(
        "join/forward.service",
        {
            "/usr/bin/ssh -o": f"/usr/bin/ssh -p {mgmt_port} -o",
            "14336:127.0.0.1:PORT": str(join["local_db_port"])
            + ":127.0.0.1:"
            + str(join["usage_db_port"]),
        },
    )
    # Transform just the two accelerator tables. Preserve any other provider flags.
    edit(
        "join/services",
        {
            'false"} # NVIDIA': str(join["enable_nvidia"]).lower() + '"} # NVIDIA',
            'false"} # METAX': str(join["enable_metax"]).lower() + '"} # METAX',
        },
    )


INPUTS = ["agent", "join", "ssh", "sudo"]


def main():
    global OUT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "config.yaml")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    target = (args.output or ROOT / "build").absolute()
    if any(target.resolve().is_relative_to((ROOT / item).resolve()) for item in INPUTS):
        parser.error("output in source tree")
    if not args.check and (target.exists() or target.is_symlink()):
        parser.error("choose a new output directory")
    try:
        cfg = read(args.config)
        if isinstance(cfg, dict) and isinstance(cfg.get("site"), dict):
            cfg["site"].setdefault("transport","ip")
        shape(cfg, read(ROOT / "config.example.yaml"))
        with tempfile.TemporaryDirectory(
            dir=None if args.check else target.parent
        ) as tmp:
            OUT = Path(tmp) / "release"
            OUT.mkdir()
            generate(cfg)
            if not args.check:
                OUT.rename(target)
    except (
        ValueError,
        TypeError,
        KeyError,
        OSError,
        yaml.YAMLError,
        RecursionError,
    ) as exc:
        parser.error(
            str(exc)
            if isinstance(exc, (ValueError, OSError))
            else "invalid YAML or configuration"
        )
    print("configuration OK" if args.check else target)


if __name__ == "__main__":
    main()
