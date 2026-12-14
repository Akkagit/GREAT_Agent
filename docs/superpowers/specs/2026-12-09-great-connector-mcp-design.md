# GREAT 通用本机连接助手与 MCP 接入技术方案

日期：2026-12-09  
状态：**用户已同意实施；首轮实现与验收边界见 [验收记录](../../validation/2026-12-09-great-connector-mcp.md)。本文件保留完整设计目标，不代表已全部实现或正式发布。**  
目标：用户在 GREAT 网页中连接多个资料来源、浏览文献并开展科研分析；本机助手负责连接与运行环境，Zotero 是其中一种 MCP 服务。

2026-12-09 用户调整：不购买 Windows 代码签名证书。首发改用 `project-key` 分发：免费 Ed25519 项目发布签名、固定公钥和完整文件摘要校验，保留正常 Windows 下载来源与安装提示；不安装自签根、不绕过安全策略。Windows 发布者尚未验证须明确展示。该调整替代下文将付费 Authenticode 作为首发门槛的要求；一次安装、持久绑定、多服务与升级回退目标保持有效。后续可另行启用 Authenticode。

## 1. 建议批准的方案

采用 **GREAT 网页 + GREAT 后台 + 通用本机连接助手 + 服务提供器** 四层结构。

- 网页是用户的主要工作界面：添加服务、浏览资料、选择文献、解析、问答和科研分析。
- 助手每个 Windows 用户安装一次；多个本机 MCP 服务共用助手。安装包不携带账号、配对码或设备令牌。
- 本机 MCP 优先使用 stdio 子进程；远程 Streamable HTTP MCP 由后台直接连接。
- Zotero 首发采用第一方 `great-zotero` MCP 服务包，复用当前 Zotero API 适配器，返回稳定的结构化数据。
- 一般 MCP 先提供工具发现和调用；具有经过验证的 `literature.v1` 能力适配器，才获得文献库专用界面。
- 账号绑定、服务授权、程序安装、日常重连分别处理。授权过期不要求重新下载安装程序。
- 第一版新连接通道只执行批准的读取操作；已有云端报告写回保持原流程，不自动扩展到新通道。

首发支持 Windows 10/11 x64，其他系统网页端照常访问远程来源；macOS/Linux 本机助手列为后续适配。首发不做 Zotero 插件，不做任意命令远程执行，不安装 GREAT 解算软件，不把模型推理及 PDF 解析塞进助手。

## 2. 审核时的实现与可复用部分

| 当前模块 | 已有能力 | 本方案处理 |
|---|---|---|
| `tools/zotero.py` | Zotero Local/Web API、分类/条目/笔记/附件读取、路径与来源校验 | 复用业务适配器，包成第一方 MCP 服务 |
| `tools/desktop_connector.py` | DPAPI 保存凭据、查找 Zotero 目录、运行中网络重试 | 拆成配置库、平台层和通用运行器；补安装、托盘与生命周期 |
| `tools/bridge.py` | 账号隔离、设备令牌、出站轮询、受限任务与文件上传 | 保留 v1；新增通用 v2，修正设备等同于文献连接的模型 |
| `tools/mcp_service.py` | 有界 HTTP MCP 调用、DNS/IP 检查、工具白名单 | 升级协议客户端，保留网络边界，保留结构化结果 |
| `api/tool_services.py` | 文献浏览、来源记录、导入、解析衔接 | 通过兼容门面切到通用来源服务 |
| `ZoteroBrowser` / 文献知识库 | 分类与文献浏览、PDF 导入、科研处理 | 延续用户工作流，替换来源调用与连接状态 |

审核时已确认的缺口：网页不恢复正在进行的绑定；短期授权被装入 ZIP；关闭助手窗口停止连接；MCP 输出被压成文本；v1 任务缺乏完整租约与重复提交语义。

已有 DPAPI 持久化和断网重连应保留，不能重复建设或描述为尚未实现。

部署资料还记载：公网网关向这台 Windows 上的后台转发，并会移除 `Authorization`。这不是已验证的当前生产配置；实施前必须检查实际网关。新设备通道只有通过真实公网认证测试才可发布。

## 3. 总体架构

```mermaid
flowchart TB
    W["GREAT 网页：连接、文献浏览、科研工作区"] --> A["GREAT 后台：账号、权限、来源适配、调用调度"]
    A --> R["远程 MCP：Streamable HTTP"]
    A --> S["后台所在主机的来源：管理员明确配置"]
    C["用户电脑：GREAT Connector"] <-->|"主动发起的 HTTPS 长轮询与结果回传"| A
    C --> M["MCP Client / 子进程管理"]
    M --> Z["great-zotero MCP"]
    M --> O["其他已批准的本机 MCP"]
    Z --> D["本机 Zotero Local API 与获准附件"]
    A --> K["现有文献知识库、解析队列、索引、科研任务"]
```

三条线路分别是：

1. `device`：读取用户电脑资料，后台通过已绑定的助手派发任务。
2. `remote_http`：后台直接连接远程 MCP，完全不要求安装助手。
3. `backend_host`：读取运行 GREAT 后台的主机，沿用管理员边界。即使用户浏览器恰好也在该主机，界面仍标实际主机名称，不能据此向其他账号开放本机资料。

浏览器不直接访问 Zotero 的 23119 端口，不检测磁盘，不持有设备令牌。助手不开放供网页调用的本地 HTTP 端口。网页唤起使用应用协议，状态确认走后台，避免把浏览器跨域及本地网络权限作为主要依赖。

**GREAT 设备任务协议不是 MCP 传输协议。** 后台与助手使用受控业务任务协议；助手内部才以标准 MCP Client 身份管理服务连接。[MCP 传输规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)

## 4. 用户流程和界面

### 4.1 首次使用

网页：`连接中心 → 添加服务 → Zotero → 选择电脑`。

- 已有绑定设备：选中设备，立即检测服务；正常则进入文献库。
- 当前电脑已有助手：点击“打开 GREAT 连接助手”，由应用协议唤起，或将请求转交给已运行实例。
- 助手未响应：展示“手动打开”“首次安装”；不能自动断言未安装，也不自动下载文件。
- 首次安装：下载统一 `GREAT-Connector-Setup.exe`，双击安装；启动助手后打开 GREAT 登录/授权页面，确认账号。
- 首次添加 Zotero：助手自动检测 Zotero 与建议附件目录；用户确认读取范围后启用服务。没有找到目录时才显示选择器。
- Zotero 未启动时显示“等待 Zotero”；开启 Zotero 或本地通信后自动继续检测。

Zotero 本地 API 的启用开关由用户在 Zotero 中打开；助手给出具体说明，不静默修改 Zotero 配置。[Zotero Local API](https://www.zotero.org/support/dev/web_api/v3/local_api)

### 4.2 自动授权与手动授权使用同一协议

自动方式：助手生成配对请求，打开网页授权页，用户确认；助手自动领取完成结果。

手动方式：助手显示 `XXXX-XXXX` 短码；用户在 GREAT 网页的“手动绑定电脑”中输入短码并确认。**短码统一由助手申请，网页确认**，避免两套相反流程。网页发起的快捷连接也会进入同一设备授权流程。

短码过期只重新申请短码；助手和安装程序继续使用。网页刷新后根据账号及请求 ID 恢复状态，不依赖 React 内存保存。

### 4.3 日常操作

网页 `文献知识库 → 来源 → Zotero · 我的笔记本`，显示左侧分类树、中间分页文献列表、右侧摘要/笔记/附件。主要动作：浏览、预览、加入文献库、加入研究材料。

助手状态窗关闭后收起到托盘。安装结束明确展示“登录 Windows 后自动连接”选项，建议默认勾选且允许取消。用户在托盘选择“退出”才停止连接；退出/离线保留授权。设备关机、注销、未联网时不可读取新的本地资料。

| 网页状态 | 判定依据 | 主要动作 |
|---|---|---|
| 已连接 | 设备在线、服务握手成功、来源最近检测通过 | 浏览资料 |
| 设备离线 | 心跳超过阈值 | 打开助手 / 查看设备名称 |
| 等待 Zotero | 助手正常，Local API 不可达 | 打开 Zotero，自动复检 |
| 需要本地通信权限 | Zotero 返回明确权限错误 | 展示设置说明 |
| 等待授权 | 设备/服务尚未获准 | 完成网页或助手确认 |
| 已停用 | 用户或管理员主动暂停 | 启用，继续沿用授权 |
| 授权已撤销 | 明确撤销状态 | 重新授权 |
| 服务准备中 / 更新中 | 下载、安装或握手过程 | 展示阶段与重试 |
| 附件不可用 | 条目存在，但具体文件不可读 | 展示原因，仍允许查看元数据 |

“设备在线”和“文献可读”分别记录；一个账号的另一台电脑在线，不能据此显示“当前电脑已连接”。

现有 `ZoteroAPI._status()` 会将部分上游错误统一转为 502；实施时保留机器可读的上游状态与原因，将连接拒绝、通信未授权、条目不存在和来源改变分开映射。界面不能靠解析错误文案判断连接状态。

## 5. 助手技术选型与安装更新

| 部分 | 首发选择 | 理由 |
|---|---|---|
| 后台 | 沿用 Python / FastAPI / 现有数据库 | 复用账号、任务和知识库 |
| 网页 | 沿用 React / TypeScript / Ant Design | 复用文献界面和状态管理 |
| 助手核心 | 独立 Python 包，异步网络与 MCP Client | 复用已有适配器，独立锁定依赖 |
| 本机 UI | 轻量 Tkinter 状态/授权窗口 + 托盘组件 | 延续已有窗口，不承载文献分析 |
| 分发 | PyInstaller onedir + Inno Setup 用户级安装器 | 安装一次，避免每次启动解包和用户管理 ZIP |
| 进程监督 | Windows Job Object + 超时/重启策略 | 助手退出时管理自身 MCP 子进程树 |
| 凭据 | 当前 Windows 用户 DPAPI | 复用现有实现，服务间分开保存 |

`PrivilegesRequired=lowest`，安装到当前用户目录，不要求管理员权限；系统策略限制时明确报错，不自动提权。[Inno Setup](https://jrsoftware.org/inno-setup/documentation/topic_setup_privilegesrequired.htm)

建议布局：

```text
%LOCALAPPDATA%/Programs/GREAT/Connector/<version>/    程序版本
%LOCALAPPDATA%/GREATAgent/Connector/
    identity/       安装 ID、账号绑定与 DPAPI 凭据
    services/       已安装服务包及版本指针
    runtimes/       服务需要的受管 Python/Node 环境
    state.db        任务执行记录、状态与授权版本
    staging/        按任务隔离的临时附件
    logs/           脱敏、轮换后的诊断日志
```

首发 `great-zotero` 服务随安装器提供，用户添加 Zotero 时不再下载安装依赖。未来服务包在发布端构建并锁定依赖；用户电脑只下载、校验、安装已发布包，默认不执行任意 `pip install`、`npx latest` 或网站提供的 shell 命令。

注册 `great-assistant://connector/open?request_id=...`。参数只允许固定动作和一次性请求标识；不传设备令牌、文件路径、脚本、启动参数或任意服务器地址。请求标识只用于关联，不能代替账号授权。已有进程通过当前 Windows 用户限定的命名管道接收唤起请求，不能只报“已在运行”。

程序更新与服务包更新均采用：下载到临时目录 → 验证发布签名及哈希 → 停止接收新任务 → 等待当前任务结束 → 原子切换版本 → 握手/健康检查 → 失败恢复上一已验证版本。更新不覆盖 identity；扩大权限需要重新确认。

发布清单由固定公钥验证，必须具备项目签名与密钥保管流程。按用户同日调整，首发 `project-key` 不要求购买 Windows 代码签名证书，也不宣称 Windows 已验证发布者；未来 `authenticode` 模式仍同时检查代码签名。只有哈希的文件不能作为完整发布依据。第一版允许不更新而继续使用兼容旧版；最低协议版本变化应提前提示，不以重复下载安装作为日常修复路径。

Job Object 用于资源和进程生命周期管理，**不等于完整文件系统/网络沙箱**。[Windows 文档](https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects)

## 6. 设备绑定与身份协议

采用类似设备授权流程的交互：设备申请，用户在网页确认。参考 RFC 8628 的短码、长秘密和轮询分离思想；首发实现为自有设备绑定协议，不宣称完整 OAuth 授权服务器。[RFC 8628](https://www.rfc-editor.org/rfc/rfc8628)

1. 助手生成随机 `installation_id` 和 32 字节随机设备凭据 `K`，先通过 DPAPI 原子保存待绑定记录。
2. `POST /api/v1/connectors/device/authorizations` 提交设备显示名、协议版本和 `SHA256(K)`，后台生成高熵 `device_code`、8 位可读 `user_code`、`request_id`。有效期 10 分钟，默认查询间隔 5 秒。助手保存 device_code；只有 user_code 允许展示给用户。
3. 助手打开固定可信 GREAT 域名的授权页，或用户手动输入短码。网页展示账号、设备显示名和短码，要求用户确认是自己发起；确认必须是使用登录 Cookie 和同源校验的 POST，打开网页或 GET 请求不构成批准。
4. 网页确认只批准这次绑定，不批准任意本机文件/MCP 服务。新设备等待明确的服务授权。
5. 助手经设备接口查询状态，并以 `device_code + K` 调用 `activate`。后台比对最初保存的 SHA-256 commitment，在事务内绑定账号并创建 device ID；仅保存凭据哈希。
6. 授权记录有效期内，同 request、同 K 的 activate 重试返回同 device ID；不同 K 被拒绝。激活成功后，即使短码已过期，助手也可用持久 K 请求 `/device/self` 恢复绑定元数据；无需延长短码寿命。尚未成功激活的过期请求重新申请，因此响应丢失不要求重新安装。
7. 完成后原子保存绑定，清理短期秘密。正常设备 API 使用 `Authorization: Bearer K`；浏览器从不接收 K。

短码最多 5 次错误输入/账号/分钟、20 次/IP/分钟；申请请求也限速。长 device_code 至少 32 随机字节；短码不能调用设备工作接口。所有相关响应 `Cache-Control: no-store`，请求体、Authorization 和短码 URL 不进入日志。

身份模型：`账号 → 设备绑定 → 服务实例 → 授权范围`。一个安装可以保存多个账号/站点的独立绑定及凭据，但第一版同时只激活一个绑定；切换在助手中明确确认，先停旧服务。不能简单用 latest.json 把另一个账号的授权带入当前网页。本机长期凭据和配置目录同时限制为当前 Windows 用户可访问。

临时停用、设备撤销、账号停用分开返回机器可读错误码。重新安装、网页登录退出或网络断线不自动撤销设备；网页提供明确“撤销设备”入口。恢复同一设备记录必须证明原凭据所有权，不能只凭 installation_id 或机器名称合并。

## 7. 后台与助手的工作协议

### 7.1 网络连接

- 助手主动向固定 GREAT 域名发起 HTTPS，无入站端口或端口转发。
- 默认一次待命长轮询，最长 20 秒；独立心跳每 15 秒，超过 45 秒显示离线。
- 网络错误采用 1、2、4、8、16、30 秒指数退避并加入抖动；恢复后先对账任务再继续。
- FastAPI 端采用异步等待，等待期间不持有 SQLite 写事务；状态变更通知为加速手段，数据库为事实来源。
- 浏览器只在连接/调用过程中轮询任务状态，页面离开不撤销设备授权。

这些时间是首版默认设计值，实施时通过真实网关测试确认。长轮询客户端读超时建议 30 秒，网关对应通道至少允许 60 秒。

### 7.2 任务信封

```json
{
  "protocol": "great-device/1",
  "job_id": "uuid",
  "device_id": "uuid",
  "service_instance_id": "uuid",
  "grant_revision": 3,
  "kind": "mcp.tool.call",
  "tool_name": "zotero_list_items",
  "arguments": {"collection_key": "ABCD1234", "limit": 50},
  "request_id": "client-generated-uuid",
  "attempt": 1,
  "lease_id": "random-lease-token",
  "lease_expires_at": "server-time",
  "deadline_at": "server-time"
}
```

owner 由认证和数据库关系决定，不信任任务或网页提交的 owner。助手核对服务实例、授权版本、工具名及参数，再执行。新增控制动作只允许 `service.ensure/start/stop/health` 等固定操作，软件包 ID 来自可信目录，不接受自由命令行。

### 7.3 重试、租约与取消

任务状态：`queued → leased → running → succeeded/failed/cancelled/expired`。

- 每设备默认最多 2 个执行任务、8 个等待任务；同服务实例默认串行。心跳、取消和结果提交不占执行槽。
- 普通工具调用执行超时 60 秒、总期限 90 秒；附件执行超时 180 秒、总期限 300 秒。软件安装独立控制任务，总期限 15 分钟。
- 租约有效期 45 秒，每 15 秒续租；claim 在数据库事务内原子领取，续租与结果发布核对 lease_id、attempt、当前授权及设备/账号状态；租约过期后生成新 lease_id，旧执行者不能覆盖结果。
- 以 `(owner, request_id)` 唯一定位幂等请求，保存不可变请求的规范化摘要，覆盖 device/service、kind、tool_name、arguments、grant_revision 及来源范围。摘要相同才复用同一任务，任一字段不同均返回冲突；查询既有结果仍重新验权。
- 助手本地保存执行状态和结果摘要。重复派发先查询记录；后台以条件更新提交结果，相同租约和结果摘要的重试返回已接受，不同摘要返回冲突，必须检查实际更新行数。不把回传失败改写为工具执行失败。
- 已批准的只读工具最多执行 2 次，且受任务总期限限制；不承诺恰好执行一次，只保证有效结果发布一次。进程管理/安装按期望状态幂等执行。将来开放写操作时，结果不确定必须显示 unknown_outcome，不能套用读重试。
- 取消先写入后台终态，再按对应 MCP 版本尽力通知服务。服务不响应时仅可终止助手自身管理的 MCP 子进程，不杀死用户的 Zotero 或外部服务；终态之后的结果或上传一律不发布。远程服务无法证明已终止时明确记录取消状态与远端执行不确定性。
- 设备、服务或账号被撤销时：禁止领取新任务，取消未完成任务，结果发布与知识库提交阶段再次验权。

### 7.4 文件通道

PDF 不放进 JSON/Base64 任务结果。第一方服务把附件复制到本次任务专用 staging，返回只对该任务有效的 artifact handle 和元数据。助手验证 handle 与任务/服务的关联、真实路径位于 staging、无符号链接逃逸，再流式上传。

后台创建带 job/lease 归属的上传记录，先写 `.part`，校验 PDF 头、大小和 SHA-256，并再次校验当前授权与租约后转为可发布文件。相同 artifact ID 和摘要的重复提交幂等返回，不重复落库。首发最大 50 MiB，延续项目现有上限；断线可从头重新上传，分片断点续传不在首发承诺中。

取消、超时或授权撤销后的临时文件不能导入。独立清理任务最迟在终态后 24 小时清理临时文件，不依赖设备继续在线；活跃上传不按简单文件年龄清理。网页预览原件采用账号校验的短期后端缓存；持久科研分析走正式导入。

第三方工具返回的 file:// 路径或下载 URL 不会被自动读取/上传；只有经批准的附件适配器才能产生可信 artifact handle。

## 8. 通用 MCP 运行器

### 8.1 服务目录与执行

管理员维护版本化的服务目录，普通用户可启用已发布条目。清单包含：provider_id、版本、平台/架构、包摘要和签名、最低助手版本、包内入口、传输方式、配置 schema、工具策略和能力适配器版本。

示意：`great-zotero / 1.x / windows-x64 / stdio / literature.v1`。这是计划中的服务标识，不是现成可下载产品。

安装和启动入口只从签名清单中读取；包内路径必须规范化并落在该包目录。禁止路径穿越、shell 拼接和继承完整环境变量。只传服务所需的配置与凭据，不把设备 token、其他服务密钥、Codex 配置传给子进程。

每服务实例拥有独立配置/工作目录/MCP 会话。进程按需启动；本机服务空闲 10 分钟可退出，助手继续在线。读取任务到来再启动，安装包继续保留。连续崩溃 3 次/5 分钟后暂停重启，显示具体修复入口。

### 8.2 MCP 协议能力

- 采用官方 MCP SDK 的固定依赖版本，实施阶段提交独立锁文件；不复用用户机器中的全局 SDK，也不在启动时追随 latest。
- 首发设计支持现代 `2026-07-28` 和兼容 `2025-11-25 / 2025-06-18 / 2025-03-26` 两类适配器；P0 验证 SDK 与版本覆盖，P2 对每种传输逐项验收。03-26 是现有 HTTP 客户端已经接受的版本，必须保留兼容。不能把旧 initialize 实现宣称为全版本支持。
- 各适配器提供工具发现分页、tools/call、取消和受支持的进度通知；不声明未实现的 sampling、elicitation、prompts、通用 resources 能力。
- stdio 严格区分 stdout JSON-RPC 与 stderr 日志，持续读取并限量保存日志，避免管道堵塞；HTTP 处理 JSON/SSE，按已协商的版本分别处理请求与生命周期。
- tool catalog 保留 inputSchema、outputSchema、annotations 和 catalog hash。发现变化后重建界面，但新增工具不自动获准。
- 保留结构化结果，按 outputSchema 校验；文本块仅用于展示或明确约定的 JSON 兼容回退。结构化数据不通过模型提取，也不靠正则解析 Markdown。[工具结果规范](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)
- 工具标识使用 service_instance_id + tool_name，避免同名工具串服务；模型只获得当前任务允许使用的工具集合。

| 协议范围 | 启动与版本确认 | HTTP 与取消 | 首发验收 |
|---|---|---|---|
| `2026-07-28` | server/discover；每请求声明版本与能力 | POST 的 JSON/SSE 响应，无协议级 session/GET 流；HTTP 通过关闭请求流取消，stdio 使用取消通知 | stdio 和远程 HTTP 均验收 |
| `2025-11-25 / 2025-06-18 / 2025-03-26` | initialize 与能力协商 | 按该版本处理 session、SSE 和取消通知 | 保留既有服务兼容，分别验证；不要求旧服务具备后续新增的结构化能力 |
| 其他版本/扩展 | 不推测兼容 | 返回具体不兼容原因 | 不在首发支持承诺内 |

现代协议已经改变握手和 HTTP 会话模型。发现/回退遵守各传输的兼容规则：识别到现代版本错误时在其支持范围内选择版本，不能当作旧服务错误盲目回退；探测结果缓存于当前服务配置/进程生命周期。[MCP 版本兼容](https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning)、[HTTP 版本差异](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http)

第一方 great-zotero 默认提供现代协议，并提供受测的 2025-11-25 兼容模式。若 P0 发现所选 SDK 缺少必要支持，应在实施计划中明确补适配器或缩小首发版本范围并交用户审核，不能发布未经验证的兼容承诺。

现有 `MCPHTTP.call()` 以工具名称包含 write/delete 等关键词来拒绝操作，这不能证明只读。新通道以审核后的工具/参数策略为准；annotations 是辅助信息，不是授权凭证。

### 8.3 支持边界

第一版支持“目录内受管 stdio 服务”和“管理员配置的远程 Streamable HTTP 服务”，后者先沿用已有 Bearer/无需凭据类型。需要 OAuth、特殊回调或未实现客户端能力的第三方服务，明确显示暂不支持；不宣称连接任意 MCP 都能立即工作。

不开放用户在网页填写任意本机可执行路径、npx/uvx 命令或任意内网 URL。自定义本机服务及远程 OAuth 作为单独扩展阶段。

## 9. Zotero 文献能力层

### 9.1 第一方服务而非重复发明文献解析

把现有 `ZoteroAPI` 抽为可打包的小型业务依赖，第一方 MCP 服务调用官方 Local API 与现有附件路径校验。它是标准 MCP 服务，首发默认只读。网页和科研任务通过后台的 `LiteratureProvider` 门面使用它。

不要求用户安装 Codex 或 54yyyu 的 zotero-mcp-server；也不读取用户 Codex 配置。现有第三方 Zotero MCP 可以在未来作为高级来源接入，但必须通过结构化能力适配测试后才能使用文献库专用界面。

第一版使用 Zotero Local API，要求 Zotero 运行；不额外增加 SQLite 直读缓存一致性机制。未来如需要关闭 Zotero 后读取，再独立设计只读快照。

### 9.2 结构化能力

GREAT 定义版本化业务能力 `literature.v1`，它是应用层契约，不是 MCP 官方标准能力。

| 业务能力 | 第一方 MCP 工具 | 网页用途 |
|---|---|---|
| 连接健康与库身份 | `zotero_health` | 区分设备在线、API可读、库变化 |
| 可见文献库/分类 | `zotero_list_libraries` / `zotero_list_collections` | 选择库、显示分类树 |
| 检索与分页 | `zotero_list_items` | 关键词、作者、年份、标签、分类筛选 |
| 元数据 | `zotero_get_item` | 摘要、DOI、作者、日期 |
| 子项与笔记 | `zotero_list_attachments` / `zotero_list_notes` | 附件状态、笔记、批注 |
| 文献导出 | `zotero_export_bibliography` | BibTeX/RIS |
| 附件准备 | `zotero_prepare_attachment` | 预览、导入与科研材料 |

所有工具输入限定于已授权库/分类；来源切换不能修改已运行会话的隐含全局库变量。不同库作为明确 source scope，避免并行用户请求串库。

`zotero_list_libraries` 属于新增能力，不能当作已有方法直接包装。P0 验证目标 Zotero 版本的个人/群组库枚举方式：助手首次配置可本地展示可授权库，网页只获得已经批准的库和分类；枚举与权限过滤验证通过后才承诺自动发现。

列表返回 `items / next_cursor / total / total_known / source_instance_id / source_version`。未能证明总量时 total 为 null，不能把当前页长度当总量。cursor 绑定查询、账号来源范围和源版本；库发生变化时返回 `SOURCE_CHANGED`，让用户刷新，不宣称精确快照分页。

适配阶段同时统一当前代码的四处契约：分类补齐分页游标；附件/笔记按底层扫描位置推进游标，不按过滤后条数推进；所有 children 的总数不能当作附件或笔记的精确总数；作者保留结构化 creators，展示字符串单独生成。摘要截断、搜索覆盖范围和不能下推的筛选条件必须明确返回，不能只筛当前页却显示成全库结果。

Zotero 10 的实例标识和本地版本与云端版本分别处理。支持没有 Server-ID 的旧版时标记一致性能力较弱，不冒充可以可靠判断库切换；第一版验收以本机现有 Zotero 10.x 为主。[实例与版本说明](https://www.zotero.org/support/dev/web_api/v3/local_api)

### 9.3 浏览到科研分析

```text
选择来源 → 分页浏览分类/条目 → 查看摘要/附件
       → 选中文献 → 选择目标知识库或研究材料
       → 读取对应附件 → 校验/保存来源快照
       → 复用现有解析队列 → 索引/阅读/问答/科研分析
```

浏览只读取所需元数据，不触发全库 PDF 上传或全库模型处理。阅读一篇原文时，页面明确表现为加载该附件；要进行持久分析，先导入所选目标库。研究任务只使用用户选中或明确授权的来源。

浏览结果及预览缓存归当前账号；导入目标遵循现有私有/共享库 ACL。默认新建个人库，导入共享库时按已有发布规则明确确认。旧 `publish_to_shared_library: true` 兼容接口不直接成为新通道默认值。

沿用 SHA-256 去重、来源版本检查、页码证据和历史快照。来源标识至少记录 owner、source_id、服务实例、Zotero实例、库类型/ID、条目/附件key、源版本、SHA-256、导入时间。设备断线后，已导入且有权访问的材料仍可分析；未取得的本地原件不可假装离线可用。

## 10. 后台接口与数据模型

### 10.1 接口分组

| 路由组 | 认证 | 主要接口 |
|---|---|---|
| `/api/v1/connectors/requests` | 网页账号 | 创建唤起关联请求、查询结果 |
| `/api/v1/connectors/authorizations` | 网页账号 + Origin | 查询/确认/拒绝短码授权 |
| `/api/v1/connectors/devices` | 网页账号 | 列表、命名、暂停、撤销 |
| `/api/v1/connectors/device/authorizations` | 初始申请限速；后续长 device_code | 申请、状态、幂等 activate |
| `/api/v1/connectors/device/self` | 设备 Bearer | 恢复已绑定身份、查询状态 |
| `/api/v1/connectors/device/work` | 设备 Bearer | claim 长轮询、heartbeat |
| `/api/v1/connectors/device/jobs/{id}` | 设备 Bearer + lease | started、renew、result、artifact upload |
| `/api/v1/service-catalog` | 网页账号；发布仅管理员 | 可选服务及平台支持情况 |
| `/api/v1/service-instances` | 网页账号 | 创建实例、配置、启动/停用、测试、授权 |
| `/api/v1/service-instances/{id}/tools` | 网页账号 + 工具授权 | 发现工具、提交调用 |
| `/api/v1/sources` | 网页账号 + 来源 ACL | 文献来源及标准浏览接口 |
| `/api/v1/tool-jobs/{id}` | 网页账号 + 任务归属 | 状态、结果、取消 |

设备协议只允许放在 `/connectors/device/` 前缀下，不能混入浏览器管理接口。浏览器不能提交 raw executable、owner、服务端文件路径。

文中的“v2”指相对现有 Zotero bridge 的第二代连接架构；HTTP 沿用项目 `/api/v1` 命名空间，新的设备信封从 `great-device/1` 开始独立版本化，三者不混用。

耗时操作提交后返回 HTTP 202 和 job ID；网页显示进度并可取消。旧同步文献接口可保留有界等待门面，但不能在 async 事件循环中同步阻塞等待设备。

### 10.2 数据模型

继续使用现有应用数据库，新增独立 `connector_schema_version` 和事务迁移；设备量或写入量达到容量门槛后再评估独立队列存储。

| 新表 | 关键字段/约束 |
|---|---|
| `connector_authorizations` | request_id、device_code_hash、user_code_hash、token_commitment、owner(批准后)、expires、status；终态不可回退 |
| `connector_devices` | device_id、owner、installation_id、token_hash、token_version、platform、version、status、last_seen |
| `service_catalog_releases` | provider_id、version、manifest_digest、发布状态、兼容范围；发布版不可原地修改 |
| `service_instances` | id、owner、runner_type、device_id可空、provider_id、release、config、enabled、health；禁止跨owner引用 |
| `service_grants` | instance_id、owner、revision、allowed_tools、source_scope、local_approval_digest |
| `external_sources` | source_id、owner、instance_id、adapter、scope、source_identity、legacy_connection_id可空 |
| `connector_jobs` | job_id、owner、device/instance、request_id、request_digest、state、attempt、lease、deadline、result_digest；owner/request_id唯一 |
| `connector_artifacts` | artifact_id、job_id、lease、owner、大小/hash、状态、到期时间；绝不采用客户端绝对路径 |
| `connector_migrations` | legacy_connection_id、device/source映射、迁移状态；保留旧引用 |

网页只显示来源与设备的公开字段；设备 token 仅存 hash，本机密钥仅 DPAPI。远程 MCP 凭据按账号及服务实例加密保存，延续当前后端 Windows 凭据设施；跨系统部署需先补对应密钥保管实现。

`service_instances.config` 只存允许同步的业务配置与本地配置版本摘要。本机密钥、真实执行入口、完整本地路径和运行参数留在助手；目录授权在本机窗口确认，后台保存 scope 标识及授权摘要。普通账号可管理自己的设备和目录内服务实例；服务目录发布、远程 endpoint 配置和 backend_host 来源仍要求管理员。

## 11. 权限和网关边界

首发采用批准服务目录、固定工具及来源范围。目录隔离、参数校验和只读策略能减少误操作，不能声称第三方原生进程没有其他用户权限。未经审核的本机 MCP 不进入普通用户的一键安装目录；真正运行任意第三方服务需要额外操作系统隔离设计。[MCP 安全指引](https://modelcontextprotocol.io/specification/2025-11-25/basic/security_best_practices)

助手只接受：有效设备身份 + 有效服务实例 + 用户确认的本机范围 + 获准工具 + 合法参数。服务安装、权限扩大及凭据修改必须来自用户操作，模型工具调用不能触发这些控制动作。新权限取后台配置与本地批准范围的交集。

本地路径授权在助手侧执行，拒绝磁盘根目录、符号链接/目录联接逃逸。远程 HTTP 保留 DNS/IP 固定与内网访问限制、TLS 校验和独立凭据，不能因换用 SDK 丢失现有 SSRF 防护；SDK 接入阶段必须验证自定义 HTTP transport 支持。

路径范围由第一方服务配置和实际路径检查落实，不依赖 MCP roots 提示。现代规范已弃用 roots，且明确它不构成访问控制。[MCP roots 说明](https://modelcontextprotocol.io/specification/2026-07-28/client/roots)

网关需分别处理网页路径与设备路径：

- 网页路径继续使用会话、同源写校验和既有登录限制。
- 新设备路径保留 Bearer 头，转交应用专门校验设备身份；只免除浏览器 Cookie/Origin 流程，不免除认证、Host/TLS、账号启用和归属校验。
- 授权初始申请是唯一受限的无设备凭据流程，靠申请限速、长秘密和网页批准完成后续绑定。
- v1 `/tool-bridge/device/` 保留独立兼容规则。上线前必须使用另一台机器经公网验证，不用同机 loopback 测试替代。

日志只记录任务/设备ID、工具名、耗时、字节数和错误码。诊断包默认不包含凭据、配对码、完整用户路径或文献全文。

## 12. 从现有实现迁移

1. 新增通用 v2 表及路由，v1 桥接继续工作；先不替换旧设备 token，不删除任何旧连接/文献来源记录。
2. 旧连接在新页面显示为“旧版 Zotero 连接”。旧账户的 local/web 来源先通过兼容 adapter 接入统一来源列表。
3. 通用助手安装后，只有当前 Windows 用户可以解密的旧配置才会被识别。用户确认一次迁移；使用原 token 证明旧连接归属，再完成新设备绑定。
4. 原 token 只能批准原 Zotero 范围，不能自动升级为任意本机服务权限。扩展服务必须另行授权。
5. 迁移保留 source_id 与 legacy_connection_id 映射、库范围、历史导入和引用；健康检查通过后原子切换执行器，同一来源不能由新旧客户端同时消费任务。
6. 失败恢复旧执行器，保留原程序与凭据；不能要求删除旧配置后“重新开始”。多条旧连接仅在本机同时证明所有权时合并为同一个设备，不能凭同名推断。
7. 当前 owner 工作站可继续走 backend_host 直连，不为复用该电脑上的 Zotero强制额外安装助手。

计划修改范围：

| 范围 | 文件/目录 |
|---|---|
| 新通用助手 | `connector/`（新增独立包、锁文件、平台层、运行器和打包入口） |
| MCP/来源抽象 | `backend/src/great_agent/tools/providers/`、`tools/mcp_service.py`、`tools/zotero.py` |
| 通用接口与存储 | `backend/src/great_agent/api/connectors.py`、`api/service_instances.py`、`api/sources.py`、新 connector repository |
| 兼容与授权 | `api/tool_bridge.py`、`api/tool_services.py`、`web_auth.py`、`tools/bridge.py` |
| 网页连接中心 | `frontend/src/components/ToolServicesHome.tsx`、`ToolServices.tsx`、`BridgeManager.tsx`、`ZoteroSimpleConnect.tsx`、`MCPServices.tsx` |
| 文献浏览与客户端契约 | `ZoteroBrowser.tsx`、`frontend/src/api/tools.ts`、新通用 API types |
| 分发与部署 | 新 connector 构建/安装脚本、现有 `scripts/build_zotero_desktop.py` 兼容、网关配置与部署文档 |

精确拆文件和依赖锁定在用户审核方案后进入实施计划。2026-12-09 首轮实现已经落地，实际完成范围与尚未验收项见 [验收记录](../../validation/2026-12-09-great-connector-mcp.md)；本设计中的目标不等于都已发布。

## 13. 分阶段交付与退出标准

| 阶段 | 内容 | 必须达到的结果 |
|---|---|---|
| P0 协议及网关验证 | 固化契约、SDK 的现代/兼容版本覆盖、网关鉴权、设备模型 | 测试设备通过公网配对和读任务；跨账号请求被拒绝；协议适配可行性明确 |
| P1 通用助手基础 | 用户级安装、托盘、协议唤起、持久绑定、恢复 | 无 Python/Node/Codex 的干净 Windows 环境完成一次安装；重启/断网无需重装 |
| P2 MCP 与 Zotero 端到端 | stdio监督、结构化能力、文献浏览/导入 | 网页完成分类→分页→选PDF→解析→科研材料；双MCP实例不串服务 |
| P3 迁移与发布 | 旧配置迁移、签名更新、回滚、错误状态 | 旧来源引用保留；程序更新不丢授权；旧客户端兼容通过 |

四阶段共同组成首个可用版本，不把“安装器已生成”或“设备在线”当作产品完成。远程 OAuth、自定义本机命令、写操作、跨平台助手和 Zotero 插件均另行立项。

## 14. 验收清单

以下是实施验收要求，不是已经测得的结果。

1. 干净 Windows、无 Python/Node/Codex：一个安装器即可启用 Zotero；无手动解压/配置文件/命令行。
2. 刷新网页、重启助手、重启电脑、休眠恢复、断网恢复：不重新安装，不重复创建设备。
3. 配对码过期、配对响应丢失、本地保存中断：可恢复或重新授权；不要求换安装包，不产生重复绑定。
4. 助手先启动而 Zotero 后启动：自动从等待变为可读；关闭窗口保持后台，显式退出会停止。
5. 至少两个独立 MCP 测试服务同时运行，包含同名工具、不同凭据和不同来源范围；串行/并发都不能串服务。
6. 现代/兼容协议的 stdio 与 HTTP 均通过互操作测试；tools/list 分页、无 structuredContent、输出 schema 错误、协议不兼容、stdout 污染、stderr 大量日志、子进程崩溃/重启都有明确状态。
7. 超时、取消、租约过期、重复投递、重复上传、设备撤销、账号停用：不重复发布文献，不接收迟到结果。
8. 跨账号 device/source/job/artifact ID、恶意文件路径、篡改安装包、未知工具均被拒绝。
9. 本地库、群组库、分类范围、链接附件、附件不存在、库身份变化、分页期间条目变化得到正确结果或明确提示。
10. 正式导入进入既有解析和研究材料链路，SHA-256去重、私有/共享权限、页码引用和来源版本不退化。
11. 通过实际公网域名与另一台用户电脑验收；网关不丢设备凭据，非设备接口保持原会话保护。
12. 更新失败回滚、旧连接迁移失败回退均保留绑定；整个过程中不要求用户重复下载安装。

首版体验目标：设备断线后 45 秒内网页反映离线；网络恢复后不超过下一次 30 秒退避再尝试。暖连接普通列表目标 5 秒内返回（受控网络、正常 Zotero），冷启动独立显示进度。大量附件传输不承诺固定耗时，展示实际进度。

## 15. 请用户审核的决策

| 决策 | 本方案建议 |
|---|---|
| 主入口 | 网页统一连接中心与文献工作区；助手只做连接和运行管理 |
| 首发平台与安装 | Windows x64 用户级一次安装；明确可取消的登录自动启动；关闭窗口收起到托盘 |
| 首发本机服务范围 | 可信目录中的服务，首先提供第一方 great-zotero；不开放任意远程命令安装 |
| Zotero实现 | 复用既有适配器封装真实 MCP，稳定 JSON 文献契约，暂不依赖第三方 Markdown 输出 |
| 数据和权限 | 新通道先只读；按选中文献读取/导入；保留私有/共享目标库规则 |
| 迁移与发布 | v1兼容、来源ID保留、签名更新、真实跨机公网验收后发布 |

审核通过后，按 P0–P3 拆分实施计划；任何不同意的行可单独调整，无需推翻其余设计。
