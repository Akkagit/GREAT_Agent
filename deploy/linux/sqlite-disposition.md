# 旧存储访问清单

基于实施前的 49 个命中文件。路径相对 `backend/src/great_agent/`。本表记录去向，单个文件可能还有未执行的分支。

| 原文件 | 隔离模式处理 |
|---|---|
| `account_handover.py` | 单连接跨 authn 和 app 核对资源与转交，取消 PG 附库。 |
| `account_invitations.py` | 邀请写入使用同一账号事务和写锁。 |
| `account_management.py` | 账号变更与资源复核在同一事务，跳过本地附库。 |
| `api/connectors.py` | 账号从 PG 上下文读取，设备限流使用持久记录。 |
| `api/knowledge_chat.py` | 将 PG 失败映射到对话错误，不把未知提交当作可重发。 |
| `api/tool_bridge.py` | 账号有效性从同一数据库检查。 |
| `api/tool_services.py` | PG 分支取 JSON 字段和显式写锁，限制本机服务。 |
| `api/tool_sync.py` | 事务重查授权，显式冲突更新，拒绝本机来源。 |
| `api/usage.py` | 统计能读取 PG 时间戳，按原业务时区分桶。 |
| `app.py` | 装配共享上下文，应用生命周期持有唯一数据库锁。 |
| `cli.py` | 按配置选择引擎，隔离模式拒绝本机 worker 和旧迁移。 |
| `cloud_models.py` | PG 用预建表，演练不启用付费模型。 |
| `connectors/operations.py` | 用同库账号和明确的写锁处理授权与撤销。 |
| `connectors/repository.py` | PG 上下文管理、租约、顺序和限流。 |
| `db/analysis_repository.py` | 分析状态写使用公共锁，隔离模式不启动分析工作进程。 |
| `db/conversation_repository.py` | PG 请求模型和写锁，对话认领保留冻结技能。 |
| `db/engine.py` | 保留为本机 SQLite 引擎，PG 入口在 pg/runtime.py。 |
| `db/file_display_titles.py` | 使用 PG 已建结构，保留本机旧版兼容判断。 |
| `db/knowledge_artifacts.py` | 区分 PG 与 SQLite 的语句和正文来源。 |
| `db/knowledge_chat_repository.py` | 新请求身份映射，PG 候选检索限定快照。 |
| `db/knowledge_models.py` | 复用业务模型，PG 的物理结构取自 pg_0001.sql 和 pg_0002.sql，词法统计由规范正文回填。 |
| `db/knowledge_repository.py` | PG 查找词法和正文，单独处理新切片和写入。 |
| `db/knowledge_schema.py` | PG 跳过旧 FTS 虚表初始化，改用 GIN 与发布记录。 |
| `db/knowledge_translation_repository.py` | 按数据库选择冲突插入方言。 |
| `db/monitor_repository.py` | 按方言处理状态插入，验证事件顺序和游标跨回滚。 |
| `db/recovery_repository.py` | 恢复写入统一锁，隔离环境不运行解算恢复。 |
| `db/repositories.py` | 普通仓储使用公共锁，PG 不允许本机队列执行。 |
| `db/schema.py` | 保留本机 SQLite 的旧升级和检查逻辑。PG 由 Alembic 和基线 SQL 管理。 |
| `knowledge/access.py` | PG 不在运行时建表，读取显式可见性与归属。 |
| `knowledge/creation.py` | 预建表，使用 PG 兼容排序与写锁。 |
| `monitoring/usage.py` | 用 PG 存储用量，核对微秒边界与重复调用。 |
| `registration_sms.py` | 验证最后一额和不确定回执，隔离模式拒绝真实短信。 |
| `research/access.py` | 使用同库授权表，避免覆盖历史归属。 |
| `research/repository.py` | 保留历史查询，隔离模式拒绝认领和执行。 |
| `research/service.py` | 从引擎读取 PG 上下文，收费执行暂停。 |
| `services/backup_service.py` | 仅处理旧库。PG 备份由独立离线脚本完成。 |
| `services/conversation_service.py` | 按绑定引擎选择请求记录并控制写入。 |
| `services/execution_service.py` | 不提供本地执行能力，保留本机路径的事务兼容。 |
| `services/knowledge_chat_service.py` | 复用 PG 访问上下文，避免另开 SQLite 事务。 |
| `services/knowledge_service.py` | API 所有权保护文献任务处理和恢复。 |
| `services/plan_service.py` | 按方言选择对话模型，更新计划使用明确锁。 |
| `skills/library.py` | skill 模式预建，冻结技能和选择沿用 调用方 事务。 |
| `tools/bridge.py` | 使用 PG 表，不触发 SQLite 初始化。 |
| `tools/mcp_service.py` | SQLite 初始化函数只由本机分支调用，PG 已建表。 |
| `tools/source_gateway.py` | 隔离模式限制服务器本机数据源。 |
| `tools/store.py` | PG 跳过各本机建表函数，使用凭据提供器。 |
| `tools/sync.py` | SQLite 建表入口留给本机模式。PG 使用基线。 |
| `tools/zotero_research_store.py` | 使用绑定上下文和已建表，不初始化 SQLite。 |
| `web_auth.py` | 账号、桌面续期、会话和限流持久化到 authn。 |
