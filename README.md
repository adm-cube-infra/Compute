# Cube Compute

[推荐部署 · Cube Toolkit](https://github.com/adm-cube-infra/Toolkit/blob/main/docs/compute.md) · [手动部署](Deploy.md) · [平台文档](https://github.com/adm-cube-infra/Docs)

Debian 13 的 amd64 和 arm64 管理机与计算节点可以混用。共用一份接入包，按目标节点架构选择和校验 cloudflared。

用登记时的 SSH 主机密钥核对节点身份。维护期间可单独轮换节点通信凭据和已接入的台账采集凭据。 详见[部署和维护指南](Deploy.md)。

## Cube 版本说明

在 [Cube Portal](https://github.com/adm-cube-infra/Portal) 登记新节点后，管理员在目标机器上运行接入命令。节点使用本地策略副本检查权限，向门户报告生效状态和活动 SSH 会话。

同一成员可以在一台节点上拥有 SSH 和受限 sudo，在另一台节点上仅有 SSH。公网 SSH 另行授权。节点上的资源采集器将用量交给 [Cube Usage](https://github.com/adm-cube-infra/Usage) 汇总。

## 接入已有服务器

1. 接入前清点现有账号、UID、GID、主目录和作业，保留可用的本地应急账号。新克隆的节点应在登记前生成独立的 machine-id 和 SSH 主机密钥。
2. 逐台登记。对照节点本地 `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` 的结果确认主机指纹，等待生效后再接入下一台。
3. 迁移存量账号时，超级管理员在门户按节点关联。原 UID、GID 和主目录保留，锁定的占位账号用于保留原身份。另行授予 SSH 权限后，使用新连接检查 `id`、`pwd` 和原文件。
4. 需要统计用量时，按[Toolkit 采集源管理](https://github.com/adm-cube-infra/Toolkit/blob/main/docs/usage.md)或 [Usage 手工部署](https://github.com/adm-cube-infra/Usage/blob/cube-main/Deploy.md) 配置采集。历史记录的共享在门户单独确认。

## 组件概览

计算节点接入、SSH 会话管理、节点策略同步与 sudo 授权。

| 子目录 | 内容 |
|---|---|
| [join](join/) | Debian 13 节点安装、续接及维护 |
| [agent](agent/) | 节点代理、授权结果复核与 systemd 服务 |
| [ssh](ssh/) | SSSD、内外网 SSH、登录检查、会话和任务管理 |
| [sudo](sudo/) | 受限管理命令及完整 sudo 授权配置 |

## 部署配置

使用 Python 3.11 或更高版本和 PyYAML 6。首次配置时在当前仓库运行以下命令。

```sh
python3 -m pip install 'PyYAML>=6,<7'
install -m 600 config.example.yaml config.yaml
```

编辑 [示例](config.example.yaml) 的本地副本 `config.yaml`，然后执行以下检查和生成命令。

```sh
python3 configure.py --check
python3 configure.py
python3 -m unittest test_config
```

配置必须保留示例中的字段。重复键、未知键和非法端口会导致检查失败。生成器读取当前仓库的模板，输出到全新的 `build/`。后续发布可用 `--config 文件路径 --output 新目录`。输出包含部署所需的文件，生成操作不会安装软件、改动在线服务或覆盖旧目录。请使用生成目录中的配置和代码部署。带有密钥的输出目录仅限管理员读取，禁止提交到 Git。

### 计算节点部署

将生成的 agent、join、ssh、sudo 四个子目录放在接入包的 `cube-compute/` 下。由管理端提供签发信息、CA 和节点校验程序。节点接入时登记 SSH 主机公钥并领取节点 ID、UUID 和 LDAP 配置。UUID 在门户按节点分配，也可以在登记时自行指定。节点上的 `/etc/cube-node-uuid` 记录其完整值。归档的节点不能复用原 UUID。采集器与采集凭据可在接入 Usage 时单独部署。不要将配置源文件、管理端密钥或其他节点的接入信息放进包内。

`tunnel_port` 对应 Portal 的同名端口，监听地址固定为回环地址。端口变更同时更新会话识别规则。管理节点 SSH 端口、数据库转发目标和本机采集端口分别由 `join` 下的端口设置控制。节点接入时 GPU 开关只作用于首次安装，已有采集器配置保持不变。公网域名由 Portal 和隧道管理端使用。

## 集成环境

部署前请替换示例地址、域名和节点配置，单独提供密钥、证书与环境变量。跨服务安装脚本和现场运维资料由部署环境单独管理。

相关组件包括 [Usage](https://github.com/adm-cube-infra/Usage)、[Portal](https://github.com/adm-cube-infra/Portal)、[SSO](https://github.com/adm-cube-infra/SSO)。

## 节点接入与维护

`ssh.recovery_user` 指定预检时必须存在的本地应急账号，默认值为 `user`。其余本地账号无需逐个登记。内网 SSH 仅为已获节点登录权的 `cube-compute` 成员使用门户公钥，其他本地账号沿用主机的公钥路径。外网仍需单独授权，本地账号由节点管理员手动加入 `cube-local-external`。

完整 sudo 通过 `bash cube-compute/sudo/install-full` 按本机 `/etc/cube-node` 安装。计算节点限定到对应的 `cube-full-cN` 组。管理节点由 Portal 安装并限定到 `cube-sudo-m`。完整授权保留系统 `sudo` 组成员身份。仅属于本地 `sudo` 组的账号继续遵循原有密码规则。

计算节点使用同一套安装流程。门户签发一次性令牌，安装器在认领时附带本机的 Ed25519 主机公钥。安装前确认本地应急用户可登录、系统时间已同步且 SSH 主机密钥已生成。SSSD 直接启动 NSS、PAM 和 SSH 响应器，接入时关闭这三个重复的 socket 激活单元。

接入包根目录需要包含 Portal 生成的 `bindings/node.py`、`bindings/cube-links-recover.service` 和 `bindings/cube-links-recover.timer`。安装器只为管理节点地址和指定的身份关联命令授权公钥，并保留原有 SSH 授权。接入不会自动关联本地账号。已有节点可在门户进入维护后更新组件，复核策略回执和采样后再启用。
