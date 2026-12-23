# Cube Compute 安装与节点接入

[SSO 首装](https://github.com/adm-cube-infra/SSO/blob/main/Deploy.md) 已在 M 上生成 `/root/lab/cube-compute`，并由 [Portal](https://github.com/adm-cube-infra/Portal/blob/main/Deploy.md) 安装管理端和接入定时器。以下步骤使用 root Bash。若只下载了本仓库，先回到上述两份指南。一个站点仅需安装一次管理端。

## 1. 在 M 启用管理节点身份

会修改 PAM、NSS、SSSD、sudo 和 SSH。通过本地控制台或独立维护通道操作，保留当前 root 连接。先在新会话确认应急账号能本地登录。已有 SSSD 或其他身份源时先备份并人工合并，以下首装命令针对干净的管理机。确认 `/etc/cube-policy/nodes.json`、`/root/lab/reader` 和 `/usr/local/share/ca-certificates/cube.crt` 已安装。

```bash
cd /root/lab
source ./site
test ! -s /etc/sssd/sssd.conf
sshd -t
visudo -c
systemctl start cube-roles
set -euo pipefail
cd /root/lab; umask 077
test -f m-ssh-before.tar || tar cf m-ssh-before.tar -C / etc/{sssd,pam.d,ssh,nsswitch.conf,sudoers.d}
install -d -m755 /usr/local/lib/cube-node
install -m644 cube-compute/ssh/{connections,replica}.py cube-portal/policy/nodeproof.py /usr/local/lib/cube-node/
install -m755 cube-compute/ssh/ssh-check /usr/local/sbin/cube-ssh
install -m644 cube-compute/agent/agent.py /usr/local/lib/cube-agent.py
install -m644 cube-compute/agent/cube-local-proof.service /etc/systemd/system/
install -d -m700 pre-cache
cp -r cube-compute pre-cache/
echo m >/etc/cube-node
python3 - <<'PY'
from pathlib import Path
import json
Path('/etc/cube-telemetry').write_text(json.load(open('/etc/cube-policy/nodes.json'))['m'])
Path('/etc/sssd/sssd.conf').write_text(Path('cube-compute/ssh/sssd.conf').read_text().replace('@NODE@','m')+'\nldap_default_authtok = '+Path('reader').read_text().strip()+'\n')
PY
nginx -t;systemctl reload nginx
for responder in nss pam ssh;do systemctl disable --now sssd-$responder.socket || true;done
systemctl daemon-reload
systemctl enable --now sssd
systemctl restart sssd
python3 -I /usr/local/lib/cube-node/replica.py
python3 - <<'PY'
from pathlib import Path
for name in ['sshd','sudo','sudo-i']:
    p=Path('/etc/pam.d/'+name)
    s=p.read_text()
    if 'cube-ssh' not in s:
        s+='\naccount required pam_exec.so quiet '+('' if name=='sshd' else 'seteuid ')+'/usr/local/sbin/cube-ssh\n'
        if name!='sshd':s+='session optional pam_exec.so quiet seteuid /usr/bin/python3 -I /usr/local/lib/cube-node/connections.py mark\n'
        p.write_text(s)
p=Path('/etc/pam.d/common-session')
if 'pam_mkhomedir.so' not in p.read_text():
    with p.open('a') as f:f.write('\nsession optional pam_mkhomedir.so\n')
PY
bash cube-compute/ssh/pam-password
bash cube-compute/ssh/activate
bash cube-compute/sudo/install-full
install -m644 cube-compute/ssh/ssh.conf /etc/ssh/sshd_config.d/60-cube.conf
bash cube-compute/join/local-account
sshd -t
visudo -c >/dev/null
systemctl reload ssh
systemctl restart cube-push
systemctl start cube-local-proof.service
getent passwd akadmin
systemctl is-active ssh sssd cube-push
```

另开终端以 akadmin 登录管理 IP，核对 `id`、`sudo -n id -u`。若身份查不到，先检查 LDAP 的 636 证书、reader 密码和策略回执。恢复时在本地控制台还原 `m-ssh-before.tar`，核对新增的 `60-cube.conf`、sudo 和 PAM 文件，验证 `sshd -t`、`visudo -c` 后再重新加载 SSH。

## 2. 在 M 发布安装器

本版本安装器会安装回环 SSH 入口和 Tunnel 客户端，即使暂时不发布外网也需要 cloudflared 的目标平台二进制。将从发行方取得并验证的 Linux amd64 文件装到 `/usr/bin/cloudflared`，权限 0755。接入包仅放公有材料，绝不放接入令牌、私钥或数据库密码。

```bash
cd /root/lab
source ./site
set -euo pipefail
/usr/bin/cloudflared --version
dir=$(mktemp -d)
mkdir "$dir/collector"
cp -r cube-compute cube-portal/bindings "$dir/"
cp cube-portal/policy/nodeproof.py /usr/bin/cloudflared "$dir/"
cp ca.crt "$dir/cube.crt"
install -d -m755 /usr/local/share/cube-join
tar -C "$dir" -czf "$dir/package.tgz" cube-compute bindings nodeproof.py cloudflared cube.crt collector
install -m644 "$dir/package.tgz" /usr/local/share/cube-join/
install -m644 cube-compute/join/install.py /usr/local/share/cube-join/
curl -fsS "https://$PORTAL/join/install.py" | cmp - cube-compute/join/install.py
curl -fsS "https://$PORTAL/join/package.tgz" | cmp - "$dir/package.tgz"
systemctl is-active cube-enroll.timer
```

这是无台账依赖的接入包。采集组件可在 [Usage 部署](https://github.com/adm-cube-infra/Usage/blob/main/Deploy.md) 时另装。修改节点模板后重新生成并发布接入包，已接入节点按维护流程升级。

## 3. 逐台接入计算节点

1. 配置固定地址、内网 DNS、时间同步和软件源。先核对管理机预留用户名与 UID 清单。每台节点保留一条独立控制台或 root 连接。确认节点能信任门户 HTTPS 证书并能访问 M 的 22、443、636 端口。管理机也需要能访问节点的 SSH 端口。
2. 在节点上检查环境。已有 SSSD、本地 passwd.db、group.db、Cube sudo 或 SSH 配置时安装器会停止。保留原配置，先解决冲突再继续。

```bash
apt-get update
apt-get install -y python3 ca-certificates openssh-server sudo
timedatectl show -p NTPSynchronized --value
sshd -t
visudo -c
getent -s files passwd user
```

3. 超级管理员依次打开 **授权管理 → 计算节点接入**，填写节点标题和真实 IP，登记并签发令牌。复制页面命令到该节点以 root 执行，按提示输入令牌。若页面只展示下载与预检命令，预检完成后执行 `python3 /root/cube-join.py --enroll`。不要将令牌放在命令行或共享脚本中。
4. 核对门户显示的主机指纹与 `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`，等待核验结束，点击 **确认启用**。看到已生效再接入下一台。取消只撤销 IAM 记录，已安装文件由节点管理员核查。失败时查 `journalctl -u cube-enroll` 和节点 `/root/lab/pre-cache/before.tgz`。
5. 在节点检查 `systemctl is-active ssh sssd cube-agent cube-sessions.timer`。分别验证原有账号、公钥、任务、统一账号、sudo。只授予节点 SSH 的普通用户应能登录但无完整 sudo。公网权限需另行授予，保留 2222 在回环地址。
