# 通用连接助手首轮实施与验收记录

日期：2026-12-09，Asia/Shanghai。范围：great-assistant 网页、后端连接层、独立 Windows 助手和构建分发；独立 GREAT 解算核心不在本轮范围内。

后续状态：用户随后授权正式上线，网页、后端与设备网关规则已于同日 15:18 部署，见 [正式部署记录](2026-12-09-great-connector-production.md)。下文保留首轮开发验收时的状态；助手签名分发与干净机跨机验收仍未完成。

## 交付状态

已实现并在开发机验证“网页连接中心 → 持久设备绑定 → 本机 Zotero MCP → 浏览文献 → 选择 PDF → 导入现有知识库”的链路。当前是本地可审查的首轮实现，不是已经正式发布的产品。没有替换实际公网网关、生产前端或生产助手，也没有安装助手到当前账号的注册表、修改真实 Zotero 文献或触发模型分析。

本机冻结程序、未签名安装器和前端生产构建已生成；最终版本与构建回执路径见本记录末尾。签名密钥与证书未提供，网站下载入口保持不可用。设计方案 P0–P3 中的公网跨机、干净 Windows、真实签名升级和完整第三方服务目录验收尚未完成，不能将这些阶段全部勾选为完成。

## 已落实的行为

- 连接中心成为独立工作区，包含资料与服务、我的设备、其他连接方式。自动应用协议唤起与手动短码绑定共用同一设备授权状态；刷新和重新启动恢复绑定。
- 本机助手具有托盘、可取消的登录自启、DPAPI 身份保存、范围确认、服务状态和显式重试。来源目录只在本机确认，不由网页任务传入执行路径。
- 每实例独立 MCP 子进程与配置。Windows 子进程先暂停创建、加入 Job Object 再运行；标准输出按协议读取，标准错误持续限量排空。官方 SDK 负责协商，不假造 MCP JSON 包装。
- 第一方 `great-zotero` 提供 9 个只读工具和 `literature.v1` 结构化结果。分类与子项使用真实扫描位置推进分页；未知总量保持未知；来源变化返回明确错误；保留结构化作者。
- 统一工具目录由实际 SDK 注册生成输入/输出 schema、annotations 和稳定目录摘要，按当前已批准工具过滤；元数据发现不扩大授权。
- 附件采用服务范围内的不透明 artifact ID，校验 PDF、大小与 SHA-256。导入沿用现有解析与去重；最终发布事务再次检查当前设备、授权版本、任务、附件和目标库权限。共享发布需要明确确认。
- 设备撤销或权限变化后拒绝迟到结果和新附件发布。已经导入且仍有访问权限的材料可继续读取；没有取得的本地原件不冒充离线可用。
- 保留 v1 Zotero 连接，迁移通过旧凭据证明归属，验证新服务健康后切换，保留来源映射。
- 更新先暂停接单并等在途任务完成，可取消等待；超时或最终验签失败恢复接单。安装器独立写入新版本、做离线健康检查，成功才切换入口；失败保留/恢复旧版本与身份。

## 已执行的回归

| 组别 | 结果 | 验证内容 |
|---|---|---|
| 后端文献、协议和 MCP 主回归 | 103 passed | 真实 SDK 输出、模拟 Zotero Local API、实际应用导入/解析/去重、私有与共享发布、隔离、撤销、分页和版本变化 |
| 登录、账号和 v1/v2 认证 | 83 passed，2 skipped | 两代 Bearer 隔离、Cookie 不能授权设备、Host/Origin、跨账号拒绝、账号停用、安全登录 fragment、旧桥接 |
| 签名分发与构建发布 | 44 passed | 篡改/未知签名者拒绝、合法签名但畸形清单拒绝、不可变核验字节、运行程序先签名再打包、版本一致性 |
| 前端最终相关回归 | 65 passed，8 files | 连接中心、短码核对、状态刷新竞态、登录恢复、文献来源与导入目标、现有工具入口 |
| 前端类型检查及生产构建 | 通过 | `tsc -b` + Vite；包含最后的刷新竞态修复，仅保留现有 chunk size 提示 |
| 助手独立包最终回归 | 40 passed | DPAPI、进程与配置隔离、现代/旧协议、崩溃暂停、管道污染、签名更新、更新排空与取消、任务重投、安装器契约 |
| 统一工具目录 | 9 passed | 与 SDK 逐字段一致、摘要稳定且覆盖 schema/annotations、缓存不可污染、跨账号拒绝及不扩权 |

最后将全部上述后端、认证、分发及目录文件合并执行：**239 passed，2 skipped，70.67 秒**。加上最终前端 65 项和助手 40 项，三个独立测试组共 **344 项通过、2 项跳过**，不累计之前重复执行的次数。

主回归文件：`test_connector_literature.py`、`test_zotero_tools.py`、`test_zotero_phase_two.py`、`test_zotero_routes.py`、`test_library_zotero_snapshots.py`、`test_connector_protocol.py`、`test_connector_publication.py`、`test_mcp_services.py`、`test_mcp_modern.py`。

认证回归文件：`test_web_auth.py`、`test_web_auth_pages.py`、`test_multi_account_auth.py`、`test_zotero_bridge.py`、`test_zotero_pairing_status.py`、新增 `test_connector_auth.py`。两项跳过是当前 Windows 测试账号不能创建符号链接，以及 POSIX mode bits 在 Windows 上不适用；不是把失败项隐藏为通过。

分发回归文件：`backend/tests/test_connector_distribution.py`、`scripts/tests/test_build_connector.py`。签名测试使用临时测试密钥和模拟二进制，不代表真实代码签名证书验收。

前端最终回归文件：`ConnectorCenter.test.tsx`、`ConnectorSourceBrowser.test.tsx`、`AuthClient.test.ts`、`App.test.tsx`、`ToolExtensions.test.tsx`、`ZoteroPhaseTwo.test.tsx`、`LibraryCreationFlow.test.tsx`、`skillsManager.test.tsx`。

冻结程序实际使用 `mcp==2.3.0`，真实 stdio 检查覆盖现代 `2026-07-28` 和旧式 `2025-11-25` 的发现、9 个工具、输出 schema 以及非法输入拒绝。独立运行器的 fixture 另覆盖 `2025-06-18`、`2025-03-26`；HTTP 兼容由后端模拟服务测试覆盖。冻结检查没有读取真实 Zotero 文献。

Windows 测试需要允许 asyncio 的本地唤醒套接字；相应测试在允许回环套接字的执行环境中运行。常规文件、配置和生产数据未因此被更改。

## 界面检查

使用本地生产构建和模拟 API 在真实 Chrome 中检查桌面、390px 手机布局与授权核对，未发现横向溢出或页面 JavaScript 错误。模拟数据仅用于布局与交互，不是实际设备或文献库连通证据。

- `outputs/connector-frontend-20261209/desktop.png`
- `outputs/connector-frontend-20261209/mobile.png`
- `outputs/connector-frontend-20261209/authorization.png`
- 最终前端构建：`outputs/connector-frontend-20261209-final-build/`

## 尚未完成的发布和扩展验收

1. 没有实际 Windows 代码签名证书和正式 Ed25519 发布配置，未向网页发布安装器；不能将未签名包称为正式安装包。
2. 未在另一台无 Python/Node/Codex 的电脑执行安装、开机自启、协议注册、重启/休眠/断网恢复。冻结程序离线验证只是开发机证据。
3. 未部署公网设备路由，未执行真实跨机绑定和真实 Zotero 10.x 端到端导入。当前文献链路测试使用隔离数据库、模拟 Local API 和测试 PDF。
4. 安装器事务及恢复逻辑有源码/编译验证，但没有运行真实已签名的前后两个版本升级、断电恢复及卸载场景。未把当前 Windows 账号作为安装试验目标。
5. 首版受管本机目录固定为第一方 Zotero。管理员动态服务目录发布、独立第三方服务包安装/升级闭环尚未接通。`UpdateManager` 有服务包验签与切换基础，但不能据此声称支持任意本机 MCP 的完整管理。统一 API 的 schema 与摘要来自后台随包发布的定义，尚无设备实时目录同步和基于变化的 UI 提示。
6. 网页目前显示任务生命周期、设备健康和等待状态。MCP 工具进度通知、附件传输字节和安装阶段尚未贯通为真实进度百分比。
7. 本机可授权文献库自动枚举没有作为首发承诺，个人库有默认值，其他库与分类需明确指定。云端、服务器与既有远程 MCP 继续通过兼容入口使用。

完整上线操作和信任配置见 [部署说明](../deployment/great-connector.md)。以上未验收项仍保留，不因代码构建成功而删除。

## 最终测试构建

构建目录：`outputs/connector-20261209/builds/build-20261209T042546Z-cc0c79c0/`。

- 程序版本：`0.1.0`；PyInstaller `6.22.3`、MCP SDK `2.3.0`、HTTPX `0.28.1`。
- 安装器：`installer/GREAT-Connector-Setup.exe`，27,538,941 字节。
- 安装器 SHA-256：`7f4e643eb3fe0c4509962b7f059518550a19e97b8fdfdcdf30cdaffd0eaaa10f`。
- 冻结程序 SHA-256：`67a3327240843d84ddc088e6ab15a4dd6f7f530ccf134d2433cb16ebcd777b5b`。
- 构建回执：`build-receipt.json`；程序自检、隐藏界面启动和现代/旧式真实 MCP 握手均成功。
- `published:false`、`public_keys_embedded:[]`、`runtime_signed_before_package:false`。这是未签名测试构建，未复制进网站分发目录，不应对外作为正式版本发放。

最终包包含任务排空/取消、连续崩溃暂停/本地重试、事务安装器和共用 SDK 工具定义。安装器源码已成功编译；另有独立 WSH 离线启动验证 `outputs/connector-20261209/installer-rollback-check/wsh-self-check.json`。没有通过执行安装器来更改当前用户注册表。
