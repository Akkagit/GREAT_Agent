# 文献库管理实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans. Execute task-by-task; user has approved design and requested local implementation, so no additional implementation approval is needed.

**Goal:** 在当前本地 GREAT_Agent 实现已确认的文献库界面、个人/共享权限、持久内容复用及 Zotero 来源管理。

**Architecture:** 保留现有 React/Ant Design、FastAPI/SQLite、解析队列及工具服务。创建会话先接收文件再原子建库；库内授权身份与公共内容产物分离；旧引用保持可解析。按权限/创建、内容索引、Zotero、界面顺序接入并验证。

**Tech Stack:** Python 3.11、FastAPI、SQLAlchemy、SQLite FTS5、可选 ONNX E5/Qdrant；React 19、Ant Design 6、Vitest。

**Spec:** `docs/superpowers/specs/2026-12-07-library-management-design.md`；视觉参考 `outputs/library-management-20261207/preview-v2.html` 及 `management-preview.js`。

## Global Constraints

- 用户已授权本地实现；不部署、不推送、不读取或写入真实 Zotero、不调用付费模型。
- 当前工作分支 `codex/agentscope-p0-p1` 存在大量先前未提交修改；保留现有树，先保存源码基线，不重置/清理/覆盖，不提交混杂修改。
- GREAT 独立解算核心不在范围内。无新增框架依赖。
- 默认个人私有；管理员可创建私有库或发布共享库；管理员身份不授予读取他人私有库。
- 文献对话为首页；保留文档与解析及本地上传/Zotero；MCP 只放技能管理→工具服务。
- 新建页无面包屑、右侧说明和辅助小字；名称、来源、文件选择、清单；按钮在表单下方居中。
- 已完成的文献处理持久复用，内容/处理配置变化才增量更新；兼容旧引用、翻译、原文页图和可选向量检索。
- 用临时数据库/文件和模拟服务测试，不对现有用户数据库自动执行破坏性迁移。

## Review Focus

- 共享库只读用户通过 Zotero 导入、更新、笔记发布绕过管理权限：任务1测试所有写入口。
- 同内容不同库共享缓存泄露私有来源或破坏旧引用：任务2测试库内授权和来源映射。
- 两个任务同时导入、重启或部分失败产生重复计算/空库：任务1和2测试幂等、事务、认领恢复。
- Zotero 书目变更被误判为 PDF 变更，或本地实例切换漏更新：任务3测试分层版本/哈希。
- 切换库、创建取消或异步返回污染会话材料；前端隐藏共享操作但后端允许：任务4交互测试并结合任务1 API测试。

## Task 1: 私有默认、管理权限与创建会话

**Files:** access.py、knowledge_repository.py、api/knowledge.py、api/tool_services.py、api/tool_sync.py、app.py；新增 knowledge/creation.py 或等价职责模块及 test_library_creation.py/test_library_management_acl.py。

**Interfaces:** Base 返回增加 `source_type: local_files|zotero_snapshot`、`publication_status: draft|published`、`can_manage: bool`；list bases 附带 `can_create_shared: bool`。旧共享库视为 published。HTTP create base 默认 private；可信内部仓库 fixture 可兼容原有无身份调用，真实 HTTP 无身份不得获得管理员。

创建 API：POST `/knowledge/creation-sessions` 接收 name/visibility/source_type/request_id；GET 同资源；POST `/{id}/files?filename=...&request_id=...` 接收原始文件流；POST `/{id}/commit` 接收 request_id，返回 `{base, items: KnowledgeAccepted[]}`；DELETE `/{id}` 取消。每项返回 id/filename/status/error，session 返回 id/status/items/base_id 等。request_id 幂等，所有读写按当前账号隔离。新增 POST `/knowledge/bases/{id}/publish`，至少一份就绪文献；部分失败需 `allow_partial=true`。

- [ ] 写失败用例：默认私有、管理员不读他人私有库、成员共享创建/上传/停用/重解析/导入/更新/笔记发布403、共享草稿不可见。
- [ ] 写失败用例：名称+至少一份有效文件提交、同请求重试同库、部分上传失败可重试、取消/过期、提交并发无重复库、服务重启草稿可恢复。
- [ ] 执行失败测试，记录基线；实现统一 require_manage、服务端角色上下文、库状态和创建会话持久化。实现文件原子接收、临时文件清理与幂等提交，保持原文件接口兼容。
- [ ] 新对话默认私有，旧会话保留语义；共享发布事务再次验证权限及就绪状态。
- [ ] 运行定向 API/ACL/上传/会话测试并报告精确接口和修改文件；保存本任务差异供审阅，不提交现有混杂工作区。

## Task 2: 持久内容产物和索引复用

**Files:** knowledge_repository.py、knowledge_models.py、knowledge_chat_repository.py、knowledge_schema.py、knowledge_service.py、knowledge/parser_adapters.py、vector_index.py、retrieval.py；必要新增 artifact schema/repository/helpers；migration/缓存/引用/向量测试。

**Interfaces:** 保持公开 document/version/chunk/page API 标识和结构。artifact 内部由 blob+处理配置确定；库内版本和 ID 是授权外壳。读接口统一解析 alias→内容产物后映射回当前库内身份。全局内容 FTS/向量仅持有一份正文/索引，检索先按当前可读版本限定候选。

- [ ] 写失败用例：相同文件不同库仅一次解析、切片正文/全文索引只保存一次；各库切片 ID 和来源文献不同，私有库不可越权读取。
- [ ] 写失败用例：并发相同指纹、任务取消/租约恢复、旧解析/重解析历史引用、缓存配置变化、禁用源库仍能读已授权目标库。
- [ ] 实现增量 artifact/alias 表及兼容解析层，保留既有物理旧行，能安全关联的旧内容原地登记，不能证明兼容的保留 legacy。独立划分解析/切片/FTS/向量指纹，避免元数据编辑触发 PDF 解析。
- [ ] 同指纹任务合并和持久就绪产物复用；显式重解析支持新版本并保持旧引用。兼容全文阅读、页图、翻译、公式核验，不能只改搜索入口。
- [ ] 可选向量代复用和来源 ID 映射；模型关闭不创建向量；向量不可用回退关键词检索。补充恢复/备份检查。
- [ ] 运行缓存、repository、chat evidence、citation、retrieval/vector 定向测试，审阅后再进入下一任务。

## Task 3: Zotero 建库与分层更新

**Files:** api/tool_services.py、api/tool_sync.py、tools/sync.py、tools/zotero.py、creation 模块；Zotero API/bridge/sync tests。

**Interfaces:** 新增 POST `/tool-services/zotero/connections/{connection_id}/creation-sessions/{session_id}/attachments`，接收 attachment_key、parser、expected_version、expected_server_id；使用现有受限下载链路暂存 PDF，返回创建 session item。提交仍走任务1 commit，来源和权限原子发布。新建时只选本机/bridge连接，已有文档管理保留 web连接。

- [ ] 写失败用例：只能使用本人连接/草稿、共享权限收口、有效附件才提交、设备离线已有快照可读。
- [ ] 保存 parent_item_key/version/metadata_hash 与 attachment/version/blob 分层状态；书目信息变更只更新来源元数据，不触发解析。
- [ ] 保留附件更新确认、旧快照；实例变化重置来源版本。分类新增条目支持有界分页刷新及显式选择，不自动导入整个库；递归子分类按明确选项执行。
- [ ] 使用模拟 API/桥接跑导入、同步、书目更新测试，不访问真实服务；报告前端所需请求/返回结构。

## Task 4: 接入已确认界面

**Files:** frontend/src/pages/KnowledgeWorkspace.tsx/css、components/KnowledgeLibrary.tsx/css、ZoteroBrowser.tsx、ZoteroSyncPanel.tsx、KnowledgeChat.tsx；新增 LibraryCreate/LibrarySourcePicker/useLibraryDrafts 等职责明确组件；api/knowledge.ts/tools.ts；对应 tests。

**Interfaces:** 使用任务1与3真实 API；前端不凭角色猜测权限，以 base.can_manage 和 list.can_create_shared 控制入口，后端再次校验。旧文献管理组件继续复用。

- [ ] 写失败交互测试：对话默认首页，双 tab，本地/Zotero两来源，MCP不在文档解析；分组库切换与当前库文献；创建页无空库先创建，按钮表单下方。
- [ ] 写失败测试：多文件选择/移除/失败重试/取消返回、Zotero附件选择建库、普通用户无共享入口、共享库管理按钮受限、管理员草稿发布。
- [ ] 实现简洁创建组件及分组切换、选中/全库绑定、来源面板按需展开。保留现有上传、笔记、更新、书目导出、原文、切片和重解析。
- [ ] 维护按库草稿/历史/选择状态，异步响应与当前库隔离；创建取消返回原视图，不因 tab 切换卸载任务。输入框显示实际检索范围。
- [ ] vitest 定向+必要回归、typecheck、lint、build；真实前端浏览器模拟 API检查桌面/手机和新流程，不使用预览HTML冒充产品验证。

## Task 5: 整体验证和文档

- [ ] 合并各任务审阅结果，检查权限所有调用链、FTS/向量过滤和历史引用兼容。
- [ ] 跑相关后端全套与前端全套测试；新失败定位到本轮或既有基线，修复本轮问题。
- [ ] 创建临时旧数据库并迁移验证，重复导入/重启计数及跨账号拒绝验证；不触碰用户现有生产数据。
- [ ] 更新功能说明、迁移/备份/恢复说明与验证记录，标明真实执行结果及限制。
- [ ] 保留本地代码供用户使用；不推送或部署。按最终 diff 列出变化和验证结果。
