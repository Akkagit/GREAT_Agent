# Research Conversation Implementation Plan

> **For agentic workers:** Use superpowers:executing-plans to implement the approved changes with parallel ownership of independent files.

**Goal:** 新建后直接提问、首轮自动命名、科研界面减少无效文字及留白。
**Architecture:** 保留科研会话/运行API与三栏结构；首条发送串联创建与提交；首轮结果持久化短标题。输入区紧凑菜单在发送前应用下轮配置。
**Tech Stack:** React, TypeScript, Ant Design, FastAPI, Python, Vitest, pytest.
**Spec:** docs/superpowers/specs/2026-12-03-research-conversation-design.md

## Global Constraints
- 标题不超过15字；由第一轮咨询概括。
- 保留未提交修改、材料身份、历史快照和幂等请求行为。
- 无新增依赖；不修改 GREAT 解算核心。

## Review Focus
- 首次发送失败后能恢复原请求，不重复创建会话。
- 首次提交期间切换对话，不覆盖用户当前页面。
- 配置保存失败时保留草稿，不发送到错误模型。
- 自动命名只影响首轮默认标题，旧会话标题保持。
- 窄屏仍能切换三栏、选择配置和发送。

## Tasks
1. Backend title: research service/engine/repository and tests. Accept omitted title as 新对话, request a semantic title alongside the first answer, persist at most 15 characters and preserve explicit titles. Test first/follow-up/retry/invalid title cases, run relevant pytest suites.
2. Conversation UI: ResearchWorkspace.tsx/.css, App.tsx and ResearchWorkspace.test.tsx. Test direct first send, failure recovery, configuration application and navigation races; implement draft migration and compact input menus. Run Vitest research and keyboard suites.
3. Chrome: ResearchMaterials.tsx, ResearchEvidencePanel.tsx, ResizableWorkbench.tsx/.css. Add opt-in hideLayoutTools, remove redundant research copy, retain mobile controls. Existing primitive/evidence tests cover functional preservation.
4. Verify: run frontend tests, typecheck, lint and production build; backend research tests; inspect desktop/mobile UI if local browser tooling is available. Review incremental changes independently.

Pre-flight: Backend keeps existing create/send interfaces; frontend consumes default title and revised state. Chrome exposes hideLayoutTools?: boolean to the workspace, default false for other pages. Files owned separately during parallel work.
