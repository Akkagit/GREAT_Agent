# 无付费证书的连接助手已发布

验收时间：2026-12-09 16:32:01，北京时间。

后续修复：0.1.1 安装回调报 Type Mismatch，已发布 0.1.2 并补充实际安装门禁，见 [安装错误修复记录](2026-12-09-great-connector-installer-fix.md)。下文保留 0.1.1 首轮发行时的记录，当前下载已更新。

入口：https://great-assistant.com/?workspace=connectors 。登录并刷新后，可点击“下载 Windows 助手（首次安装）”，当前版本为 **0.1.1**。用户决定不购买 Windows 代码签名证书，本轮按此调整实施并发布。

## 实现与用户流程

保留一次安装的通用助手：下载一个 EXE 安装器，安装、确认账号并在本机确认读取范围；日常断线或重启后沿用已保存绑定，无需重新下载解压。Zotero MCP 与运行环境已经包含在助手中。

免费 `project-key` 模式使用项目自己的 Ed25519 密钥签署完整发布清单，校验预配公钥、完整大小和 SHA-256。助手下载更新及启动安装器前各验一次；清单签名覆盖信任类型。构建回执绑定完整公钥目录摘要，不能在构建后以相同 ID 偷换公钥。

**安装器没有 Windows Authenticode 签名。** 网页、状态 API 与助手均明确说明 Windows 发布者尚未验证，首次下载或运行可能出现系统提示。该方案不安装根证书、不关闭系统防护、不绕过组织策略；更新保留互联网下载来源标记并正常交给 Windows 启动，系统拒绝时保留原助手。机构设备禁止此类程序时仍需管理员批准。

## 发布证据

- 版本：`0.1.1`；安装器 27,708,515 字节，约 27.7 MB。
- 安装器 SHA-256：`6dedac5b4ce5f2683d5a72000805a8b68b14e216be9615a5c33ec647b7742126`。
- 冻结程序 SHA-256：`2a72b9f295f3d8c9fd0685e471f14c00d4a9ee540043d1ccb3ccf241204e0c4d`。
- 发行类型：`trust_profile:project-key`；`authenticode_verified:false`；`publisher_thumbprint:null`。实际 Windows 检查两个 EXE 均为 `NotSigned`，提示与文件一致。
- 项目公钥指纹 SHA-256：`9078d7412b9da098e62e583982b5e1e37bf4cf9e60efca993b04cb92af977fea`。私钥由当前用户 DPAPI 加密并限制目录 ACL；只读复核加密往返与公钥一致，未导出私钥。
- 正式文件：`data/distributions/great-connector/GREAT-Connector-Setup.exe` 与 `installer-manifest.json`；独立可信公钥：`config/connector-release-keys.json`。
- 前端 index SHA-256：`3fb89be61f8ae5078d1c86859bcbf2e3ff729792e4a2305eee9b038353c81946`。
- 门禁源码指纹：`defa08c73d7c6862f51e7eefea850132939b5cee9d62928eacfa63c42f9fd1e7`；检查及切换前保持一致。前端暂存产物与门禁构建逐文件一致。

## 检查结果

- 后端及脚本全量：**1736 passed，5 skipped**。
- 前端全量：46 个文件，**553 passed**；类型检查、lint、生产构建通过。lint 保留既有 effect 使用警告，无错误。
- 独立 Windows 助手：**68 passed**，另有隐藏 UI 检查及锁文件检查。
- 冻结程序在隔离 PATH 和状态目录中自检、界面启动通过；真实 MCP stdio 检查现代 `2026-07-28` 与旧式 `2025-11-25`，发现 9 个工具及输出 schema，并拒绝非法输入，未读取真实 Zotero。
- 签名/构建定向组 73 项通过，包含信任类型篡改、未知密钥、旧 false 清单拒绝、同 ID 换公钥、文件更改及显式免费模式；这些已包含在全量门禁中，不重复累计。
- 发布流程 6 项本地故障注入通过：正常、暂存文件修改、停服失败、启动失败、就绪失败及恢复停服失败。不能安全恢复时明确记录人工处理状态，不在运行服务中移动目录。
- 公网安装状态为 200 / no-store，`available:true` 且明确返回免费类型、Windows 未验证标志和正确摘要。
- 经真实 HTTPS 完整下载 27,708,515 字节，文件头、大小及 SHA-256 与受信任清单一致；只在内存中计算，不保存或执行安装器。
- 本次下载实测约 160.5 秒。首次验收使用的 40 秒下载窗口过短，提前终止；调整为独立下载窗口和独立短期浏览器会话后完整通过。未延长单个维护会话的 60 秒有效期，所有会话最终撤销。
- 真实 Chrome：桌面 1440×1000、手机 390×844；下载入口、提示、连接视图、短码空表单与刷新正常，无横向溢出。25 次同域只读请求，JS/HTTP 错误、业务写入、真实 Zotero 读取和模型/解算调用均为 0；临时浏览器目录已删除。
- 设备接口仍由应用验证 Bearer；匿名管理请求为 401，缺 Origin 的管理写请求为 403。未创建设备、授权或测试文献来源。

## 部署与回退

先进入维护、完成备份及核验，再切换前端和分发目录并等待 API、Worker 与公网就绪。异常恢复覆盖停服、切换和启动阶段；旧静态资源保留 27 个，三个代表性旧资源公网返回 200 且内容正确。

- 激活及回退目录：`data/activations/connector-free-20261209T081201Z`；旧前端保存在 `previous-dist`。
- 完整运行备份：`backups/connector-free-20261209T081201Z`，133 个文件，数据库完整性通过。
- API、科研 Worker、隧道和服务守护均健康，维护模式已解除。云端设备转发规则沿用 15:18 已验证配置，本轮无需再次修改 Caddy。
- 主数据库版本仍为 `0013`；发布前后实验 10、计划修订 15、日任务 2、执行尝试 2、科研运行 4、科研模型调用 14、对话运行 17、知识任务 6、模型用量记录 17，数量一致。没有覆盖已有未提交源码或执行解算核心修改。

本轮没有在另一台干净 Windows 机器实际安装、注册协议或执行升级回退，也没有真实 Zotero 跨机导入。相关安装与升级逻辑已经编译、离线与模拟验证，仍不能宣称所有系统策略下均实机可用。

证据目录：`outputs/connector-free-release-20261209/`，含 `verification.json`、`release-state.json`、`public-api-verification.json`、`public-browser-verification.json`、`gateway-verification.json`、`review-recovery-result.json`，以及正式桌面和手机截图。密钥与后续发版操作见 [免费发布说明](../deployment/great-connector-project-key.md)。
