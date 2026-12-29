"""Debian 13 amd64/arm64. Run locally as root after configuring DNS or /etc/hosts."""

import getpass, json, os, sys, secrets, subprocess, time, tarfile, urllib.request, urllib.error, shutil
from pathlib import Path
from uuid import UUID
import argparse
import hashlib
import http.client
import tempfile

os.umask(0o077)
endpoint = "https://portal-test.internal.example.org/join/"
root = Path("/root/lab/pre-cache")


def run(*args):
    subprocess.run(args, check=True, cwd=root, timeout=900)


def uuid_text(value):
    parsed = UUID(value)
    if str(parsed) != value.lower() or parsed.int in (0, 2**128 - 1):
        raise ValueError("节点 UUID 格式无效")
    return str(parsed)


def identity(markers, expected):
    values = {uuid_text(path.read_text().strip()) for path in markers if path.exists()}
    if expected:
        values.add(uuid_text(expected))
    if len(values) > 1:
        raise ValueError("节点 UUID 不一致，请核对原实例，禁止复用旧接入文件。")
    return next(iter(values), None)


def remember(path, value):
    tmp = path.with_name("." + path.name + ".new")
    tmp.write_text(value + "\n")
    tmp.chmod(0o600)
    tmp.replace(path)


class ManagementHTTPS(urllib.request.HTTPSHandler):
    """Keep Host, SNI and CA validation while dialing the LAN-only IPv4 listener."""

    def https_open(self, req):
        return self.do_open(http.client.HTTPSConnection, req, context=self._context,
                            source_address=("0.0.0.0", 0))


def management_open(req, *, timeout, context=None):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                         ManagementHTTPS(context=context))
    return opener.open(req, timeout=timeout)


def post(op, **values):
    payload = json.dumps(dict(op=op, client=client, instance=instance, **values)).encode()
    req = urllib.request.Request(
        endpoint + "register",
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    with management_open(req, timeout=20) as response:
        result = json.load(response)
        received = uuid_text(result["instance"])
        if instance and instance != received:
            raise ValueError("管理端与本机 UUID 不一致")
        return result


# Use one package for all nodes. The controller never runs a guest binary.
RELEASE = "2026.12.2"
CLIENTS = {
    "amd64": (62, "758796d8fdea3c095a6899865e50a7a80b99d12d63a6e0e881ac14dcb1da51c2"),
    "arm64": (183, "4dcab96c353485a9b7f3919c2762f2875560553469460c821a696b6f16e2d947"),
}


def verify_client(path, arch):
    machine, digest = CLIENTS[arch]
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"请提供 cloudflared-linux-{arch} 普通文件")
    with path.open("rb") as f:
        header = f.read(20)
        if len(header) != 20 or header[:6] != b"\x7fELF\x02\x01" or int.from_bytes(header[18:20], "little") != machine:
            raise ValueError(f"cloudflared 与 Linux {arch} 架构不符")
        f.seek(0)
        if hashlib.file_digest(f, "sha256").hexdigest() != digest:
            raise ValueError(f"cloudflared {RELEASE} {arch} SHA256 不匹配")


def prepare_clients(folder, offline):
    folder.mkdir(parents=True, exist_ok=True)
    for arch in CLIENTS:
        target = folder / ("cloudflared-linux-" + arch)
        if target.exists() or target.is_symlink() or offline:
            verify_client(target, arch)
        else:
            url = f"https://github.com/cloudflare/cloudflared/releases/download/{RELEASE}/{target.name}"
            with tempfile.TemporaryDirectory(dir=folder) as stage:
                path = Path(stage) / target.name
                with urllib.request.urlopen(url, timeout=90) as response, path.open("xb") as output:
                    shutil.copyfileobj(response, output)
                verify_client(path, arch)
                path.replace(target)
        print(target.name, RELEASE, "SHA256 OK")


def unpack(package, arch):
    name = "cloudflared-linux-" + arch
    found = False
    with tempfile.TemporaryDirectory(dir=".") as stage:
        selected = Path(stage) / name
        with tarfile.open(package, "r|gz") as archive:
            for member in archive:
                member_name = member.name.removeprefix("./")
                if member_name == name:
                    if found or not member.isfile():
                        raise ValueError(f"接入包中 {name} 重复或类型错误")
                    with archive.extractfile(member) as source, selected.open("xb") as output:
                        shutil.copyfileobj(source, output)
                    verify_client(selected, arch)
                    found = True
                elif member_name != "cloudflared" and not member_name.startswith("cloudflared-linux-"):
                    archive.extract(member, filter="data")
        if not found:
            raise ValueError(f"接入包缺少 {name}，请重新发布双架构接入包")
        selected.replace("cloudflared")


parser = argparse.ArgumentParser()
mode = parser.add_mutually_exclusive_group()
mode.add_argument("--enroll", action="store_true")
mode.add_argument("--adopt", action="store_true", help="核验并记录升级前已登记节点的 UUID")
mode.add_argument("--prepare-clients", type=Path, metavar="DIR", help="为接入包准备两种架构的 cloudflared")
parser.add_argument("--offline", action="store_true", help="仅检查已有二进制，禁止下载")
parser.add_argument("--instance", type=uuid_text, help="指定 IAM 登记时显示的完整 UUID")
args = parser.parse_args()
if args.prepare_clients:
    if args.instance:
        parser.error("准备接入包时不能指定节点 UUID")
    prepare_clients(args.prepare_clients, args.offline)
    sys.exit(0)
if args.offline:
    parser.error("--offline 仅与 --prepare-clients 一起使用")
arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(os.uname().machine)
if (
    os.getuid() != 0
    or arch is None
    or Path("/etc/debian_version").read_text().split(".")[0].strip() != "13"
):
    sys.exit("需要 Debian 13 amd64 或 arm64 和 root")
root.mkdir(parents=True, exist_ok=True)
os.chdir(root)
local = Path("/etc/cube-node-uuid")
cache = root / "instance"
bindings = Path("/var/lib/cube-bindings")
marker = bindings / "instance"
client_file = root / "client"
instance = identity((local, cache, marker), args.instance)
host_key = " ".join(Path("/etc/ssh/ssh_host_ed25519_key.pub").read_text().split()[:2])
if args.adopt:
    if not args.instance:
        parser.error("--adopt 时需指定 --instance 以核对门户登记值")
    client = Path("/etc/cube-telemetry").read_text().strip()
    if client != client_file.read_text().strip():
        sys.exit("安装缓存与节点凭据不一致")
    node = Path("/etc/cube-node").read_text().strip()
    result = post("identity", id=node, host=host_key)
    if result["id"] != node:
        sys.exit("节点 ID 不一致")
    bindings.mkdir(mode=0o700, exist_ok=True)
    if not marker.exists():
        if (bindings / "undo").exists():
            sys.exit("请先完成原节点的身份关联事务")
        records = {p: json.loads(p.read_text()) for p in bindings.glob("*.json")}
        if any(r.get("instance", instance) != instance for r in records.values()):
            sys.exit("发现其他节点的绑定记录")
        legacy = subprocess.check_output(["sss_override", "user-find"], text=True)
        overrides = {a[0].split("@")[0]: a for a in (s.split(":") for s in legacy.splitlines())}
        remember(bindings / "legacy-overrides", json.dumps(dict(instance=instance, overrides=overrides)))
        for path, record in records.items():
            remember(path, json.dumps(dict(record, instance=instance)))
    for path in (marker, cache, local):
        remember(path, instance)
    print("已核对节点", node, instance)
    sys.exit(0)
if client_file.exists() and not cache.exists():
    sys.exit("请先通过 --adopt --instance UUID 核验原节点")
if not client_file.exists() and any(path.exists() for path in (
    local, marker, Path("/etc/cube-node"), Path("/etc/cube-telemetry"),
    Path("/var/lib/cube-replica"), bindings, Path("/etc/adm-accounting"),
    Path("/var/lib/adm-accounting"), Path("/var/lib/sss/db/sssd.ldb"),
    *Path("/var/lib/sss/db").glob("cache_*.ldb"),
)):
    sys.exit("发现已有节点、身份覆盖或采集数据，请先核对并隔离原实例。")
if client_file.exists() and Path("completed").exists() and not all(
    path.is_file() for path in (local, marker)
):
    sys.exit("缺少 UUID 记录，请先用 --adopt 核对原节点")

run("sshd", "-t")
run("visudo", "-c")
if (
    subprocess.check_output(
        ["timedatectl", "show", "--value", "-p", "NTPSynchronized"]
    ).strip()
    != b"yes"
):
    sys.exit("请先同步系统时间")
recovery = "user"
if not any(x.startswith(recovery + ":") for x in Path("/etc/passwd").read_text().splitlines()):
    sys.exit("未找到本地应急用户 " + recovery)
if not Path("before.tgz").exists():
    if any(
        Path(x).exists()
        for x in (
            "/etc/cube-node",
            "/etc/sssd/sssd.conf",
            "/var/lib/misc/passwd.db",
            "/var/lib/misc/group.db",
            "/etc/ssh/sshd_config.d/60-cube.conf",
            "/etc/sudoers.d/cube-compute-admins",
            "/etc/sudoers.d/cube-full",
        )
    ):
        sys.exit("已有登录或 sudo 配置，请先复核")
    run(
        "tar",
        "-czf",
        str(root / "before.tgz"),
        "-C",
        "/",
        "etc/ssh",
        "etc/nsswitch.conf",
        "etc/pam.d",
        "etc/sudoers.d",
    )
print("预检通过，已备份本地入口。", flush=True)
for name in ("watch", "stream"):
    if not Path(name).exists():
        run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", name)
if not client_file.exists() or args.enroll:
    client = secrets.token_hex(32)
    token = getpass.getpass("一次性令牌：").strip()
    keys = {
        name: " ".join(Path(name + ".pub").read_text().split()[:2])
        for name in ("watch", "stream")
    }
    keys["host"] = host_key
    previous = client_file.read_text().strip() if client_file.exists() else ""
    response = post("claim", token=token, keys=keys, previous=previous)
    del token
    instance = response["instance"]
    remember(cache, instance)
    remember(client_file, client)
else:
    client = client_file.read_text().strip()
for attempt in range(90):
    try:
        config = post("fetch")
    except urllib.error.HTTPError as e:
        if e.code == 403 and not args.enroll:
            sys.exit("节点凭据已失效，重新签发令牌后执行 python3 /root/cube-join.py --enroll")
        if e.code in (502, 503, 504):
            time.sleep(2)
            continue
        raise
    if config["phase"] == "installing":
        break
    if config["phase"] not in ("claimed", "prepared"):
        sys.exit("门户状态 " + config["phase"])
    time.sleep(2)
else:
    sys.exit("管理端尚未准备好，重新执行命令继续")
try:
    print("节点实例", config["id"], instance, flush=True)
    bindings.mkdir(mode=0o700, exist_ok=True)
    remember(marker, instance)
    remember(local, instance)
    post("report", step="packages")
    Path("config.json").write_text(json.dumps(config))
    with management_open(endpoint + "package.tgz", timeout=90) as response, open("package.tgz", "wb") as out:
        shutil.copyfileobj(response, out)
    unpack("package.tgz", arch)
    print("准备组件", config["id"], arch, "cloudflared", RELEASE, flush=True)
    run("bash", "cube-compute/join/packages")
    post("report", step="identity")
    run("bash", "cube-compute/join/configure")
    post("report", step="services")
    run("bash", "cube-compute/join/services")
    run("bash", "cube-compute/join/links")
    post("report", step="verify")
    print("安装完成，请在门户核对策略回执。")
except BaseException:
    if not Path("completed").exists():
        run("tar", "xzf", "before.tgz", "--exclude=etc/hosts", "-C", "/")
        for path in (
            "/etc/ssh/sshd_config.d/60-cube.conf",
            "/etc/sudoers.d/cube-compute-admins",
            "/etc/sudoers.d/cube-full",
        ):
            Path(path).unlink(missing_ok=True)
        subprocess.run(
            [
                "systemctl",
                "disable",
                "--now",
                "cube-agent",
                "cube-addresses.timer",
                "cube-sessions.timer",
                *(["cube-forward", "accounting-collector"] if config.get("collector") else []),
            ],
            capture_output=True,
        )
        run("sshd", "-t")
        run("systemctl", "reload", "ssh")
    post("report", step="failed")
    raise
finally:
    Path("config.json").unlink(missing_ok=True)
Path("completed").touch()
