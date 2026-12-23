# Cube Compute

计算节点接入、SSH 会话管理、节点策略同步与 sudo 授权。

| 子目录 | 内容 |
|---|---|
| [join](join/) | Debian 13 节点安装、续接及维护 |
| [agent](agent/) | 节点代理、授权结果复核与 systemd 服务 |
| [ssh](ssh/) | SSSD、内外网 SSH、登录检查、会话和任务管理 |
| [sudo](sudo/) | 受限管理命令及完整 sudo 授权配置 |

## 集成环境

部署前请替换示例地址、域名和节点配置，单独提供密钥、证书与环境变量。跨服务安装脚本和现场运维资料由部署环境单独管理。

相关组件包括 [Usage](https://github.com/adm-cube-infra/Usage)、[Portal](https://github.com/adm-cube-infra/Portal)、[SSO](https://github.com/adm-cube-infra/SSO)。
