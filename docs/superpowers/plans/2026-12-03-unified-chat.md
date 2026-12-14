# Unified Chat Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans with independent file ownership and a final review.

**Goal:** 实验和文献Tab沿用科研Tab的直接对话、自动标题与紧凑输入栏。
**Architecture:** 复用会话和模型配置体系，消息请求增加明确的模型/深度参数，运行快照固定设置，现有持久化完成事务更新首轮标题。
**Tech Stack:** React, TypeScript, Ant Design, FastAPI, SQLAlchemy, Vitest, pytest.
**Spec:** docs/superpowers/specs/2026-12-03-unified-chat-design.md

## Global Constraints
- 首轮标题不超过15字，不增加独立模型调用。
- 保留执行确认、模型调用审计、证据与文献版本、公式质量提示。
- 不覆盖原有修改；不重启服务、不调用真实模型或实验。

## Review Focus
- 新建对话或切换历史时的异步归属与草稿隔离。
- 切换模型/深度后实际运行设置与幂等身份一致。
- 自动标题不得进入实验工具授权或污染回答/流式输出。
- 旧请求省略新字段时保持兼容，不改变历史明确标题。
- 窄屏菜单、发送及文献来源面板可用，页面不出现横向溢出。

## Tasks
- [x] 文献后端：knowledge_chat API/service/repository/engine；实现消息analysis_depth及首轮conversation_title，测试设置/标题/证据与公式回归。
- [x] 实验后端：普通conversation API/service/repository/agent；模型列表、独立新建会话、消息模型/深度、标题，测试确认机制及幂等。
- [x] 文献前端：KnowledgeWorkspace、KnowledgeChat、相关API和测试；紧凑控件、直接重置新对话、标题同步与布局文案精简。
- [x] 实验前端：App、ChatPanel、GlobalConversation、ExperimentWorkspace、普通API与测试；主对话布局、历史/新建、紧凑控件、精简文案。
- [x] 验证：针对行为测试、前端全量test/typecheck/lint/build、后端相关回归、独立审查及桌面/窄屏浏览器预览。

Pre-flight: 文献前后端代理直接约定analysis_depth及conversation_title字段；普通对话发送保留execution_preview_id并增加model_profile_id/analysis_depth，创建增加new_conversation。共享App及ChatPanel归主代理，知识域由两位代理分别拥有，普通后端由一位代理拥有。

验证结果见 `docs/validation/2026-12-03-unified-chat.md`。全部改动保持未提交，未重启应用服务。
