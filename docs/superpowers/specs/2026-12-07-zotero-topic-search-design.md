# great-assistant：Zotero 主题检索与文献盘点设计建议

日期：2026-12-07。状态：第一阶段已实施、验证并加载到本机服务；第二、三阶段仍为设计建议。实施范围与限制见 [功能说明](../../features/zotero-topic-search.md)，验证依据见 [验收记录](../../validation/2026-12-07-zotero-topic-phase-one.md)。下文第 2 节保留设计前的只读调查记录，不代表最终全库相关论文数量。

## 1. 要解决的问题

用户问“文献库中与 B2b 固定解相关的论文有多少篇、分别是哪些”，系统只查了 `b2b fixed solution` 和 `b2b固定解`，随后将两次无匹配写成“检索结果：0 篇”。问题涉及查询策略、可见字段、证据判断和计数约束；不能用补两篇论文或一组固定词表解决。

目标是让 great-assistant 能在当前账号授权的 Zotero 范围内，理解主题、扩大候选召回、读取摘要、核对相关性、去重，并说明扫描和证据覆盖程度。本文的领域词仅是本次验收样例，产品流程必须适用于其他主题。

设计调查阶段只读检查了项目、现有运行记录和 Zotero 连接；实施阶段修改了应用检索流程，没有修改文献库，也没有对真实库全部论文完成相关性审定。以下数字都是工具返回记录或候选数量，不是“B2b 固定解论文总数”。

## 2. Codex + Zotero 的实际对照

| 对照操作 | 实际观察 | 对设计的意义 |
|---|---|---|
| 重试 `b2b fixed solution`，`titleCreatorYear`，limit=20 | Zotero MCP 自动简化为 `b2b`，返回 20 条候选，并提示核对；20 是本次返回上限 | 零结果应触发有记录的回退，回退结果不能直接算作主题命中 |
| `B2b`，`everything`，排除附件，limit=100 | 返回 63 条 journalArticle 书目记录；按 NFKC、大小写和空白归一化标题得到 51 组 | 有重复书目；51 不是 DOI 去重结果，也不是相关论文总数 |
| 标题 ambiguity / phase OSB / phase observable，以及摘要 PPP-AR / ambiguity-fixed，条件取并集 | 返回 25 条，其中 7 个 item key 不在上述 63 条中 | 从方法线索扩展有价值，但新增项包含背景方法，必须再判断关系 |
| 查看分类结构 | 存在 BDS-3 B2b、AR/RTK、Multi-Freq/OSB 等目录；此次 AR/RTK 查询为空 | 分类可辅助定位，不能把某个空文件夹当成全库无论文 |
| 读取候选完整元数据 | 找到标题未提固定解、摘要明确给出宽巷固定解的论文 | 必须提供 abstractNote，不能只给模型标题 |
| 检查实际工具目录 | 当前会话未注册 `zotero_semantic_search`，尽管部分工具描述提到了它 | 本轮召回证据来自关键词、字段查询和模型摘要核验，不能宣传为已验证向量检索 |
| 读取 LEO + wide-lane 论文 PDF | children 返回 PDF 附件记录，但父条目及附件 key 的页读取都报告 No PDF attachment found | 附件存在与正文可读必须分别表示；本次没有成功读取该 PDF |

书目例证，全部来自本次或前一轮读取的库内元数据：

| 条目 | 相关性依据 | 计数时的处理 |
|---|---|---|
| `E652I3DV`，Estimation of PPP-B2b clock constant bias for single-epoch decimeter-level positioning，DOI `10.1016/j.asr.2026.02.045` | 摘要说明估计 EWL/WL FCB，并以顺序模糊度固定获得单历元 WL 固定解 | 可据摘要列为 PPP-B2b 固定解直接相关；标明是宽巷层面 |
| `4JLT6KJ7`，Real-time estimation of multi-frequency phase observable-specific bias for the BDS3 PPP-B2b service，DOI `10.1007/s10291-024-01776-7` | 摘要连接相位 OSB、整数性质恢复和固定解 | 直接相关；合并重复副本时保留各 key |
| `S9AVY35Q` / `I5AJJK79`，Real-time multi-frequency phase OSB estimation from BDS-3 PPP-B2b and Galileo HAS，DOI `10.1088/1361-6501/ae92a2` | 完整摘要明确建立 PPP-AR 模型并比较固定解 | 是同一论文的重复书目，不能重复计数 |
| `TV77AIK3`，Synergistic augmentation of BDS PPP-B2b: integrating LEO constellations and wide-lane ambiguity resolution for instantaneous convergence | 标题直接相关；本条目没有摘要，正文读取失败 | 展示为标题明确相关、待补正文核验；不能虚构实验结论 |
| `X7TC25LY`，Uncalibrated phase delay estimation and ambiguity resolution for BDS-3 six-frequency uncombined PPP with legacy B1I/B3I and new B1C/B2a/B2b/B2a + b signals | 摘要谈 B2b 频点和多频固定；这不等于使用 PPP-B2b 广播改正服务 | 列为相关方法，除非另有证据证明研究 PPP-B2b 服务 |
| `WV5UWAPQ`，Enhancing PPP-B2b Performance with Regional Atmospheric Augmentation | 摘要说明增强和收敛改善，未直接证明模糊度固定 | 保留候选或待核实，不能用“收敛更快”代替固定解证据 |

## 3. 当前代码中的缺口

以下行号对应本轮检查时的工作区；实施前需重新定位，因为工作区已有大量未提交修改。

| 当前文件与位置 | 缺口 | 建议修改方向 |
|---|---|---|
| `F:/GREAT_Agent/backend/src/great_agent/tools/zotero.py:154`，`ZoteroAPI.items`；159 行 | 查询固定为 `qmode=titleCreatorYear`；每页 25 | 提供经校验的模式、游标和明确分页状态；支持在权限范围内读取完整书目元数据 |
| 同文件 46 行，`summary` | 丢弃 abstractNote、parentItem、collections | 按用途返回受控字段；提供可追溯原始文本和规范化搜索字段 |
| `F:/GREAT_Agent/backend/src/great_agent/tools/live_zotero.py:71`，`LiveZotero.search` | 再次缩减字段，仅保留 key/title/authors/date/doi/children；调用记录缺少覆盖信息 | 返回摘要、类型、标签、父子关系、范围和 coverage；加入批量详情读取 |
| 同文件 20 行，`metadata_requested` | 必须出现字面 Zotero 才能命中部分元数据意图逻辑 | 结合“文献库/多少篇/有哪些”等意图识别；不影响原有目录快捷查询 |
| `F:/GREAT_Agent/backend/src/great_agent/runtime/knowledge_chat_engine.py:356` | 实时工具只有库、目录和书目搜索；没有逐篇摘要/证据核验工具 | 接入高层主题检索服务，模型负责计划与关系判断 |
| 同文件 463 行附近 | general 模式没有“库内总数必须有完整覆盖依据”的校验 | 数量由结构化结果计算；模型不直接声明精确库内总数 |
| `F:/GREAT_Agent/backend/src/great_agent/knowledge/conversation_preferences.py:32` | quick 预算只有 2 次模型请求、3 次工具调用、60 秒 | 检索服务内部完成分页/回退；长盘点可恢复运行，不能依赖聊天临时多轮工具调用 |
| `F:/GREAT_Agent/backend/src/great_agent/tools/bridge.py:171` 与 `bridge_client.py:20` | Bridge 仅接受固定 items 参数，尚无 qmode/批量详情等新契约 | 客户端、服务端一起扩展并协商能力；旧客户端明确降级 |
| `F:/GREAT_Agent/backend/src/great_agent/knowledge/retrieval.py:12` | 已有词法/向量融合只针对导入后的固定文档快照 | 复用基础组件，另建账号隔离的 Zotero 元数据索引，不能扩大旧快照的访问范围 |

运行记录还表明：这次连接的 collection_key 为空，允许查询该连接的整个库；会话中旧知识库的名称不能说明实时 Zotero 检索被限制到 Tao 论文。显示范围与实际检索范围应在结果里分别明确。

## 4. 技术路线选择

这是助手基于现状提出的推荐，尚不代表用户已经批准实施。

1. 只调整提示词和同义词：改动小，适合临时止损，但无法保证分页、父子条目归一化、去重和总数真实性。
2. **推荐：在原有 LiveZotero / Bridge 上增加主题检索服务。** 保留账号绑定和设备接入方式，复现已经验证有用的检索工作流；可单独测试召回、证据和计数。新增开发量适中。
3. 全量改接当前 Codex 使用的 Zotero MCP：工具丰富，但当前 Codex 连接是本机 stdio，项目现有 `MCPHTTP` 仅支持 HTTP；项目的 MCP 管理/手动调用页面也不会自动把工具注册到文献聊天。还需解决连接生命周期、每账号库范围、结构化输出和工具白名单，不能当作一键替换。

将来可为第 2 条增加 MCP 适配器，用同一结构化契约接收不同后端。只开放所需的只读工具，不依赖全局切换活动文献库，不将整个 MCP 工具集合交给模型。

## 5. 推荐流程与服务边界

```mermaid
flowchart LR
    A[识别主题与查找/盘点意图] --> B[限定账号和库范围]
    B --> C[多路召回或遍历书目]
    C --> D[父条目归一化与去重]
    D --> E[读取摘要并逐篇判断]
    E --> F[必要时补充正文证据]
    F --> G[程序统计并显示覆盖程度]
```

建议新增 `ZoteroResearchService`，主要入口为 `search_zotero_topic(question, scope, purpose)`。purpose 分为 discover（找候选）和 inventory（盘点数量）。此为接口设计，最终类名与目录细节由实施者决定。

### 5.1 理解问题和范围

模型生成受 JSON schema 约束的计划：实体/概念、关系、别名、查询分支、相关性定义。以本例为例，“PPP-B2b 服务下的固定解”与“使用 B2b 频点的固定解方法”分组展示；固定解再标明 EWL/WL、窄巷或原始模糊度等层次，不混为同一种结果。

没有明确缩小范围时使用当前账号所选连接的完整授权范围；多个连接需分别报告，不能静默选择目录名最像主题的一个。结果显示实际连接和集合范围，不能借用旧知识库标题。集合/标题/摘要均是待分析数据，不能作为改变工具权限的指令。

### 5.2 候选召回与盘点

- discover：短词宽查 → 标题/摘要/标签的多分支字段查询 → 取并集 → 根据候选分布调整查询。全部无结果时仍要报告查过哪些字段和范围。
- inventory：遍历授权范围内的书目，拿到标题、摘要等必要字段后分批审查；搜索排名仅用于优先处理，不能丢掉排名靠后的条目后声称总数完整。
- B2b / PPP-B2b、ambiguity resolution / PPP-AR、WL / OSB / UPD / FCB 等是本例查询候选，不硬编码成所有主题共用词表。OSB 还须区分码偏差与相位偏差。
- 搜索字段采用 NFKC、大小写、连字符及空白归一化，保留原文用于引用；这次摘要里确实存在 `ﬁ` 连字。
- 分类只作导航线索。全库扫描必须包括不属于任何集合的书目，且在指定集合时遵守显式的子集合范围。
- 遍历采用有上限的页请求和稳定游标，识别重复页、空页、截断和库中途变更。不能只依赖响应 total 推断“论文数”。

### 5.3 去重与证据

先将附件映射到父书目、排除独立笔记，再按来源复合键稳定识别；DOI/arXiv 等可靠标识可合并重复副本。标题+作者+年份的相似匹配只能产生待确认合并，标识冲突时保留分别记录。任何合并都保留原 item keys 和证据来源。

每篇输出 relation（直接相关/相关方法/待核实/不相关）、evidence_level（标题/摘要/正文）、relation_reason、原字段或页码与引用片段。分类依据应是研究关系，例如“是否真正使用 PPP-B2b 广播改正并进行模糊度固定”，不能只判断词共现。缺少摘要或全文不可读不等于不相关。

正文读取按需进行，并沿用现有可访问文件和导入授权边界；首阶段不自动上传整个文献库的 PDF。对尚未导入且没有可用只读正文能力的条目显示“待补正文”，不把它当作零命中。第三阶段才扩展经设备授权的定向页读取，并在提取服务返回字段中分别表示附件存在、文件可访问、文本提取成功。

### 5.4 计数与覆盖契约

建议结果结构至少包含：

```text
scope: owner / connection_id / library / collection / include_children
snapshot: source_instance / source_version / observed_at / fresh_or_stale
capabilities: keyword / field_search / abstracts / semantic / fulltext
coverage:
  scan_status: complete | partial | failed
  raw_records_seen / bibliographic_records_seen / source_total_if_known
  unique_papers / screened_papers / unresolved_duplicate_groups
  items_with_abstract / items_with_readable_fulltext / next_cursor
queries: original / expanded / fallback_reason / fields / returned
papers: canonical_id / source_item_keys / relation / evidence_level / evidence
counts: direct_with_evidence / related_methods / needs_verification / excluded
warnings: timeout / permission_change / extraction_failed / index_stale
```

“扫描完整”和“相关性已全部判定”是两个状态。只有范围扫描完整、无未判定条目、无未解决重复组、版本稳定时，才能给出该判定口径下的完整计数；仍需注明依据标题、摘要还是正文。否则输出“目前已确认 N 篇，另有 M 篇待核实”，不得输出“库里只有 N 篇”。零结果也必须遵守这一条件。

数量由后端对去重后的结构化结果计算，前端的计数和列表来自同一数据；模型只生成带证据的解释。标题明确但未核对摘要/正文的条目单列，不混入“摘要/正文已证实”的数字。

### 5.5 与现有执行预算和界面结合

多页读取在服务内部执行，不为每页消耗一次模型工具选择。模型批量处理有界的元数据，并记录条目级成功/失败；遇到截断或格式错误不能把整批静默判为不相关。

第一阶段即用独立、可取消、可恢复的盘点运行记录承载 inventory。可以复用现有任务执行/事件基础设施，但不能复用其他研究任务的语义或把旧知识库挂作检索范围。前端 SSE 断开后可从运行 ID 查询进度；超时返回阶段性结果和恢复游标。增加预算要单独记录并受上限控制，不能仅把聊天模式改成 deep。

界面按事实展示“正在查找候选 / 已扫描 / 正在核对摘要 / 已确认 / 待核实”，最终列出论文、相关依据、证据层级和 Zotero 来源。保留已完成结果，恢复后按 item key/version 去重，避免刷新造成重复模型请求或重复计数。

## 6. 索引、语义检索及权限

首阶段无需向量数据库就能修复本例：完整元数据、多路查询、模型核验和计数约束已经解决主要链路缺口。

随后增加按账号、连接、源实例、库和条目版本隔离的元数据缓存及全文检索索引；保存 title、abstractNote、tags、creators、identifiers、parentItem 和集合关系。增量同步要处理删除、权限收回、条目合并与本机 Zotero 实例替换；缓存结果返回前再次校验账号授权。共享同一 Zotero 后端的多个账户也不能通过缓存绕过各自可见范围。

可再复用现有 ONNX E5 / Qdrant 的嵌入和融合组件，为 Zotero 元数据建立独立索引及命名空间。当前 `KnowledgeRetriever` 面向已导入文档的固定快照，且本地配置没有启用所需嵌入资源；不能宣称它已经覆盖实时 Zotero 全库。

真正配置并验证跨语言嵌入后，discover 可使用词法候选与向量候选融合，再做关系重排。inventory 仍需扫描授权书目，向量 top-k 只帮助排序。向量能力不可用或索引不完整时，必须明确回退状态和覆盖率。

Bridge 扩展需同时修改 API、服务器端作业字段和设备客户端执行映射，增加能力协商和结果大小限制。旧设备不能理解的新参数不得静默忽略。当前只读范围和本机连接管理员限制应继续生效。

## 7. 分阶段交付和验收

**第一阶段：修复回答可靠性。** 实现查找/盘点意图、能力探测、摘要字段、查询回退、分页、去重、证据分类、结构化计数、可恢复运行和覆盖显示。缺失正文标为待核实，语义能力按实际状态报告。

**第二阶段：提高重复查询效率。** 增量元数据缓存、版本失效策略、词法索引、可选且经过实测的跨语言向量索引。避免每次全量重复请求，仍保留完整盘点能力。

**第三阶段：补充正文证据。** 对疑难候选增加受限页读取、可定位引用和附件提取状态；索引正文只在相应授权范围内进行。

验收采用带人工标注的小型固定书目集与真实库抽样两层，报告召回、误判、重复合并和覆盖状态，不能用固定样例通过率声称任意全库检索无漏项。至少覆盖：

- 中文自然语言问题找到英文摘要；标题不含固定但摘要明确的 CCB 论文被召回。
- phase OSB 论文直接相关，B2b 频点方法和仅改善收敛的论文不混入同一直接相关计数。
- EWL/WL 固定与更完整的整数固定分别标明；标题相关但摘要缺失保持待核实。
- 同 DOI 三份副本只计一篇；疑似同名但 DOI 冲突不能静默合并；附件不计为论文。
- 超过 25 条、多页、无集合条目、空 AR/RTK 集合、重复页和库中途变化。
- `ﬁ` 连字、不同连字符、大小写变体和查询回退过程。
- PDF 记录存在但文件/提取不可用；不能假装读过正文。
- Bridge 离线、超时、模型批次截断、权限收回、旧客户端与向量能力不可用。
- 对照另两个主题（如 PPP-B2b/HAS 融合、信号异常检测），验证不是 B2b 固定解专用补丁。
- SSE 断线/刷新后继续同一个盘点；部分结果不被显示为完整总数；跨账号不可读缓存和任务结果。

## 8. 参考依据

- 本工作区上述源码、失败对话的真实工具调用记录，以及本轮 Codex 的 `zotero_search_items`、`zotero_advanced_search`、`zotero_get_item_metadata`、分类与附件工具的只读结果。
- 本机安装的 Zotero MCP `zotero_mcp/tools/search.py`：空结果的简化查询回退；`search_semantics.py`：字段规范化；`toolsets.py`：工具能力条件注册。工具描述不等于该能力在当前会话可调用。
- [Zotero Web API basics](https://www.zotero.org/support/dev/web_api/v3/basics)：查询参数与分页约定；Web API 文档不能替代对本机版本的实测。
- [Zotero Local API](https://www.zotero.org/support/dev/web_api/v3/local_api)：本机只读 API 及实例/版本语义；缓存身份不能只依赖条目 key。

本文未给出“全库最终有多少篇 B2b 固定解文献”，因为本轮目标是对照能力和设计方案，尚未完成全库逐篇审定；63 条、51 个标题组和 25 条扩展结果均不得当作该答案。
