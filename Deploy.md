# Cube Compute 计算节点接入

仅在接入计算节点时需要本仓库。请先完成 [Portal](https://github.com/adm-cube-infra/Portal/blob/main/Deploy.md) 安装与管理节点验收。管理机 SSH 与策略回执由 Portal 内置。无须在管理机再次安装 SSSD、PAM 或 sudo 组件。

首装时确认 `ldap.reader` 与 SSO、Portal、Compute 三端一致，默认为 `CUBE_LDAP_READER`。自定义名称用 `CUBE_` 开头，后接大写英文字母或数字，允许用单个下划线分段，总长不超过 31。其余三个内置服务账号名称不可复用。旧环境的账号、策略和节点绑定不会随配置文件自动迁移。

采用 dns 模式时，在 M、每台计算节点和独立 Web 主机解析 `management${SUFFIX}.${IN}` 到 M 内网地址，计算节点还要解析 `id${SUFFIX}.${IN}`。接入前从各机用 getent ahostsv4 核对解析。管理域名用于 SSH 和 HTTPS 机器接口，由内部 CA 签发证书，不对公网暴露。M 必须能解析各台计算节点登记的完整域名。

Portal 与 Compute 的 config.yaml 使用相同的 `site.transport`。新示例为 `dns`，计算节点和管理机用内网域名连接。选 `ip` 时，SSH、节点上报和业务退出使用已配置的管理 IP 或登记的节点 IP，旧配置缺省按 ip 处理。认证、门户、LDAPS 和业务站点仍使用证书覆盖的域名。独立 Web 的 SSH 目标由 web_trust 单独指定。切换后须重新渲染、安装并刷新主机密钥条目，详见 [Portal 网络维护](https://github.com/adm-cube-infra/Portal/blob/main/Deploy.md)。

SSH 密码认证先用节点本地策略检查授权。未获授权时，PAM 直接按失败路径延迟返回，跳过本地和 LDAP 密码校验。因此目录侧不会记录这类密码尝试，排查时查看节点的 SSH 失败日志。已授权用户仍走原密码栈。密钥登录和密码登录均保留 account 阶段复核。外网入口的 `/etc/pam.d/cube-external` 须继续包含 `@include sshd`。

升级时保留本地控制台和已登录的维护会话，先更新管理节点，再逐台更新计算节点。检查 `/etc/pam.d/sshd` 中的 `pam_faildelay.so` 和 `auth requisite pam_exec.so quiet /usr/local/sbin/cube-ssh` 均位于 `@include cube-auth` 前。分别验证应急账号、已授权账号和未授权测试账号。对同一未授权账号，在同一入口用相同客户端分别提交正确和错误密码，两次均应延迟提示拒绝，重试次数和最终断开方式相同。已启用外网时也要在外网入口复核。

## 1. 在管理机准备计算节点模板

使用 M 上的 root Bash。沿用站点配置，核对 LDAP、管理机 SSH 端口和回环隧道端口与 Portal 一致。`ssh.recovery_user` 对应目标计算节点已有的本地维护账号，首轮接入请先确认该账号可登录。

```bash
set -euo pipefail
cd /root/lab
source ./site
umask 077
git clone https://github.com/adm-cube-infra/Compute.git src/Compute
cp src/Compute/config.example.yaml src/Compute/config.yaml
python3 - <<'PY'
from pathlib import Path
import os,yaml
f = Path("src/Compute/config.yaml")
cfg = yaml.safe_load(f.read_text())
cfg["site"].update(management_ip=os.environ.get("MGMT",os.environ["M"]), internal_domain=os.environ["IN"],
                   external_domain=os.environ["OUT"], host_suffix=os.environ["SUFFIX"])
f.write_text(yaml.safe_dump(cfg,allow_unicode=True))
PY
editor src/Compute/config.yaml
python3 src/Compute/configure.py --config "$BASE/src/Compute/config.yaml" --output "$BASE/cube-compute"
```

## 2. 在 M 发布安装器

M 与计算节点可分别使用 Debian 13 amd64 或 arm64。发布一个通用接入包，安装器按计算节点的 `uname -m` 选择 Linux amd64（x86_64）或 arm64（aarch64）文件。安装时会准备回环 SSH 入口和 Tunnel 客户端，发布外网权限仍需单独授权。接入包仅放公有材料，绝不放接入令牌、私钥或数据库密码。

`--prepare-clients` 从 [cloudflared 2026.12.2](https://github.com/cloudflare/cloudflared/releases/tag/2026.12.2) 下载两种架构的文件，核对 ELF 架构与固定的 SHA256。M 无需执行计算节点的二进制，也不会覆盖管理机的 Tunnel 服务。已有文件校验失败时会停止。若 M 无法访问 GitHub，先在联网的 Python 3.11+ 主机运行 `python3 join/install.py --prepare-clients clients`，将 clients 目录内两个原名文件送到 M 的 `/root/lab/clients`，执行 `export CLIENT_CACHE=/root/lab/clients` 后按下文发布。

```bash
cd /root/lab
source ./site
set -euo pipefail
dir=$(mktemp -d)
if [[ -n ${CLIENT_CACHE:-} ]]; then
    cp "$CLIENT_CACHE"/cloudflared-linux-{amd64,arm64} "$dir/"
    python3 cube-compute/join/install.py --prepare-clients "$dir" --offline
else
    python3 cube-compute/join/install.py --prepare-clients "$dir"
fi
mkdir "$dir/collector"
cp -r cube-compute cube-portal/bindings "$dir/"
cp cube-portal/policy/nodeproof.py "$dir/"
cp ca.crt "$dir/cube.crt"
install -d -m755 /usr/local/share/cube-join
tar -C "$dir" -czf "$dir/package.tgz" cube-compute bindings nodeproof.py cloudflared-linux-amd64 cloudflared-linux-arm64 cube.crt collector
install -m644 "$dir/package.tgz" /usr/local/share/cube-join/
install -m644 cube-compute/join/install.py /usr/local/share/cube-join/
curl -4 --noproxy '*' -fsS "https://$PORTAL/join/install.py" | cmp - cube-compute/join/install.py
curl -fsS "https://$PORTAL/join/package.tgz" | cmp - "$dir/package.tgz"
systemctl is-active cube-enroll.timer
rm -rf -- "$dir"
```

节点在本地重新校验所选文件的架构及 SHA256。切换版本时，核对发行方的两份摘要后同步更新 `join/install.py` 里的 `RELEASE` 与 `CLIENTS`，重新渲染，并在无接入任务时一并发布安装器和压缩包。若节点保留旧版安装器，请重新从门户下载。仅用于管理机自身的 cloudflared 另按本机架构安装。

这是无台账依赖的接入包。采集组件可在 [Usage 部署](https://github.com/adm-cube-infra/Usage/blob/cube-main/Deploy.md) 时另装。修改节点模板后重新生成并发布接入包，已接入节点按维护流程升级。

## 3. 逐台接入计算节点

直连 SSH 复用系统 sshd 和同一套 PAM 规则。安装不会改写原有监听范围。需要双栈时，先在受信网段分别放行 IPv4、IPv6，再用 `sshd -T | grep -E '^(addressfamily|listenaddress) '` 检查配置，`ss -lntp` 核对实际监听。保留控制台，分别用 `ssh -4`、`ssh -6` 验证授权成功和无授权拒绝。地址变化后重新测试。Tunnel 专用 sshd 保持监听 127.0.0.1，禁止把 2222 暴露给主机网络。LDAPS、策略下发和注册仍需内网 IPv4。

1. 配置固定地址、内网 DNS、时间同步和软件源。先核对管理机预留用户名与 UID 清单。每台节点保留一条独立控制台或 root 连接。确认节点能信任门户 HTTPS 证书并能访问 M 的 22、443、636 端口。管理机也需要能访问节点的 SSH 端口。
2. 在节点上检查环境。已有 SSSD、本地 passwd.db、group.db、Cube sudo 或 SSH 配置时安装器会停止。保留原配置，先解决冲突再继续。

```bash
uname -m
apt-get update
apt-get install -y python3 ca-certificates openssh-server sudo
timedatectl show -p NTPSynchronized --value
sshd -t
visudo -c
getent -s files passwd user
```

3. 超级管理员依次打开 **授权管理 → 应用管理 → 计算节点接入**，填写节点名称和自选内网完整域名，核对管理机解析出的唯一 IPv4。外网 SSH 可指定同一 Cloudflare 区域内的另一个域名，也可等开通时填写。按需填写完整的节点 UUID，留空由门户分配。登记并签发令牌。复制页面命令到该节点以 root 执行，按提示输入令牌。手动执行时用 `python3 /root/cube-join.py --enroll --instance <门户显示的完整UUID>`，将尖括号连同内容一起替换。不要将令牌放在命令行或共享脚本中。
4. 核对门户显示的主机指纹与 `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`，等待核验结束，点击 **确认启用**。看到已生效再接入下一台。取消只撤销 IAM 记录，已安装文件由节点管理员核查。失败时查 `journalctl -u cube-enroll` 和节点 `/root/lab/pre-cache/before.tgz`。
5. 用 root 执行 `cat /etc/cube-node /etc/cube-node-uuid`，逐项核对短编号与完整 UUID。在节点检查 `systemctl is-active ssh sssd cube-agent cube-sessions.timer`。执行 `/usr/local/lib/cube-node/cloudflared --version` 确认目标程序可运行。分别验证原有账号、公钥、任务、统一账号、sudo。只授予节点 SSH 的普通用户应能登录但无完整 sudo。公网权限需另行授予，保留 2222 在回环地址。

## 身份核验、续接和移除

同名本地成员保留原登录方式，节点不会向其发放同名 Cube ID 的组权限或公钥。停机时先核对账号归属、附加组及任务，再由超级管理员逐台关联。原 UID、主组 GID、家目录和 Shell 均沿用。自定义目录请先检查挂载、属主和路径，关联不迁移文件。关联后用新 SSH 会话核对 `id`、`getent passwd`、`pwd` 和实际 Shell。

站点共用的 `config.yaml` 不填节点 UUID。接入时门户将 UUID 绑定到这台主机。节点策略、SSH 账号关联数据和 Usage 采样均需匹配该 UUID。短编号用于显示、命令和账号命名。不要在克隆镜像中保留已接入节点的凭据、主机密钥、采集队列、SSSD 缓存或身份关联数据。

- 安装中断且已领取凭据时，在原节点重新运行 `python3 /root/cube-join.py`。如果门户重新签发了令牌，用上节的 `--enroll --instance` 命令。重新接入已脱离的原节点要求保留原客户端凭据和原 SSH 主机密钥。不要把凭据复制给替换机。
- 从未记录 UUID 的早期版本升级时，先在 M 按 Portal 的升级流程导入在役节点并核对编号、地址和主机指纹。按第 2 节发布新版安装包，节点下载新版安装器，执行 `python3 /root/cube-join.py --adopt --instance <原记录完整UUID>`。它会验证管理端的登记记录、本机缓存与当前凭据，首次核验时会将既有绑定记录标记为本实例，并在本机保存原有 SSSD 覆盖用于比对，先确认其归属、完成未结束的关联操作。随后按在役维护流程同时升级 `nodeproof.py`、`replica.py`、`connections.py` 和 `bindings/node.py`。已接入 Usage 的节点还需按 Usage 指南核对历史编号与 UUID 映射。
- 脱离和永久归档时，门户逐一通知已接入的 Usage，按台账实例和计算节点的两个 UUID 校验目标。脱离时暂停转发、锁定写入账号，原节点重新接入并启用后恢复。归档后旧记录保留，旧采集凭据不再恢复。每个 Usage 主机都应安装本版 Portal 的 Web 信任组件和 Usage 的 `scripts/node_lifecycle.py`。如操作未完成，核对主机可达性、实例凭据和 `applications.json` 的映射，修复后重试。
- 替换或重装时先脱离并归档旧记录。永久归档或取消首次接入后可按原标题、IP 重新登记，使用新的 UUID、节点编号和权限组。先更新新标签的内网解析。不要从旧实例复制 `/root/lab/pre-cache`、`/etc/cube-*`、`/var/lib/cube-*` 或台账数据。

## 在役节点变更

保留本地运维入口。在门户进入维护，等待策略生效。跨机连接使用稳定内网域名，逐台检查 DNS 或 hosts 与登记 IP、来源限制是否一致。重装或换机应重新登记。

“轮换通信与采集凭据”更新推送 SSH 密钥和节点令牌。按 Usage 参考步骤安装过采集端的节点同时更新实时转发密钥和数据库密码。核对维护事件，再启用。查看 cube-agent、cube-forward 和 accounting-collector 的日志，核对策略回执、快照和数据库采样时间。未安装台账时只检查 cube-agent。保留 /root/lab/pre-cache 状态目录。

升级时先从当前 Portal 重新生成接入包，确保节点上的 /usr/local/sbin/cube-links-node 来自该包的 bindings/node.py。节点重装后不要把新主机公钥覆盖到旧记录。管理入口变更另见 [Portal 网络设置](https://github.com/adm-cube-infra/Portal/blob/main/Deploy.md)。

## 网络配置

新接入节点自动安装 /etc/cube-addresses.yaml、cube-addresses.service 和 cube-addresses.timer。DNS 模式的 management 字段为固定管理内网域名，各主机名只应返回一个 IPv4。保持原主机公钥，换 IP 时更新网卡及对应 A 记录。管理机检查新计算地址，节点定时检查管理地址。检查间隔约一分钟，受本机 DNS 缓存影响。只在开发环境手动更新 hosts。查看 `journalctl -u cube-addresses -n 40`。旧配置备份在 /var/backups/cube-addresses，仅限 root。

已有节点先完成 [Portal 端升级](https://github.com/adm-cube-infra/Portal/blob/main/Deploy.md)。将本版渲染好的 cube-compute 目录送到目标机，在该目录执行 `apt-get install -y python3-yaml && bash join/install-addresses`。重复安装保留已有运行配置。立即应用时用 `systemctl start cube-addresses.service`。更换域名、重装和跨网段不在此流程内。
