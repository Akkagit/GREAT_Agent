# Zotero 服务接入调研与技术方案

调研日期：2026-12-06。状态：供用户审核的技术方案，尚未安装Zotero工具、修改连接或实施产品功能。

## 结论

将Zotero作为“技能管理”中的工具服务管理，在“文献知识库→文档与解析”使用。
第一版以官方Local/Web API提供受控连接，Python实现可采用Pyzotero；在同一工具网关预留MCP后端。
CLI作为Codex桌面协作和运维可选入口，不让网页用户或模型直接执行任意shell。
若优先要求使用现成MCP，则通过相同网关接Pyzotero MCP或54yyyu/zotero-mcp，保留相同页面与权限模型。

不是将一个名为Zotero的SKILL.md安装成功就视为服务可用。服务需要运行时、连接、凭据、工具映射及业务范围。
本结论是结合当前GREAT实现提出的工程选择，不是Zotero官方指定架构。

## 已核对的现状

- GREAT现用AgentScope 2.0.11，已安装包包含MCPClient、StdioMCPConfig、HttpMCPConfig、MCPTool。
- 现有技能库是所有账号共享的不可变ZIP版本，运行时主要加载说明与参考文本；不执行技能附带脚本。
- 当前great-assistant.json仅声明document_parser，映射pdfplumber/Docling；没有通用工具服务注册与连接生命周期。
- 文献引擎的允许工具集合和工具预算固定。接外部服务需经网关扩展，不能把发现到的全部MCP工具直接塞给模型。
- 现有材料、会话、文献知识库为共享工作空间。私人Zotero连接不能因此自动共享。
- 本机Codex配置存在Zotero环境字段，但未发现启用的Zotero MCP项；本会话也没有可用的Zotero工具。
  首次沙箱TCP探测失败；排除沙箱限制后确认127.0.0.1:23119可达，GET /api/返回200、
  Zotero-API-Version=3、Zotero-Schema-Version=44。这证明本地API可连接，尚不能据此判断桌面软件版本或云端权限。
  本次没有使用已有API凭据请求私人文献库，没有把Codex凭据迁移到GREAT。

## 官方服务与开源候选

### Zotero官方API

- 云端：HTTPS api.zotero.org，API v3；个人库users/{id}、群组库groups/{id}。
- 本地：127.0.0.1:23119/api，需要Zotero开启本地通信。本地读取无需Web API key。
- 写入能力随桌面版本而异；当前官方文档说明Zotero 10+本地写入需运行时授权的本地key。
  不假定部署机器已升级，也不把Web API key当作本地写入key。
- 官方全文接口返回content和indexedPages/totalPages或indexedChars/totalChars；索引文本可能不完整，不能假定有页级坐标。
- 本地附件/file可返回file://重定向，不等同于HTTP文件下载。
- 云端元数据同步和文件同步分开；有条目不代表有可下载PDF。WebDAV或linked_file不能一概通过云端/file取得。
- 增量同步使用library/object versions及条件请求。较新本地实例有Server-ID；本地与云端version不能直接比较。
- 处理分页、Backoff、429/503 Retry-After；并发和批量请求遵守官方约定。

来源：
- https://www.zotero.org/support/dev/web_api/v3/basics
- https://www.zotero.org/support/dev/web_api/v3/local_api
- https://www.zotero.org/support/dev/web_api/v3/fulltext_content
- https://www.zotero.org/support/dev/web_api/v3/file_upload
- https://www.zotero.org/support/dev/web_api/v3/syncing
- https://www.zotero.org/support/sync

### Pyzotero

Python API v3封装；当前文档同时提供可选CLI和MCP。MCP默认只读，写入需显式开启。
适合GREAT现有Python后端，或作为较轻的本地只读MCP候选。HTTP MCP文档明确未内建认证，
因此只能在受控本机/隔离网络使用，远程接入需额外认证边界，不能直接公网暴露。
Pyzotero是第三方库，不是Zotero官方认证服务。

来源：https://pyzotero.readthedocs.io/en/latest/ （含CLI、MCP、HTTP transport章节）

### 54yyyu/zotero-mcp

同一zotero-mcp-server软件包提供MCP、zotero-cli及Zotero内聊天插件，文档有Codex本地stdio配置。
支持检索、元信息、附件、笔记、批注、书目导出及可选写入/语义检索等；CLI有结构化JSON输出。
本地读取当前默认SQLite快照后端，可配置API后端；默认行为不能直接用于多账号共享服务器。
全文展示默认10页，索引提取默认50页，并有嵌入/分块上限；“工具名fulltext”不保证完整论文。
MCP/CLI为MIT，Zotero内插件目录采用AGPL-3.0-or-later，不能将整包许可笼统当作单一MIT。
MCP HTTP可配置独立Bearer token，但其单一token不是GREAT多账号ACL。

来源：
- https://github.com/54yyyu/zotero-mcp
- https://github.com/54yyyu/zotero-mcp/blob/main/docs/configuration.md
- https://github.com/54yyyu/zotero-mcp/blob/main/docs/cli.md
- https://github.com/54yyyu/zotero-mcp/blob/main/docs/tools.md
- https://github.com/54yyyu/zotero-mcp/blob/main/docs/getting-started.md

### 其他候选

gyger/mcp-pyzotero仓库页面标明已归档（2025-11-20），不作为新生产接入首选。
ChanglinWu/zotero-claude-bridge属于Zotero插件+Claude Code技能路线，需要安装桌面插件，
适合后续桌面联动研究，不作为第一版网页平台必需依赖。

来源：https://github.com/gyger/mcp-pyzotero 、https://github.com/ChanglinWu/zotero-claude-bridge 。

### SkillHub检索

执行skillhub search zotero，首次受限网络失败，正常网络重试后获得候选：
- @clawhub_terwox/zotero，1.0.0：Web API/命令行操作说明，含读写和书目管理。
- @clawhub_qyqsdtc/zotero-mcp，1.0.0：MCP使用技能说明。
- @user_d07381f9/zotero-cli，0.1.0：命令行文献库、笔记、附件操作说明。
- @clawhub_sun2001/zotero-literature-review，1.0.0：文献综述工作流。

以上仅核对搜索元数据，未下载审计包内脚本，不能声称安装即可在GREAT执行。
技能包、MCP/CLI可执行程序、Zotero数据源是三个不同交付物；重名不代表相同来源。

## 与Codex协作方式的关系

Codex是MCP host，可管理stdio/Streamable HTTP服务、工具允许列表和调用策略；
具备shell的会话也可由技能引导调用CLI。GREAT是另一个独立host，不继承Codex配置和授权。
可以借鉴连接测试→能力发现→选择工具→限定材料→调用留痕的交互，不能共用全局凭据或任意shell权限。
同机stdio服务进程一般由各host分别启动；HTTP复用必须是独立认证的服务连接。

来源：https://developers.openai.com/codex/mcp （重定向至OpenAI MCP官方文档）。

## 推荐架构

```text
技能管理（技能 / 工具服务）
  └─ Zotero服务定义（全站共享、管理员维护）
       └─ 连接实例（账号私有，或管理员明确授权的团队库）
文档与解析 → Zotero文献浏览器
  └─ GREAT Tool Gateway（身份、库范围、工具允许列表、预算、日志）
       ├─ 官方API适配器（Local/Web；第一版默认）
       ├─ MCP适配器（stdio/Streamable HTTP；相同工具契约）
       └─ CLI适配器（后续；固定程序+参数数组+JSON，不经过shell）
  └─ 选中文献附件 → 文件SHA256 → 现有解析缓存 → 固定文献版本
       └─ 文献对话 / PaperJoy → 已有全文阅读与页引用
```

主路径不依赖模型“自己读配置”或“猜命令”。页面操作和模型调用同一个业务网关。
Zotero负责文献管理和附件来源；解析器负责PDF规范产物；技能负责阅读策略。
同一任务只选择一个解析器；可审计的外部解析产物以后通过现有适配器契约接入。

## 前端交互

顶栏继续“实验工作台 / 文献知识库 / 科研分析”。
右上“技能管理”内部增加“工具服务”页签，Zotero卡片展示已安装/未配置/已连接/离线、
版本、连接范围、只读/可写、可用工具、测试连接、停用及更新；不显示密钥原文。
管理员安装或更新共享服务定义，用户配置自己拥有的连接；连接认证不随技能导出。

在文献知识库“文档与解析”中增加“本地上传 / Zotero”来源切换。
Zotero区域依次展示连接/文献库、分类树、检索及标签、结果列表与附件状态。
支持查看元信息、笔记/批注、选取特定PDF附件、“导入并解析”、跳转Zotero原文。
明确区别未下载附件、只有书目、索引不全、已入库和原文件更新。
Zotero不是“解析方式”，不混入pdfplumber/Docling下拉框。

## 连接位置与多账号边界

1. 后端与Zotero同机：后端访问本机23119；由管理员定义团队可用的库/分类范围。
2. 用户云端库：后端根据当前GREAT账号加载对应凭据，只访问授权的个人/群组库。
3. 远程用户本地库：需要其电脑运行配对桥接器，主动连接GREAT并传输被授权数据；
   或用户改用云端连接。HTTPS网页不直接扫描用户磁盘/读取远程localhost，不公开转发23119。

共享的是服务软件与技能定义，不是私人连接或私人文献库。
第一版基于当前共享工作空间，私人连接的原始搜索结果只在该账号连接页面浏览，
不能写入共享会话历史。只有明确选择并确认“导入后团队可见”的文献才进入现有共享库和对话。
若要私有文献直接参加模型对话，需先扩展文档/会话/报告/引用/事件流的端到端ACL，
不能仅把connection_id设为私有就认为缓存、历史和报告不会泄露。
这是影响范围的产品决策；建议第一版团队群组库优先，私人连接导入需明确发布确认。

## 工具与身份

首批网关契约（拟议名称，不冒充现有第三方工具名）：
- zotero.search_items：限定库与分类、分页返回简短元信息。
- zotero.get_item：指定条目的元信息、附件摘要。
- zotero.get_notes：指定条目笔记/批注；保留类型，不当成作者原文证据。
- zotero.resolve_attachment：返回受控附件句柄，由后端读取，绝不把任意文件路径交给模型执行。
- zotero.import_selected：只接用户已确认的选择；模型不能借此自动发布私人文献。
- zotero.save_report_note（第二阶段）：预览后明确写回报告摘要/链接，幂等创建，版本冲突检测。

浏览分类、批量导入等UI后台操作无需全部暴露为模型工具。
模型只加载该轮启用的最小工具集，最多从已授权团队范围查找；按已有预算管理。
服务发现的工具描述和readOnlyHint仅是提示，真正的读写与库范围由GREAT强制校验。
不共用带可变“当前库”状态的MCP会话；连接池按账号、连接、库范围、配置版本隔离。
管理服务和授予写入权限不由第三方技能自行完成。

来源：https://modelcontextprotocol.io/specification/2025-06-18/schema 。

## 解析缓存、引用与省token

外部标识采用connection/backend namespace + library_type/id + item_key + attachment_key，
保存item/attachment版本、本地server-ID（可用时）、来源uri和抓取时间。
跨local/web的同key不能直接当作同版本；文件SHA256才用于字节去重。

1. 浏览列表只取元信息，不让模型读取整库正文或建立第二套大模型向量库。
2. 选中附件后核对可访问性、文件大小和哈希。
3. SHA256+解析器版本/配置/适配器版本命中即复用现有解析产物。
4. 首次出现的文件执行一次选定解析器，保存不可变版本；元信息/笔记变化不重解析PDF。
5. Zotero索引文本用于检索或临时查看，不能凭fulltext调用成功声称完整页覆盖或精准页引用。
6. 完整报告继续使用GREAT单份正文+固定页证据；图表/公式需要对应原文或视觉验证。
7. 外部服务已有结构化、完整、可校验的页级解析产物时，经过ParsedDocument适配再复用，
   不同时解析两遍，也不把无坐标文本伪装成已验证页面跨度。

省token取决于实际发送的工具schema、正文、结果和缓存；不能笼统声称CLI天然比MCP省固定百分比。
GREAT可在两种后端上投影同一最小工具集。连接测试、列表浏览和导入不需要模型调用。
MCP/CLI调用时长与附件下载单独记录，模型tokens仍用供应商真实usage，避免双计费统计。

## 写回与更新

第一版只读Zotero，支持导入、解析、阅读；第二阶段增加“保存到Zotero笔记”，展示内容、
目标条目和目标库后提交。多对象写入处理部分失败，使用版本前置条件及幂等键防重复笔记。
较旧桌面版需要走Web写回并等待Zotero同步，不能承诺本地即时显示。
不默认开放删除、批量改标签、合并条目或改PDF；需要时单独设计。
远端删除与授权撤销停止后续访问；此前明确发布的共享导入副本属于独立材料，
是否保留由导入时的共享策略决定，不能后台静默删除历史材料。

## 运行时与持久化建议

拟新增tools/registry.py、tools/gateway.py、tools/zotero_api.py、tools/mcp_adapter.py，
api/tool_services.py、api/zotero.py，独立工具连接与来源映射repository及正式迁移。
前端SkillsManager扩工具服务区域，KnowledgeLibrary增加Zotero来源视图。
Skill ZIP导出不包含密钥；新服务清单采用版本化schema，兼容现有解析器清单，不能直接加字段后破坏旧严格校验。

建议实体：tool_definitions、tool_connections、tool_grants、external_items、attachment_imports、tool_calls。
connection保存owner_id、scope、library范围、credential_ref、backend、version及状态；
凭据只在后端受限存储，使用系统凭据设施或受保护密钥加密，备份只保留加密值/引用。
MCP进程通过固定版本隔离环境启动；不把任意SkillHub脚本作为命令运行。
不在每个请求运行uvx/npx在线拉取latest，启动/超时/取消和重连由服务管理器负责。
CLI如接入必须固定绝对可执行路径、参数数组、限时限输出、严格JSON，非shell=True。

本地/file读取限定已授权Zotero storage/linked-file目录，解析真实路径并防重解析点越界；
云端文件重定向限制目标并隔离认证头，避免把API密钥转发给无关下载域名。

## 分期与验收

第一阶段：服务管理+本机/云端只读连接+文档来源浏览/导入+缓存与来源绑定；
用一篇已有PDF、一篇首次PDF、多附件条目及无文件条目验证，不要求真实LLM请求。
第二阶段：文献对话受控工具调用、笔记/批注证据区分、书目导出、报告笔记写回。
第三阶段：按需要增加远程个人电脑桥接器、MCP自定义服务、私有会话ACL与增量双向同步。

必测：跨账号连接不可读、私有内容不进共享历史、只读状态无法写、离线/403/429/附件缺失、
本地file路径与云端重定向校验、重复导入/重试、文件更新生成新版本、源版本命名空间、
全文工具10页/部分索引不冒充完整阅读、无二次PDF解析、MCP当前库不串号、令牌与密钥不出现在日志或模型输入。

## 尚需实施时确认的条件

本机Zotero的实际安装路径、桌面版本、附件存储方式与选定库，
以及第一批用户使用团队库还是私人库。此次尚未通过真实Zotero库做端到端兼容验收。
本机API根路径已200，建议首次从服务器同机的本地只读连接开始；
私人库/团队库范围和附件可达性仍需实际接入验收。
