# 当前所有者的远程访问网关

2026-12-18 起，`https://great-assistant.com/` 提供公开产品首页和 [Windows 桌面版下载](desktop-download.md)。登录后可进入科研分析或文献知识库。右上角账号菜单保留了历史实验归档、账号设置和退出登录，管理员还可进入账号管理。使用及维护说明见 [网页登录与账号设置](web-account-auth.md)。

## 实际部署边界

```text
浏览器 → HTTPS / Caddy（阿里云香港）
       → 云端 127.0.0.1:18765
       → 专用账号的反向 SSH 隧道
       → Windows 127.0.0.1:8765 / 现有 API
       → 本机数据库、文献、代码及独立 research-worker
```

本次接通的是当前所有者已有的数据和配置，没有把后端或数据库迁往云端，也没有创建空的试用库。与 `invited-trial.md` 中的独立 `8766 + FRP` 方案不同，这里复用本机 `8765`，使用受限反向 SSH，不增加 FRP 服务或公网 7000 端口。云端承担 HTTPS 和转发，当前登录保护由本机应用提供。

科研分析仍仅提供关联读取、诊断和建议。部署不启动 solver；核验不创建课题、不发起提问、不调用模型、不运行实验。真正提问时，由现有科研分析队列和独立 worker 处理。

## 服务和凭据

- 云端 Caddy 2.11.9 使用官方 Linux amd64 包，按官方 SHA-512 清单校验；由 `caddy.service` 开机启动，证书由 Caddy 自动管理。
- HTTP 自动转向 HTTPS。应用允许匿名读取官网首页、指定的官网资源、当前 EXE 和校验文件。工作区、账号、健康接口与用户文件仍需认证。正式域名沿用应用侧登录，写请求保留来源校验。
- 反向隧道使用独立 `great-tunnel` 用户和独立本机密钥；只允许远程转发到云端 `127.0.0.1:18765`。`GatewayPorts no`、`MaxSessions 0`、无密码登录、无交互终端，不能用该密钥执行云端命令。
- 云端配置在 `/etc/caddy/Caddyfile`、`/etc/caddy/great-agent.env`、`/etc/ssh/great-agent-tunnel.conf` 和对应 systemd unit。原网关哈希环境文件保留用于回退，当前应用登录不再依赖它；本机认证库、原凭据和隧道私钥使用受限 Windows ACL。
- SSH 主配置修改前副本位于 `/var/backups/great-agent-gateway/20261118T124314Z/`。修改 SSH 后已通过 `sshd -t` 并保持原管理入口可用。

## Windows 启停及维护

本机由 [Windows 服务守护](service-supervisor.md) 管理 `GREATAgent-ResearchApi`、`GREATAgent-ResearchWorker` 和 `GREATAgent-ResearchTunnel` 三个计划任务。任务以当前 Windows 用户的 InteractiveToken 和普通权限运行，仅在用户登录后运行。

使用本机私有管理入口查询状态：

```powershell
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File F:\GREAT_Agent\deploy\local\manage-research-tasks.ps1 -Action status
```

备份、迁移或升级前，先执行：

```powershell
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File F:\GREAT_Agent\deploy\local\manage-research-tasks.ps1 -Action stop
```

该入口会先让守护程序进入维护状态，再依次停止隧道、科研 Worker 和 API。确认本机 `8765` 端口关闭后再维护。旧的 `scripts/stop.ps1` 不管理这套任务及专用隧道。

完成维护后，以相同入口执行 `-Action start`。守护程序异步启动各组件。查看 [本机状态页](http://127.0.0.1:8767/) 或 `-Action status`，确认心跳已更新且三个组件均为 `healthy`。随后核验公网首页与登录页返回 200，未登录的工作区请求跳转到登录页，未登录的业务 API 返回 401。

启动包装器检查运行时数据库版本。存在排队或运行中的科研任务、未完成的模型调用记录时，科研 Worker 会拒绝自动启动，须先检查调用结果，避免重复计费。启动检查不调用模型或解算程序。

**当前可用性依赖 Windows 电脑保持开机、联网且部署用户已登录。** 云服务器可独立运行，但电脑休眠、关机或用户注销后，认证成功的页面可能返回 502。若后续需要全天候访问，应单独规划完整后端迁移或 Windows 系统服务化及计算资源迁移。

## 核验记录

2026-12-18 官网 B 版已上线。正式入口返回公开首页，首屏提供本站与 GitHub 两条安装包下载链接。安装包版本为 `v0.3.0`，校验文件为 `/downloads/SHA256SUMS.txt`。旧前端和部署核验记录保存在本机 `frontend/.releases/homepage-B-20261218-215332/`。数据库沿用原有结构与数据。

2026-11-30 网页登录切换证据位于 `outputs/web-auth-20261130/`；本机回退副本位于 `data/activations/web-account-auth-20261130/`，云端回退配置位于 `/var/backups/great-agent-gateway/web-auth-20261130T041430Z/Caddyfile.before`。当前本机及公网验证包括原账号登录、会话退出撤销、账号页面和静态资源可达、未登录 API 拒绝访问；实机任务核验确认无自动规则且原进程和权限保持不变。

以下为 2026-11-18 首次启用的历史证据，位于 `data/activations/public-gateway-20261118/`，其中 Basic Auth 和自动任务配置已由上述新方案替换：

- `public-https-verification.json`：HTTP 308；HTTPS 首页、health、API-only readiness 未认证为 401、正确认证为 200；错误密码 401；TLS 1.3，Let's Encrypt 证书校验通过。仅向不存在的探测路径发送 POST，缺失或异站 Origin 返回 403、同站 Origin 返回应用 405，未触发业务写入。
- `research-windows-tasks.json`、各角色 runtime 记录和任务定义核验：三个任务与其实际子进程身份、维护方式和会话可用性边界。
- `browser-readonly-public-gateway.json` 及桌面/移动截图：正式 Chrome 认证后页面 200、三个工作区导航与空科研课题表单正常、390px 宽度无横向溢出。全程 7 个同源 GET，页面/HTTP 错误、业务写入、模型及实验操作均为 0；不记录认证头、密码、HTML、HAR 或 trace。

API 的已有诊断标签仍可能显示 revision `0009`；此处迁移和启动依据是 SQLite `alembic_version=0010` 及实际运行 schema 校验。不要仅依据展示标签执行降级。

阿里云 Domain MCP 已加入当前客户端配置，但其 OAuth issuer/callback 兼容问题仍独立待解决；本次没有依赖该 MCP 写 DNS，现有域名解析已指向云服务器。

## 2026-12-09 连接助手设备规则已部署

2026-12-09 15:18 已完成正式部署和公网验证。实际 Caddy 配置对 `/api/v1/tool-bridge/device/*` 和 `/api/v1/connectors/device/*` 保留 Bearer Authorization，并跳过仅供浏览器的 Origin 检查；设备身份及账号权限仍由应用检查。所有其他路径保持现有会话与同源保护。不要把本文历史描述中的“移除 Authorization”继续无差别应用到设备接口。

部署证据与回退路径见 [正式部署记录](../validation/2026-12-09-great-connector-production.md)。同日 16:32 已按用户调整采用免费项目发布校验开放助手 0.1.1 下载，见 [免费发行验收](../validation/2026-12-09-great-connector-free-release.md)；Windows 发布者尚未验证。具体分发配置与跨机验收要求见 [连接助手部署说明](great-connector.md)。模板含试用 Basic Auth，不能整体替换当前 owner 站点配置。
