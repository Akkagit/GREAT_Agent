# 当前所有者的远程访问网关

2026-11-18 启用；2026-11-30 已切换为应用网页登录。入口为 `https://great-assistant.com/login`，登录后进入现有三个工作区。首次迁移保留原账号；顶栏“账号设置”可修改或随机生成用户名和密码，并支持退出登录。多账号版本保留现有账号为管理员，通过“账号管理”创建和管理成员；所有启用账号共享资料及上传能力。当前账号以本机 `data/web_auth.db` 中的密码哈希为准，原 `deploy/local/gateway-owner-credentials.json` 仅保留首次迁移与回退用途。使用及维护说明见 [网页登录与账号设置](web-account-auth.md)。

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
- HTTP 自动转向 HTTPS；首页、静态资源及健康接口均需应用登录会话，登录页和登录提交除外。网关继续移除 `Authorization`，写请求要求 `Origin: https://great-assistant.com`。正式域名的 Basic Auth 块已移除，staging 导入保持原样。
- 反向隧道使用独立 `great-tunnel` 用户和独立本机密钥；只允许远程转发到云端 `127.0.0.1:18765`。`GatewayPorts no`、`MaxSessions 0`、无密码登录、无交互终端，不能用该密钥执行云端命令。
- 云端配置在 `/etc/caddy/Caddyfile`、`/etc/caddy/great-agent.env`、`/etc/ssh/great-agent-tunnel.conf` 和对应 systemd unit。原网关哈希环境文件保留用于回退，当前应用登录不再依赖它；本机认证库、原凭据和隧道私钥使用受限 Windows ACL。
- SSH 主配置修改前副本位于 `/var/backups/great-agent-gateway/20261118T124314Z/`。修改 SSH 后已通过 `sshd -t` 并保持原管理入口可用。

## Windows 启停及维护

Windows Task Scheduler 中注册三个隐藏任务：`GREATAgent-ResearchApi`、`GREATAgent-ResearchWorker`、`GREATAgent-ResearchTunnel`。任务以当前 Windows 用户的 InteractiveToken 和普通权限运行，无保存的登录密码；只在该用户已登录时运行。包装器等待真实子进程，避免退出 Codex 工具调用时连带结束服务。2026-11-30 已按用户要求移除登录触发、失败重试及隧道每分钟重复触发，三个任务均由用户手动启停。断网后隧道退出也需手动启动。

使用本机私有管理入口查询状态：

```powershell
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File F:\GREAT_Agent\deploy\local\manage-research-tasks.ps1 -Action status
```

备份、迁移或升级前，先执行：

```powershell
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File F:\GREAT_Agent\deploy\local\manage-research-tasks.ps1 -Action stop
```

该入口先禁用全部三个任务再停止，并核对进程创建时间、可执行文件和完整参数，仅清理本次登记的子进程。确认本机 `8765` 端口关闭后再维护。旧的 `scripts/stop.ps1` 不管理这套任务及专用隧道，不能替代该维护入口。

完成维护后，以相同入口执行 `-Action start`。启动入口先启动/核对 Worker 和 API，等待本机 readiness 连续成功，再启动/核对公网隧道，等待公网登录页连续返回200；输出 `local_ready: true` 和 `public_ready: true` 才代表启动完成。超时明确报错，不再把计划任务的启动回执视为网站已经可用。

`status` 新增 `process_running`，根据保存的PID、创建时间、可执行文件和参数核对真实子进程。计划任务显示 `Ready` 时子进程仍可能在运行，此时以已验证的 `process_running` 和HTTP就绪为准；重复 `start` 会复用它而不另起重复API。

启动包装器检查当前运行时 schema（目前0011）；存在排队/运行中的科研任务或未完成的模型调用记录时拒绝自动启动，须先检查调用结果，避免重复计费。不要通过清库或删除调用记录绕过检查。启动检查不调用模型、不启动解算程序，也不添加开机/失败自动重启规则。

**当前可用性依赖 Windows 电脑保持开机、联网且部署用户已登录。** 云服务器可独立运行，但电脑休眠、关机或用户注销后，认证成功的页面可能返回 502。若后续需要全天候访问，应单独规划完整后端迁移或 Windows 系统服务化及计算资源迁移。

## 核验记录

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
