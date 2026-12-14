# 连接中心与连接助手后端正式部署记录

验收时间：2026-12-09 15:18:44，北京时间。

后续变更：用户决定不购买付费代码签名证书，0.1.1 已于同日 16:32 采用免费项目发布校验开放下载，见 [新发行验收记录](2026-12-09-great-connector-free-release.md)。下文保留 15:18 首次部署时的安装器未发布状态。

正式入口：https://great-assistant.com/?workspace=connectors 。已登录用户刷新后可进入连接中心。

## 已上线范围与限制

连接中心网页、设备与服务接口、文献来源适配、第一方 MCP 工具目录及网关设备转发规则已正式部署。API、科研 Worker、隧道及原有服务守护均已恢复健康。未启动独立 GREAT 解算器，没有调用模型、创建科研任务、测试配对或读取真实 Zotero 文献。

**助手安装器尚未正式发布。** 本机没有受信任的 Windows 代码签名证书及可用私钥，也未配置正式 Ed25519 发布密钥；现有 EXE 是未签名测试包。网页安装状态为 `available:false`，用户可以继续使用原有云端、服务器及远程 MCP 入口，但首次安装本机助手还不能完成。代码签名证书与阿里云服务器的 HTTPS 证书用途不同，服务器证书不能替代安装程序签名。

因此本记录表示网站与设备后端上线，不表示整个本机助手分发链路已经开放。签名、另一台干净 Windows 安装、真实 Zotero 跨机连接及签名升级回退仍待验收。

## 发布与回退

- 本机发布目录：`data/activations/connector-20261209T070620Z`，包含待发布源码快照、构建日志及前端回退目录 `previous-dist`。
- 完整运行数据备份：`backups/connector-20261209T070620Z`，133 个文件，完整性验证通过。维护时先停受管服务再备份，随后切换并恢复守护。
- 保留 25 个旧版独有静态资源，避免已经打开的旧页面失去延迟加载文件。
- 前端 index SHA-256：`24bb3b66255356d5fbc3ee63344cbf11f661cbe9dd6cc63025a3acc7bebbdb24`。
- 构建摘要：`f1e755bf11d9485b5d7316609301d9b12bb5bb02273e1ef5f47fdff42b164678`。暂存构建与完整门禁的构建逐文件一致。
- 受检源码摘要：`c0de7a10b91a59e7a0e03cd327264e2f551015355488186d436090cac76ebf3b`，完整门禁及发布期间未变化。保留工作区已有未提交修改，未执行重置或覆盖。
- 云端 Caddy 备份：`/var/backups/great-agent-gateway/connector-20261209T071210863505Z/Caddyfile.before`。
- 原 Caddy SHA-256：`34f178d1713cdf3dfa92df6f2e8558c2927db6bbfdb70c11a48cc74a1039c92c`；新摘要：`c466c0d60ebf4406710d9d98496c7491bdca75776d6a4e52c24b8896b8ed3d89`。先验证候选再原子替换及 reload，保留原属主、权限和 staging import。

运行时回退应先进入维护模式，依据上述完整备份与源快照核对版本；不能在有新数据写入后直接覆盖数据库。网页回退目录已保留。云端配置有独立备份，设备例外仅限两个前缀，其他站点及网页登录规则保留。

## 发布门禁与正式验证

- 完整后端及脚本回归：1707 passed，5 skipped。
- 完整前端回归：46 个文件、546 passed；类型检查、lint 与生产构建全部通过。
- 门禁报告：`outputs/connector-production-20261209/verification.json`。未重新安装依赖、执行数据库 Alembic 升降级或自动重放科研任务；新增连接器表有独立 schema 标记，主数据库版本仍为 `0013`。
- 正式域名认证后的设备、服务、目录、旧来源和安装状态接口均为 200 / no-store；匿名管理请求为 401。
- 不含 Origin 的畸形设备授权请求得到应用 JSON 422，证明设备请求不再被网关 Origin 规则阻断；无效设备凭据得到应用 JSON 401。
- 另以“无 Authorization”和“带无效 Bearer”两次 GET 区分应用错误分支，证实网关确实保留 Authorization。
- 管理接口写请求缺失 Origin 仍为 403；未创建设备、授权或测试文献来源。
- Chrome 真实 HTTPS 验证桌面 1440×1000、手机 390×844，三个连接视图、空短码表单和刷新正常；手机无横向溢出。24 次同域只读请求，业务写入、真实 Zotero 读取、模型调用、解算调用均为 0；运行时与 HTTP 错误为 0。
- 三个代表性旧资源（旧 index JS、旧 CSS、PDF 模块）公网访问为 200，内容摘要与保留文件一致。
- 维护会话全部在 finally 中撤销，浏览器临时配置目录删除成功；没有在证据中保存 Cookie、私钥、密码或完整文献内容。
- 发布前后业务数量一致：实验 10、计划修订 15、日任务 2、执行尝试 2、科研运行 4、科研模型调用 14、对话运行 17、知识任务 6、模型用量记录 17。

机器记录位于 `outputs/connector-production-20261209/`：`release-state.json`、`gateway-receipt.json`、`gateway-verification.json`、`public-api-verification.json` 和 `public-browser-verification.json`。正式截图为 `production-connectors-desktop.png` 与 `production-connectors-mobile.png`，仅截取连接中心。

开发实现与助手打包测试见 [首轮验收记录](2026-12-09-great-connector-mcp.md)，后续签名发布流程见 [部署说明](../deployment/great-connector.md)。
