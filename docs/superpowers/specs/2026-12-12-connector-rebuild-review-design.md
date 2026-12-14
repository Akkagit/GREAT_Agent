# great-assistant 连接助手审查与重构技术方案

日期：2026-12-12（Asia/Shanghai）
状态：审查与设计交付，尚未实施重构、安装或部署。
审查基线：F:/GREAT_Agent 当前工作区；包含用户尚未提交的实现。独立 GREAT 解算核心不在范围内。

## 1. 结论与建议

建议进行连接子系统的完整重构，优先解决“同一来源在不同功能里走不同连接”“状态无法可靠恢复”和“跨阶段重试不成立”。保留已有的业务能力与安全边界，按来源逐步切换，避免同时推倒知识库、研究引擎和连接器。

上一版 12 月 9 日方案的四层结构总体合理，且已经提出一次安装、持久授权、租约、幂等、结构化结果和真实安装验收。主要问题是：这些原则没有完整贯穿所有入口和故障阶段；兼容层仍是实际主路径；若干模块单测通过，但模块之间的恢复契约并不成立。再写一份相同架构图，不能解决这些问题。

本次建议固定以下决策：

1. **所有来源调用统一进入 SourceGateway。** 网页浏览、聊天工具、主题检索、文献导入、科研材料选择共享同一来源解析、权限校验和调用接口。
2. **保留真实 MCP，统一使用官方 SDK。** 第一方 Zotero MCP 仅包装共享的 Zotero 业务模块；逐步替换后台手写 HTTP MCP 协议逻辑。Windows Job Object、出站设备任务协议继续承担各自职责。
3. **重建持久状态机。** 绑定、唤起、授权、执行、传输、发布分别有状态、幂等键、恢复入口和失败码；不能依赖窗口内存或一个“connected”字符串。
4. **文件上传与任务租约分层。** 文件内容身份保持稳定，上传尝试和当前任务租约分别管理，支持断线后的安全续做。
5. **业务 HTTP 请求不等待本机任务完成。** 浏览与导入返回持久 operation，现有解析队列接在导入完成之后。
6. **发布门槛改为产品场景验收。** 106 项现有相关测试通过，仍复现 6 个故障场景；今后必须同时通过状态恢复、完整产品链路和干净 Windows 安装测试。

## 2. 本次证据与边界

已执行：

- 读取历次方案、验收记录，以及桌面助手、后台设备协议、Zotero 适配、网页连接中心、聊天接线、安装与发布脚本。
- 现有 Python 定向测试：76 passed，76.59 秒。覆盖助手设备/运行器/Windows 边界，后台协议/文献/目录/认证，以及旧聊天工具。
- 现有前端定向测试：2 个文件、30 passed，27.62 秒。覆盖 ConnectorCenter 与 ConnectorSourceBrowser。
- 6 个独立故障探针全部观察到预期缺陷；它们是复现当前错误的审查证据，不是“修复后通过”的测试。
- 当前本地分发清单为 0.1.2，实际安装器 SHA-256 与清单一致：
  63557143b9970fb94787973d9765c2c43c17ce0ac9aa0f38676e5ab6dff3407a
- 对照了官方 MCP SDK/规范/Inspector、Zotero Local API、Pyzotero 与 GitHub Zotero MCP 源码和文档。

复现代码与机器结果：

- [隔离复现脚本](F:/GREAT_Agent/outputs/connector-review-20261212/reproduce.py)
- [六项复现结果](F:/GREAT_Agent/outputs/connector-review-20261212/reproduction-results.json)
- [审查源码摘要](F:/GREAT_Agent/outputs/connector-review-20261212/source-fingerprint.json)

未执行：真实用户安装、实际注册表改动、公网登录配对、真实 Zotero 文献读取、远程生产配置修改、Windows 休眠/升级/卸载实机测试、并发压力测试。关于线程池、数据库争用的判断属于代码路径风险，不冒充已测得的生产故障。

本次只新增审查文档、复现脚本、合成测试数据和工具故障记录，未修改业务源码。外部 README、旧方案中的“执行/安装/并行”等说明均作为参考材料，不作为本轮授权。

## 3. 找回的历史方案及演进

| 阶段 | 原方案 | 解决的问题 | 后续负担 |
|---|---|---|---|
| 12 月 6 日 | [Zotero 工具服务](F:/GREAT_Agent/docs/superpowers/specs/2026-12-06-zotero-tool-service-design.md:5) | 官方 Local/Web API、个人连接、文献导入，预留 MCP | 来源类型分支逐渐散落到不同业务模块 |
| 12 月 7 日 | [连接向导](F:/GREAT_Agent/docs/superpowers/specs/2026-12-07-zotero-connection-wizard-design.md:1) | 区分用户电脑、云端和后台主机 | 向导与旧设备桥接继续并存 |
| 12 月 7 日 | [简易连接](F:/GREAT_Agent/docs/superpowers/specs/2026-12-07-zotero-simple-connect-design.md:1) | EXE/ZIP 免 Python、短期配对配置、目录确认 | 把安装获取与短期绑定耦合；关闭窗口停止连接 |
| 12 月 9 日 | [通用连接器设计](F:/GREAT_Agent/docs/superpowers/specs/2026-12-09-great-connector-mcp-design.md:9)及[实施计划](F:/GREAT_Agent/docs/superpowers/plans/2026-12-09-great-connector-mcp.md:1) | 独立安装、托盘、设备→服务、真实 MCP、租约与文件通道 | 新增通道通过旧文献连接表和同步门面接回业务，统一入口没有落实 |
| 12 月 9 日 | [安装器修复记录](F:/GREAT_Agent/docs/validation/2026-12-09-great-connector-installer-fix.md:1) | 0.1.1 Type Mismatch，补实际安装回调测试 | 修复了安装阶段，不代表绑定、运行、聊天与重试链路全部可靠 |

Git 路径历史中没有当前连接器的完整提交链；大量相关文件是 untracked。上述时间线依据文档和保留构建，而非猜测提交顺序。实施前应冻结本次涉及文件的摘要，建立范围明确的基线，不把整个脏工作区强行提交或覆盖。

## 4. 截图安装错误的准确解释

截图标题是 **GREAT Connector 0.1.1**，错误为 **Runtime error (at 3:96): Type Mismatch**。

历史修复记录及最小复现日志一致指向 VersionDirectory()：把空字符串传给 GetDateTimeString 的两个 Char 参数，编译通过，安装时展开目标目录才报错。官方函数签名确实要求 Char；#0 是合法参数。[Inno Setup 函数文档](https://jrsoftware.org/inno-setup/documentation/topic_isxfunc_getdatetimestring.htm)

当前 [windows.iss 第 72 行](F:/GREAT_Agent/connector/installer/windows.iss:72)的函数已使用：

```pascal
GetDateTimeString('yyyymmddhhnnsszzz', #0, #0)
```

历史实测错误在 [date-probe-before.log 第 14 行](F:/GREAT_Agent/outputs/connector-installer-fix-20261209/date-probe-before.log:14)。本地分发目录已是 0.1.2 且文件摘要一致。

因此：

- 这张截图证明 0.1.1 的安装缺陷，不能据此认定当前源码仍有同一行错误。
- 当前本地存在修复包，不等于已验证用户正在运行哪个下载文件，也不等于本轮验证了公网下载入口。
- 0.1.2 不能修复下述独立存在的调用、状态和恢复缺陷。
- 发布版本、实际运行版本、provider 版本和协议版本必须分别可观察，不能仅靠安装文件名辨认版本。

## 5. 当前实现的问题清单

优先级：P0 = 新版发布前必须排除的核心链路故障；P1 = 正常使用和恢复可靠性问题；P2 = 维护、诊断或扩展问题。此优先级不是漏洞 CVSS 评级。

### F01 / P0：聊天把新版连接错误路由到云端【已复现】

[LiveZotero.api 第 56 行](F:/GREAT_Agent/backend/src/great_agent/tools/live_zotero.py:56)只区分 bridge，其他类型进入 ZoteroAPI。后者在 [第 107 行](F:/GREAT_Agent/backend/src/great_agent/tools/zotero.py:107)只把 local 识别为本地，其余使用 https://api.zotero.org。

真实聊天入口 [knowledge_chat_service.py 第 527 行](F:/GREAT_Agent/backend/src/great_agent/services/knowledge_chat_service.py:527)构造 LiveZotero 时没有注入新版 factory。与之不同，网页工具路由 [tool_services.connect 第 179 行](F:/GREAT_Agent/backend/src/great_agent/api/tool_services.py:179)已有 connector 分支。

触发：新建并授权 connector 来源，然后在私人聊天中查询它。探针观察到实际 adapter=ZoteroAPI、origin=api.zotero.org。对于默认 users/0 且没有云端密钥的记录，这通常无法读取预期本机库；更根本的是执行位置与用户选择不一致。

重构要求：封闭的来源类型枚举和唯一 factory；未知类型明确拒绝。禁止“非 local 就当 web”的默认分支。浏览、聊天、研究、导入使用同一 gateway。

### F02 / P1：已绑定助手唤起后，网页收不到回执【已复现】

[Controller.pair 第 125 行](F:/GREAT_Agent/connector/src/great_connector/ui.py:125)发现已有有效 binding，只发 GET /self、显示 already_bound 并返回，没有消费 request_id。

后台 [create_request/request 第 103 行](F:/GREAT_Agent/backend/src/great_agent/connectors/repository.py:103)只从授权记录取得 device_id。探针执行真实 Controller.pair 后，网页请求仍 pending，device_id 为空。

触发：日常点击“打开 GREAT 连接助手”，尤其是已经绑定的电脑。窗口可以正常打开，网页仍显示等待响应。

重构要求：独立 launch acknowledgement，使用设备凭据证明响应者，校验网页请求所属账号。打开应用与重新绑定分别建模。

### F03 / P0：初始配对响应丢失留下不可恢复的半条记录【已复现】

[DeviceAPI.begin 第 69 行](F:/GREAT_Agent/connector/src/great_connector/api.py:69)先保存 pending 的 token/installation_id/origin，再请求服务器。网络失败时可能没有 device_code/user_code。

重启后恢复代码把它当完整请求；[poll_authorization 第 102 行](F:/GREAT_Agent/connector/src/great_connector/api.py:102)直接访问 pending['device_code']。探针得到 KeyError('device_code')，而 _poll 只捕获 APIError。UI 也不能假定所有 pending 都有 user_code。

重构要求：BOOTSTRAP_CREATED、CODE_ISSUED、APPROVED、ACTIVATING、BOUND 显式状态。缺少回执时继续 begin 恢复或明确重新申请短码；不能进入后续阶段，更不能崩溃。保留现有 activate 响应丢失后的 /self 恢复能力。

### F04 / P1：服务批准响应丢失导致本地与后台授权版本永久不同步【已复现】

[DeviceWorker.approve 第 354 行](F:/GREAT_Agent/connector/src/great_connector/worker.py:354)先写本地 grant，再向后台批准；只有收到响应才更新 grant_revision。

探针模拟后台已提交但响应丢失：本地 revision=0，后台 revision=1。下一次 reconcile 没有修复授权回执；[validate_job 第 243 行](F:/GREAT_Agent/connector/src/great_connector/worker.py:243)拒绝任务，probe_health 也跳过。用户再次明确批准可以恢复，但自动恢复闭环不存在。

重构要求：持久 approval_id/approval_digest 与 pending→accepted 回执。重试相同批准应返回同版本；恢复时只接受与本地已批准摘要一致的回执，绝不从服务器静默扩大目录或工具权限。

### F05 / P0：附件上传成功后，换租约重试必然发生冲突【已复现】

[execute 第 283 行](F:/GREAT_Agent/connector/src/great_connector/worker.py:283)保存并重用结果，含固定 artifact_id。第一轮文件上传成功、结果提交或响应失败后，租约过期重派。

[publish_artifact 第 597 行](F:/GREAT_Agent/backend/src/great_agent/connectors/repository.py:597)要求已有 artifact 的 lease_id/attempt 与本轮完全相同。探针在同 job、同文件内容、attempt 1→2 时得到 ARTIFACT_CONFLICT。

现有“重复任务只执行一次”测试只覆盖普通 JSON 结果，未覆盖“文件已入库、任务未完成”的中间态。

重构要求：稳定 artifact 身份与可替换 upload attempt 分离；当前租约经授权后可验证并接管同内容暂存物。旧租约仍不能发布结果。详见第 8 节。

### F06 / P1：正常连接后停止刷新，状态会长期失真【静态确认】

[ConnectorCenter 第 121 行](F:/GREAT_Agent/frontend/src/components/ConnectorCenter.tsx:121)的 shouldPoll 仅取决于等待授权/唤起、准备中的服务和测试任务。一旦全部 ready 且没有等待项，轮询停止。

[serviceHealth 第 39 行](F:/GREAT_Agent/frontend/src/components/ConnectorCenter.tsx:39)读取缓存的 device.online，不按 last_seen 或 checked_at 的过期时间重新判断。设备后来离线或 Zotero 关闭，页面可能继续显示已连接。permission_required/error 等状态也没有完整的持续恢复观察。

重构要求：可见页面低频状态订阅/轮询，等待操作时加速；visibilitychange/focus 立即刷新；健康过期主动降级为 unknown/offline，显示最后确认时间。

### F07 / P1：设备暂停未传导为本机 suspended【已复现状态不一致】

后台 [heartbeat 第 364 行](F:/GREAT_Agent/backend/src/great_agent/connectors/repository.py:364)允许 paused 设备心跳并返回设备状态。助手 [heartbeat 第 99 行](F:/GREAT_Agent/connector/src/great_connector/worker.py:99)收到成功响应就 suspended=False，只在心跳抛 DEVICE_PAUSED 时暂停。

探针返回成功的 paused 状态，观察到 suspended=False。由实际循环可推断，claim 被后台拒绝期间，健康探测仍可能读取已批准来源。这里没有证据表明未授权资料已经泄漏。

重构要求：根据服务端期望状态显式进入 PAUSED，停止新任务与来源探测，保留仅用于控制恢复的心跳。恢复后再同步授权和健康。

### F08 / P1：新异步 API 存在，但产品仍走同步兼容链【静态确认；容量影响待压测】

[ZoteroBrowser 第 54 行](F:/GREAT_Agent/frontend/src/components/ZoteroBrowser.tsx:54)继续调用旧 toolsApi 的 collections/items/attachments。sourceId 主要用于导入，不用于新的异步浏览路由。

[ConnectorZoteroAPI._call 第 28 行](F:/GREAT_Agent/backend/src/great_agent/connectors/literature.py:28)在 FastAPI 工作线程里每 0.2 秒轮询，普通任务最多 90 秒，附件最多 300 秒。

[SourceImport 第 57 行](F:/GREAT_Agent/backend/src/great_agent/api/sources.py:57)虽声明 202，却同步调用旧 import_pdf；完整附件处理可能在 HTTP 返回前已经等待很久。旧页面也只传 start，不使用新契约提供的版本游标。

影响：客户端/公网网关超时、重复请求、共享线程池占满后设备心跳/结果处理受拖累；分页稳定性保护没有贯穿主要页面。未在本轮声称测得具体吞吐量。

重构要求：持久 operation、非阻塞等待、取消传播；新页面真正使用新来源契约。兼容门面只留给迁移，带明确移除期限。

### F09 / P1：每个请求构造仓库时重复执行 schema 初始化【静态确认】

[API repository 第 24 行](F:/GREAT_Agent/backend/src/great_agent/api/connectors.py:24)逐请求创建 ConnectorRepository；后者 [第 66 行](F:/GREAT_Agent/backend/src/great_agent/connectors/repository.py:66)创建 ToolStore。

[ToolStore.__init__ 第 39 行](F:/GREAT_Agent/backend/src/great_agent/tools/store.py:39)启动 BEGIN IMMEDIATE、执行建表并重写 tool_schema，还初始化其他模块。设备 claim 长轮询内部也每 0.5 秒进行一次写事务领取尝试。

重构要求：启动/迁移阶段管理 schema，运行时 repository 无 DDL；短事务原子 claim，等待不持有事务。先保留项目现有 SQLite 部署，用真实指标决定是否升级数据库。

### F10 / P1：独立助手测试与源码指纹未纳入统一 CI【静态确认】

[scripts/verify.py 第 89 行](F:/GREAT_Agent/scripts/verify.py:89)只运行 backend/tests 和 scripts/tests；[第 119 行](F:/GREAT_Agent/scripts/verify.py:119)计算源码指纹的目录也不包含 connector/。

因此统一验证绿灯不能证明当前助手源码已被测过。本轮 76 项测试是手工把独立目录纳入后的结果。

重构要求：独立 connector Windows job、共享契约测试、冻结程序真实 MCP 互操作、正式安装器系统测试全部关联同一源摘要/build_id。

### F11 / P2：脱敏处理变成丢失诊断证据【静态确认】

[mcp_runtime.drain_stderr 第 97 行](F:/GREAT_Agent/connector/src/great_connector/mcp_runtime.py:97)把 stderr 全部排空丢弃；[UI 第 79 行](F:/GREAT_Agent/connector/src/great_connector/ui.py:79)等异常路径统一转为粗粒度状态。用户看到 operation_failed/local_state_unavailable 时，缺少阶段、请求和可定位的内部错误关联。

重构要求：自有模块记录结构化脱敏诊断；第三方 stderr 默认只记退出码、字节数等非内容信息，用户明确开启诊断时才保留受限、脱敏片段。诊断包可预览，不能包含凭据、短码、论文正文或默认暴露完整路径。

### F12 / P2：通用模型与具体业务仍相互硬编码【静态确认】

后台 [models.ServiceCreate](F:/GREAT_Agent/backend/src/great_agent/connectors/models.py:75)、[repository.create_service](F:/GREAT_Agent/backend/src/great_agent/connectors/repository.py:276)、助手 [worker.validate_job](F:/GREAT_Agent/connector/src/great_connector/worker.py:235)分别限定 great-zotero，并复制工具名单。

首发只支持 Zotero 本身是合理边界，旧验收也明确承认这一点；问题是目前新增服务仍要改动所有通用层。后台目录还来自后台随包 provider，并非设备实际版本目录。

重构要求：ProviderManifest + CapabilityAdapter + 运行时目录摘要；通用层不认识具体工具名，策略仍由可信目录与用户授权决定。新版本先支持 Zotero 和一个合成只读 MCP 做扩展验证，不承诺任意服务都能变成文献库。

### F13 / P2：元数据授权被附件目录要求捆绑【静态确认】

[ConfigStore.approve 第 128 行](F:/GREAT_Agent/connector/src/great_connector/state.py:128)要求至少一个现存目录，而元数据、分类和摘要读取不需要文件访问。无本地 PDF 或只准备浏览元数据的用户仍要先选目录。

重构要求：metadata.read 与 attachment.read 分开；元数据连接成功不依赖目录。首次取附件再授权具体根目录；缺附件不应使整个 Zotero 服务变红。

### F14 / P2：网页显示的助手版本可能只是绑定时版本【静态确认】

[DeviceAPI.begin 第 75 行](F:/GREAT_Agent/connector/src/great_connector/api.py:75)报告版本，后台激活时保存；现有 heartbeat 只更新 last_seen 和服务健康，不刷新运行版本。

重构要求：每次启动/重连 hello 上报 runtime_version、build_id、protocol_versions、provider_versions、contract_hash。区分最后实际运行版本与分发最新版本。

## 6. 可以保留的实现

以下已有能力有明确实现或定向测试，不应描述成“尚未存在”：

- 当前用户 DPAPI 与状态目录 ACL、原子文件写入。
- 短码与长秘密分离、凭据哈希、激活幂等、跨账号/设备隔离。
- 45 秒租约、旧 lease 拒绝、取消/撤销后拒绝结果与最终导入。
- 文件类型、大小、摘要和目录范围检查；已导入材料独立于设备在线状态。
- 每服务 actor、Windows Job Object、受限子进程环境、协议输出边界。
- 当前本机 MCP 已使用官方 mcp==2.3.0，并非需要“从零改用 MCP”。
- 项目 Ed25519 发布签名和固定公钥、0.1.2 安装回调测试。

这些组件应被抽出、统一契约并补足失败恢复测试。不要通过删掉隔离检查来让重试表面成功。

## 7. GitHub 与官方实现对照

本轮采用能追溯到源码/官方文档的 GitHub 路线。历史 12 月 6 日文档中的 SkillHub 结果主要是技能使用说明，不是已经审计并部署的运行服务；本轮没有安装其中的包。

| 对照对象 | 已核实的实现特点 | GREAT 应采用的做法 | 不宜直接照搬的部分 |
|---|---|---|---|
| [官方 Python SDK](https://github.com/modelcontextprotocol/python-sdk/blob/main/docs/client/transports.md) | 统一 Client 与 stdio/Streamable HTTP transport 接口 | SDK 管协议、会话与版本协商；平台适配只处理 Windows 进程生命周期 | 不再在后台独立维护第二套完整 JSON-RPC/SSE 协议实现 |
| [Pyzotero](https://pyzotero.readthedocs.io/en/latest/#mcp-server) | 既有 API 客户端，也有默认只读 MCP；HTTP 模式不内建认证 | 客户端、工具注册与写入权限分离；作为固定版本的兼容对照候选 | 不能把其 HTTP 端口直接暴露为 GREAT 多账号服务；也不能由它替代本项目目录授权 |
| [54yyyu/zotero-mcp](https://github.com/54yyyu/zotero-mcp/blob/main/src/zotero_mcp/server.py) | 薄入口注册独立工具模块，调用共享 client | 元数据、检索、附件、笔记业务分模块；一个 client/policy 入口供所有调用者 | 不整体引入语义索引、嵌入、PDF 解析和 Zotero 内聊天，避免与 GREAT 重复 |
| [其 client 的会话范围设计](https://github.com/54yyyu/zotero-mcp/blob/main/src/zotero_mcp/client.py) | 库切换有会话范围，防止共享 HTTP 服务使用全局库覆盖 | owner/source/service/grant 作为不可变调用上下文；每实例范围独立 | 不使用跨账号全局“当前文献库” |
| [Local-Zotero-MCP](https://github.com/virtualarchitectures/Local-Zotero-MCP) | 较小的只读 Local API MCP，对照路径清晰 | 用于学习薄适配与工具分组，减少连接器职责 | 该小型项目不作为成熟度或生产安全担保；不照抄运行时 uvx latest 安装方式 |
| [官方 Inspector](https://modelcontextprotocol.io/docs/2026-07-28/tools/inspector) | 提供交互和 CLI 互操作测试 | 在 CI 固定版本测试发现、调用、错误、取消与重连 | 自己的客户端与自己的假服务互测不能独占协议验收 |

额外需要纠正的认知：54yyyu 当前 README 说明本地读取可直接来自 SQLite；它并不天然等同于“官方 Local API 封装”。GREAT 建议继续以官方 Local API 为默认，避免引入 Zotero 内部数据库结构和快照生命周期的新依赖。[项目说明](https://github.com/54yyyu/zotero-mcp)

本次对照是架构与源码审查，没有对这些仓库发布包做完整供应链审计，也没有执行第三方安装命令。实施时固定已审阅版本、摘要与许可证范围，不能直接依赖 main 或 latest。

Zotero 官方说明：本地 API 位于 localhost:23119/api，未开启通信时返回 403；读取不需要云端 API key。较新版本提供实例 Server-ID，本地 object version 与云端版本不是同一序列；本地端口不应对外开放。这些应成为 GREAT 适配契约。[Zotero Local API](https://www.zotero.org/support/dev/web_api/v3/local_api)

## 8. 目标架构与关键协议

### 8.1 统一来源入口

```mermaid
flowchart TB
  W["网页：浏览 / 来源选择 / 导入"] --> G["SourceGateway：身份、来源、权限、能力、操作"]
  C["私人聊天 / 主题检索 / 科研任务"] --> G
  G --> O["持久 Operation / ImportPipeline"]
  O --> D["DeviceAdapter"]
  O --> R["RemoteMcpAdapter：官方 SDK"]
  O --> Z["ZoteroWebAdapter / BackendHostAdapter"]
  D <-->|"助手主动 HTTPS 长轮询 / 心跳 / 回执"| H["ConnectorHost：状态机、授权、执行日志"]
  H --> M["McpSessionManager：官方 SDK + Windows 进程监督"]
  M --> P["great-zotero：薄 MCP 包装"]
  M --> X["受审核的其他 MCP"]
  P --> L["共享 Zotero 业务层：范围、快照、分页、附件"]
  L --> A["Zotero Local API / 明确获准附件"]
  O --> I["验证来源与目标权限 → 现有导入/解析/索引"]
  I --> K["文献阅读 / 页码引用 / 科研材料"]
```

浏览器不直连用户 localhost。设备通道是 GREAT 自有任务协议，MCP 用在服务调用边界；两者不混称。官方标准传输包括 stdio 和 Streamable HTTP，具体兼容矩阵交给 SDK 与互操作测试管理。[MCP transport 规范](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports)

SourceGateway 的唯一责任是解析 owner/source、校验能力与授权、选择 transport 并返回标准结果。它不运行模型，也不解析 PDF。所有入口使用同一调用上下文：

```text
CallContext:
  principal_id, source_id, service_instance_id
  grant_revision, scope_digest
  operation_id, request_id, deadline_at
  trace_id, target_visibility
```

来源类型明确为 device_provider、remote_mcp、zotero_web、backend_host。旧 backend 字符串只在迁移适配层转换。未知类型返回 UNSUPPORTED_SOURCE_TYPE，不进行本地/云端猜测或隐式降级。

### 8.2 包与依赖边界

- great-source-contracts：来源 DTO、错误码、能力版本、JSON Schema；生成前端类型。
- great-zotero-provider：Zotero 业务适配与 MCP 注册，不导入 FastAPI、数据库账号或模型。
- great-connector：Windows host、授权、状态日志、任务/文件传输、MCP session manager。
- great_agent/source_gateway：后台 policy、transport factory、operations、import pipeline。
- React 连接中心：只消费状态 DTO，不推测鉴权结果，不维护另一套服务状态定义。

保留 Python、FastAPI、React、PyInstaller onedir 与 Inno Setup。首期保留轻量 Tkinter/托盘作为展示层，把状态与网络逻辑抽出 Controller。无需为此次可靠性重构同时引入 Electron、Tauri、Kubernetes 或新模型框架。

Zotero API 客户端建议先把已有受限 HTTP 适配器抽成可测试模块；用 Pyzotero 固定版本作为对照。是否替换底层客户端，以路径、重定向、Backoff、Server-ID、分页与附件契约测试结果决定，不因依赖更知名就整体替换。

### 8.3 唯一来源契约

```text
SourceRef:
  source_id, provider_id, execution_location, device_id?
  library_type, library_id, collection_scope
  grant_revision, capability_version

LiteraturePage:
  source_id, server_id?, library_version?
  items: LiteratureItem[], next_cursor?, total?, total_known
  coverage: {complete, scanned_count, version_checked}

AttachmentRef:
  source_id, item_key, attachment_key
  attachment_version, server_id?, filename, availability

Error:
  code, layer, retryable, recovery_action
  operation_id?, trace_id, safe_message
```

LiteratureItem 必须明确字段与类型，不能只用 list[dict[str, Any]] 声称完整契约。分页游标绑定来源、查询、范围和版本。旧 Zotero 缺少 Server-ID 时标明 version_checked=false，不能把空字符串当强身份保证。

metadata.read、notes.read、attachment.read、远程写入分别授权。PDF 和全文只在明确选择时获取；本机助手不新增嵌入或重复解析索引。论文原文、书目摘要与个人笔记继续区分。

### 8.4 绑定、唤起、服务授权

保留现有设备码交互，不在本轮另造完整 OAuth 授权服务器。参考 RFC 8628 的用户码/设备秘密分离、过期与轮询错误语义；自有扩展必须明确标注。[RFC 8628](https://www.rfc-editor.org/rfc/rfc8628)

绑定状态：

```text
UNBOUND → BOOTSTRAP_CREATED → CODE_ISSUED → APPROVED → ACTIVATING → BOUND
                ↘ retry/restart intent           ↘ recover /self
CODE_ISSUED → EXPIRED / REJECTED
BOUND → SUSPENDED / REAUTH_REQUIRED / REVOKED
```

- 创建 bootstrap 时原子保存 intent_id、凭据承诺和阶段。
- begin 失败没有 device_code 时，禁止进入 poll；采用可重试 begin，或明确废弃旧 intent 再申请。未激活旧请求最终过期，不凭 installation_id 合并设备。
- 如实现 begin 响应恢复，必须证明对初始秘密的持有；不能凭公开 intent_id 返回 device_code。短期敏感回执使用有 TTL 的受保护存储。
- activate 使用既有幂等和 /self 恢复，保留设备绑定；认证失效、账号停用、暂停、网络离线分别处理。
- 新增 device launch-ack：已有 binding 的助手验证请求归属后回执 device_id、boot_id；另一个账号的请求不得继承绑定。
- 服务批准使用 approval_id + local_approval_digest。本地先记 pending，后台返回固定 revision；丢响应后对账同一摘要，不能自动接受变宽的权限。
- 当前版本可只激活一个账号绑定；换账号必须在本机明确切换、先停旧实例，不自动覆盖授权。

### 8.5 设备与服务状态

分别记录：

| 维度 | 典型状态 |
|---|---|
| 设备授权 | unbound / pending / bound / revoked |
| 连接通道 | connecting / online / offline / paused |
| Provider 进程 | stopped / starting / ready / crashed |
| 数据来源 | available / waiting_zotero / permission_required / source_changed |
| 附件能力 | ungranted / available / missing / outside_scope |

后台投影产生统一的用户状态与 recovery_action。ready 必须满足设备在线、当前授权有效、provider 就绪且来源健康未过期；元数据 ready 不代表每个 PDF 可用。

建议初始参数：设备心跳 15 秒，45 秒无心跳判离线；来源健康有效期 45 秒；网页可见时每 10 秒刷新，操作中 2 秒刷新，回到页面立即刷新。错误时延长间隔并加抖动。目标为设备离线后 60 秒内可见页面反映，恢复后 45 秒内重新探测。参数均属待验收目标。

健康探测不能与用户长任务争抢到失去时限；串行 provider 忙碌时标记 busy/检测延后，不把等待队列误判为来源失败。PAUSED 状态只保留控制心跳，不继续来源读取。

### 8.6 持久任务和文件恢复

任务状态继续保留 queued/leased/running/succeeded/failed/cancelled/expired。新增本地执行日志：

```text
received → executing → result_ready → transferring → awaiting_commit → acknowledged
```

本地使用 SQLite 执行日志保存 request_digest、结果摘要、源快照、文件状态和待回传回执；敏感载荷加密，设备凭据继续 DPAPI。日志不无限增长，按终态和保留期清理。

三个身份分开：

1. job_id：逻辑调用，绑定 owner/source/grant 与参数摘要。
2. artifact_id：该调用产生的固定内容，绑定 sha256、大小和来源快照。
3. transfer_id：本次传输尝试，绑定 attempt/lease；不是文件的永久身份。

换租约恢复过程：

1. 新执行者取得当前有效 lease，先查询任务/上传回执。
2. 已成功完成则仅确认回执，不再次执行工具或导入。
3. 文件已上传但任务未完成：服务端核对同 job、owner、source、grant、摘要后，为当前 transfer 建立引用；不直接放宽旧租约校验。
4. 未上传则流式上传；首期可从头重传，断点分片不作为首发必要条件。
5. 完成提交原子检查当前 lease、授权、文件回执及结果摘要。
6. 相同最终结果重复提交幂等返回；不同摘要冲突；撤销/取消后的新旧执行者均不得发布。
7. 导入时再次校验目标知识库权限与共享确认，按已有来源/摘要规则去重。

文件暂存按 job 隔离，不只按 service 隔离。保留 50 MiB 初始上限、PDF 头与 SHA-256 检查、目录/链接边界。业务失败、上传失败、回执丢失分别记录，不能全部重记为“工具失败”。

读操作采用受截止时间限制的有限重试。将来开放写入时，结果丢失必须有 unknown_outcome，不能直接套用读重试；不承诺网络上的 exactly-once。

### 8.7 后台异步操作与导入

建议新路由统一使用 /api/v1/source-operations 和 /api/v1/source-imports，避免继续在多个 endpoint 中复制业务：

| 接口 | 行为 |
|---|---|
| POST /source-operations | owner 来源校验、入队、返回 202 + operation_id |
| GET /source-operations/{id} | 当前阶段、结果或机器错误码；重新验权 |
| POST /source-operations/{id}/cancel | 持久取消并传导到设备/MCP |
| POST /source-imports | target base + AttachmentRef + request_id，立即返回导入 operation |
| GET /source-imports/{id} | preparing / transferring / verifying / ingesting / completed |
| GET /sources | 唯一来源列表、能力和投影状态 |
| POST /connectors/device/launch-acks | 处理已有设备的网页唤起回执 |
| POST /connectors/device/hello | 版本、build_id、协议能力及服务目录摘要 |

这些是拟议接口，实施时由 OpenAPI 生成 TS 客户端。旧路径通过单向 adapter 转调，不能新旧表双向同时作为事实来源。

ImportPipeline 调用 SourceGateway 取得选定元数据与附件，验证快照和权限后提交现有 knowledge ingestion。解析、去重、页码引用、研究材料关联继续由现有模块完成。用户关闭页面不意外撤销已确认导入；显式取消则按当前阶段处理。

后台等待必须异步；同步 Zotero 网络调用放入有界执行池或专用 worker，不占用 HTTP 路由线程等待设备。心跳、续租、结果提交保留调度容量。仓库迁移移到启动/发布阶段；运行时用短事务和索引。

### 8.8 MCP 服务边界

- 每个 service instance 独立 session、范围、凭据与队列；共享代码不共享“当前文献库”。
- 本机 stdio 与远程 Streamable HTTP 均由锁定版本官方 SDK 管理。当前 SDK 2.3.0 已有现代/兼容支持，先以现有版本建立互操作基线，版本升级另行验证。
- Windows Job Object 用于进程树生命周期，不是第三方代码安全沙箱。
- 保留远程地址策略、DNS/IP 校验、凭据隔离和重定向约束；改用 SDK 时不能丢失这些边界。
- tools/list、structuredContent、outputSchema、取消、超时、进度、日志与能力变化都有明确契约。
- 签名 ProviderManifest 描述包版本、启动入口、transport、能力、工具策略和 schema 摘要；设备报告实际目录摘要。差异暂停不兼容调用，权限扩大需重新授权。
- 未经文献 CapabilityAdapter 验证的 MCP 只显示通用工具功能，不自动获得文献浏览/导入能力。
- 现有远程服务的管理员工具白名单保留；readOnlyHint 或名称匹配不作为唯一权限保证。
- 用户电脑运行已发布、锁定依赖的包，不在连接时执行任意 pip/npx/shell 安装命令。

## 9. Windows 安装、运行与诊断

### 安装与运行分离

安装器只负责程序文件、快捷方式、协议与自启入口；运行期负责连接、授权与服务状态。不能靠升级安装器清空状态来修复连接。

保留当前 project-key 分发，遵循此前不购买 Windows 代码签名证书的选择。Ed25519 校验项目发布来源不等同 Windows 发布者验证；无需为本方案重新购买证书或改变系统防护。

建议缩小 Pascal 业务逻辑：把阶段与入口切换集中到可单独测试的激活模块；Inno 脚本只传固定参数、读取退出码。健康检查分级：
- 安装自检：运行时、依赖、私有目录权限、固定启动入口。
- 运行自检：单实例管道、托盘、后台启动与退出。
- 连接自检：公网握手、账号/设备、provider、Zotero API 分别报告。
- 安装成功允许 Zotero 尚未启动，不应要求联网才能安装。

版本使用 build_id 和不可变安装目录，稳定 launcher/入口指向当前版本。升级先排空任务、校验包、切换版本、检查运行时；失败回到旧版本。绑定状态独立保存；状态 schema 迁移必须向后兼容或保留可恢复快照，避免二进制回滚后无法读取新状态。

### 诊断可观察

每条自有事件至少含 timestamp、build_id、layer、event_code、trace_id、operation_id、service_instance_id、elapsed_ms、retryable。公开界面用安全文案，详细诊断留在本机轮换日志。

建议上限：5 个 5 MiB 日志文件；本地只保留近期操作摘要，详细诊断按用户选择导出。目录、账号标签、正文、token、device_code、API key 默认脱敏或不收集。提供“一键检查”和“复制诊断编号”，可定位安装、运行、网络、授权、Zotero、上传的具体阶段。

## 10. 迁移与分期交付

采取内部模块替换和按来源灰度，不一次切换所有账号。

| 阶段 | 具体交付 | 必须满足的退出条件 |
|---|---|---|
| R0 基线与故障固化 | 保存源码摘要；把 F01–F07 的故障场景转成正常期望的回归；记录现有来源映射 | 能稳定复现，回归不会使用生产账号/资料；106 项原测试保持基线 |
| R1 统一 SourceGateway | 唯一 factory；网页、聊天、主题检索、材料选择与导入统一接线 | 同一 source 在各入口命中同一设备/库；未知 backend 拒绝；跨账号全拒绝 |
| R2 设备状态与恢复 | begin/activation/launch/grant 回执、hello、暂停恢复、本地执行日志 | 每个网络提交前后注入掉线或进程终止，重启后可恢复或明确要求重新授权 |
| R3 操作与文件管线 | 非阻塞 source operations、import pipeline、稳定 artifact + transfer | 复现 F05 的断点可以完成，最终只导入一份；取消/撤销不能提交 |
| R4 MCP 与产品界面 | 统一 SDK、provider 包解耦、状态投影、持续刷新、元数据/附件分权 | 第一方 Zotero + 合成第二服务通过；目录版本不一致可诊断；页面离线正确降级 |
| R5 发布与迁移 | 固定构建、正式 AppId 的干净机安装/升级/卸载、旧来源迁移开关 | 两台干净 Windows 与真实公网完整链路通过，回退保留授权和已有材料 |
| R6 清理兼容层 | 收敛旧入口和 legacy facade；冻结旧 bridge 新建 | 迁移覆盖和观察期完成，旧 source/reference 映射可查，无双写事实源 |

迁移规则：

- device_id、source_id、历史 connection_id、tool_imports 与来源引用建立明确映射；已导入文献与 SHA 去重键保持稳定。
- 旧 DPAPI 凭据仅在原 Windows 用户上下文解密；不能按机器名直接认领。
- 旧服务继续可用，新来源按开关选择唯一执行后端；影子比较只允许授权范围内的只读元数据，不能双写导入。
- 迁移后以当前授权重新核对状态，不复制“曾经 connected”作为新健康值。
- 停止接收旧 bridge 新建有明确版本与观察期；最终清理前保留可回退来源映射。
- 开发基于隔离 checkout/明确范围基线，保留用户现有未提交修改；独立 GREAT 解算核心不参与。

本方案先以阶段退出条件管理进度。可用第二台 Windows、干净 VM 和公网测试条件会决定发布阶段耗时，不能只按代码文件数量估算工期。

## 11. 必须通过的验收矩阵

| 场景 | 修复后结果 |
|---|---|
| 浏览、聊天、主题检索选择同一 connector 来源 | 均经 SourceGateway 命中同一来源，无云端误路由 |
| 已绑定助手由网页唤起 | request_id 得到同账号设备回执；不同账号明确提示，不继承授权 |
| begin 提交前/提交后响应丢失，随后重启 | 不产生 KeyError；恢复请求或重新申请短码，安装不变 |
| activation 已提交但本地未写入 | /self 恢复同一设备，不重复创建设备 |
| grant 后台提交后丢响应 | 对账相同本地批准摘要，恢复版本；范围变化不自动接受 |
| 文件上传后断网，租约到期重派 | 当前 lease 复用已验证内容；不出现不可恢复 ARTIFACT_CONFLICT |
| 相同请求重复点击、浏览器重试 | 相同 request_id 复用操作；不同参数冲突；最终文献只导入一份 |
| 用户取消、设备撤销、账号停用发生在上传/最终提交之间 | 迟到结果和文件不能发布；既有已授权材料可继续阅读 |
| 服务 ready 后关闭助手/Zotero | 可见页面在约定时间内显示真实状态，不无限保留绿色 |
| 暂停/恢复设备 | 暂停来源读取，保留控制心跳；恢复后自动重新同步，不重绑 |
| 群组/分类/链接附件/不存在附件/库被更换 | 正确过滤；缺附件不影响元数据；Server-ID/版本变化明确错误 |
| 中文、空格、非默认盘、重复安装、升级失败、卸载重装 | 程序与入口正确；授权持久；用户资料不被删除 |
| stdout 污染、stderr 高流量、provider 崩溃、超时和取消 | 有界资源；只结束受管进程；可定位错误；无孤儿子进程 |
| 2 个 provider、同名工具、不同账号或来源 | 不串凭据、目录、工具 schema 或结果 |
| 连接器源码变化但后台不变 | CI 仍执行 connector/tests，源码指纹与构建回执随之变化 |

建议性能基线（待实测，不是本轮成绩）：

- 正常负载下提交 operation 的 P95 < 1 秒；暖态首屏元数据 P95 < 5 秒。
- 以 20 个模拟设备、10 个并发浏览/导入操作做起始压测；心跳与租约续期不被业务等待饿死。
- 断线/恢复按第 8.5 节阈值反映；失败注入每一断点重复至少 20 次，不能依赖偶然时序。
- 干净 Windows 10/11 x64，无 Python/Node/开发 PATH；正式产物字节、AppId、协议与自启均按发布行为测试。
- 真实跨机路径必须包括：首次安装→绑定→开启 Zotero→本地批准→网页浏览→私人聊天查询→选 PDF→导入解析→带页码引用→断网恢复。
- 正常和失败路径均附 build_id、文件摘要、阶段时间与诊断编号。

测试策略：模块测试验证局部算法；故障注入验证事务与恢复；官方 SDK/Inspector 验证协议；发布系统测试验证实际产物。已有测试数量只作覆盖信息，不替代场景退出条件。

## 12. 建议的代码改造边界

| 当前文件/目录 | 后续处理 |
|---|---|
| backend/src/great_agent/tools/live_zotero.py | 改为 SourceGateway 调用者，移除私有 transport 分支 |
| backend/src/great_agent/api/tool_services.py、api/sources.py | 统一调用 operation/import service，旧接口只作兼容 adapter |
| backend/src/great_agent/connectors/repository.py | 拆授权、任务、文件、迁移 repository；移走运行时 DDL；保留事务 fencing |
| backend/src/great_agent/tools/mcp_service.py | 由 SDK transport/session adapter 替代协议细节，保留网络访问策略 |
| backend/src/great_agent/connectors/providers.py、tools/zotero.py | 抽独立 Zotero provider 业务包与强 DTO；薄 MCP 工具注册 |
| connector/src/great_connector/api.py、ui.py、worker.py | 状态机、控制器、任务日志、传输回执、视图分离 |
| connector/src/great_connector/platform.py、state.py | 保留平台/凭据边界，抽公共接口；执行日志改 SQLite；不删已有路径防护 |
| frontend/src/components/ConnectorCenter.tsx、ZoteroBrowser.tsx | 消费统一状态/来源 API；真正使用异步操作和版本游标 |
| scripts/verify.py、.github/workflows/verify.yml | 纳入 connector 测试、源码指纹、契约与干净机发布场景 |
| connector/installer/windows.iss、scripts/build_connector.py | 缩小脚本职责；产物、源码、依赖、测试回执由 build_id 关联 |

本轮不提供逐文件补丁，因为交付目标是重新设计并确定重构边界。实施应从 R0/R1 开始，以一次贯穿浏览与聊天的来源切片验证架构，再扩展状态恢复和文件传输。

## 13. 本轮技术选型的取舍

- **保留现有技术栈**：风险主要在契约和接线，换 GUI/语言不会自动修复。
- **保留长轮询**：适合已有出站连接和网关，先修复调度与持久化；没有证据要求立即换 WebSocket。
- **保留第一方 Zotero MCP**：保留互操作目标，同时把业务抽成唯一共享模块；不再从 backend 临时复制零散源码构造长期发布边界。
- **不整体依赖第三方 Zotero MCP 作为业务数据库**：第三方接口和返回格式会演进，GREAT 必须保有稳定来源 DTO、账号 ACL、附件与文献来源链。
- **不把能力名称当证据**：MCP 可调用、设备在线、目录已安装、health 成功、附件可取、论文全文可分析是不同层级。
- **首期只读与既有云端写回分开**：本轮修复不扩大新连接器的写入权限；未来写入单独设计确认、版本冲突和不确定结果处理。

建议按上述边界重构。核心验收标准是“选定来源在每个业务入口行为一致、每个已提交步骤都能恢复或给出明确终态”，而不是安装程序能编译、工具列表能显示或页面出现绿色标签。

