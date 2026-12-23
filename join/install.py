"""Debian 13 amd64. Run locally as root after configuring DNS or /etc/hosts."""

import getpass, json, os, sys, secrets, subprocess, time, tarfile, urllib.request, urllib.error, shutil
from pathlib import Path

os.umask(0o077)
endpoint = "https://portal-test.internal.example.org/join/"
root = Path("/root/lab/pre-cache")


def run(*args):
    subprocess.run(args, check=True, cwd=root, timeout=900)


def post(op, **values):
    payload = json.dumps(dict(op=op, client=client, **values)).encode()
    req = urllib.request.Request(
        endpoint + "register",
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as response:
        return json.load(response)


if (
    os.getuid() != 0
    or os.uname().machine != "x86_64"
    or not Path("/etc/debian_version").read_text().startswith("13")
):
    sys.exit("需要 Debian 13 amd64 和 root")
root.mkdir(parents=True, exist_ok=True)
os.chdir(root)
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
            "/etc/adm-accounting",
            "/var/lib/misc/passwd.db",
            "/var/lib/misc/group.db",
            "/etc/ssh/sshd_config.d/60-cube.conf",
            "/etc/sudoers.d/cube-compute-admins",
            "/etc/sudoers.d/cube-full",
            "/opt/adm-accounting/current",
        )
    ):
        sys.exit("已有登录、sudo 或采集配置，请先复核")
    run(
        "tar",
        "-czf",
        str(root / "before.tgz"),
        "-C",
        "/",
        "etc/ssh",
        "etc/hosts",
        "etc/nsswitch.conf",
        "etc/pam.d",
        "etc/sudoers.d",
    )
print("预检通过，已备份本地入口。", flush=True)
for name in ("watch", "stream"):
    if not Path(name).exists():
        run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", name)
client_file = Path("client")
if not client_file.exists() or "--enroll" in sys.argv:
    client = secrets.token_hex(32)
    token = getpass.getpass("一次性令牌：").strip()
    keys = {
        name: " ".join(Path(name + ".pub").read_text().split()[:2])
        for name in ("watch", "stream")
    }
    keys["host"] = " ".join(Path("/etc/ssh/ssh_host_ed25519_key.pub").read_text().split()[:2])
    response = post("claim", token=token, keys=keys)
    del token
    client_file.write_text(client)
else:
    client = client_file.read_text().strip()
for attempt in range(90):
    try:
        config = post("fetch")
    except urllib.error.HTTPError as e:
        if e.code == 403 and "--enroll" not in sys.argv:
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
    post("report", step="packages")
    Path("config.json").write_text(json.dumps(config))
    urllib.request.urlretrieve(endpoint + "package.tgz", "package.tgz")
    with tarfile.open("package.tgz") as f:
        f.extractall(filter="data")
    print("准备组件", config["id"], flush=True)
    run("bash", "cube-compute/join/packages")
    post("report", step="identity")
    run("bash", "cube-compute/join/configure")
    post("report", step="services")
    run("bash", "cube-compute/join/services")
    run("bash", "cube-compute/join/links")
    post("report", step="verify")
    print("安装完成，请在门户核对采样与回执。")
except BaseException:
    if not Path("completed").exists():
        run("tar", "xzf", "before.tgz", "-C", "/")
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
                "cube-sessions.timer",
                "cube-forward",
                "accounting-collector",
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
