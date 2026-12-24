# Cube Compute 计算节点接入

仅在接入计算节点时需要本仓库。请先完成 [Portal](https://github.com/adm-cube-infra/Portal/blob/main/Deploy.md) 安装与管理节点验收。管理机 SSH 与策略回执由 Portal 内置。无须在管理机再次安装 SSSD、PAM 或 sudo 组件。

首装时确认 `ldap.reader` 与 SSO、Portal、Compute 三端一致，默认为 `CUBE_LDAP_READER`。自定义名称用 `CUBE_` 开头，后接大写英文字母或数字，允许用单个下划线分段，总长不超过 31。其余三个内置服务账号名称不可复用。旧环境的账号、策略和节点绑定不会随配置文件自动迁移。

采用 dns 模式时，在 M、每台计算节点和独立 Web 主机解析 `management${SUFFIX}.${IN}` 到 M 内网地址，计算节点还要解析 `id${SUFFIX}.${IN}`。接入前从各机用 getent ahostsv4 核对解析。管理域名用于 SSH 和 HTTPS 机器接口，由内部 CA 签发证书，不对公网暴露。M 必须能解析各台计算节点登记的完整域名。

Portal 与 Compute 的 config.yaml 使用相同的 `site.transport`。新示例为 `dns`，计算节点和管理机用内网域名连接。选 `ip` 时，SSH、节点上报和业务退出使用已配置的管理 IP 或登记的节点 IP，旧配置缺省按 ip 处理。认证、门户、LDAPS 和业务站点仍使用证书覆盖的域名。独立 Web 的 SSH 目标由 web_trust 单独指定。切换后须重新渲染、安装并刷新主机密钥条目，详见 [Portal 网络维护](https://github.com/adm-cube-infra/Portal/blob/main/Deploy.md)。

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

这是无台账依赖的接入包。采集组件可在 [Usage 部署](https://github.com/adm-cube-infra/Usage/blob/cube-main/Deploy.md) 时另装。修改节点模板后重新生成并发布接入包，已接入节点按维护流程升级。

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

## 在役节点变更

保留本地运维入口。在门户进入维护，等待策略生效。跨机连接使用稳定内网域名，逐台检查 DNS 或 hosts 与登记 IP、来源限制是否一致。重装或换机应重新登记。

“轮换通信与采集凭据”更新推送 SSH 密钥和节点令牌。按 Usage 参考步骤安装过采集端的节点同时更新实时转发密钥和数据库密码。核对维护事件，再启用。查看 cube-agent、cube-forward 和 accounting-collector 的日志，核对策略回执、快照和数据库采样时间。未安装台账时只检查 cube-agent。保留 /root/lab/pre-cache 状态目录。

升级时先从当前 Portal 重新生成接入包，确保节点上的 /usr/local/sbin/cube-links-node 来自该包的 bindings/node.py。节点重装后不要把新主机公钥覆盖到旧记录。管理入口变更另见 [Portal 网络设置](https://github.com/adm-cube-infra/Portal/blob/main/Deploy.md)。

## 网络配置

新接入节点自动安装 /etc/cube-addresses.yaml、cube-addresses.service 和 cube-addresses.timer。DNS 模式的 management 字段为固定管理内网域名，各主机名只应返回一个 IPv4。保持原主机公钥，换 IP 时更新网卡及对应 A 记录。管理机检查新计算地址，节点定时检查管理地址。检查间隔约一分钟，受本机 DNS 缓存影响。只在开发环境手动更新 hosts。查看 `journalctl -u cube-addresses -n 40`。旧配置备份在 /var/backups/cube-addresses，仅限 root。

已有节点先完成 [Portal 端升级](https://github.com/adm-cube-infra/Portal/blob/main/Deploy.md)。将本版渲染好的 cube-compute 目录送到目标机，在该目录执行 `apt-get install -y python3-yaml && bash join/install-addresses`。重复安装保留已有运行配置。立即应用时用 `systemctl start cube-addresses.service`。更换域名、重装和跨网段不在此流程内。
