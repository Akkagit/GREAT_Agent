# Service Supervisor Implementation Plan

> Execute inline with superpowers:executing-plans and test-driven-development; user already approved B. Preserve existing uncommitted work and operate current deployment in place.

**Goal:** 自动恢复已有服务、桌面告警、持久维护模式及独立状态页面。
**Architecture:** 纯状态机决定恢复动作；Windows适配器负责读取身份/探针/启动停止已登记任务；一个隐藏Scheduler任务运行守护。
**Tech Stack:** Python 3.11标准库、已有psutil、Windows PowerShell/Task Scheduler、WinRT桌面通知。
**Spec:** ../specs/2026-12-07-service-supervisor-design.md

## Constraints / review focus

- 不更改GREAT核心；不重放模型调用；不打印密钥。
- 同时stop和恢复必须串行；PID复用不得误杀；监督任务失败重启不得绕过维护标志。
- HTTP暂时失败不重启健康服务；长时间启动必须有宽限；告警必须去重。
- API就绪不依赖ResearchWorker能否启动；未知调用使Worker阻塞并可见。
- 首版桌面通知无法覆盖电脑离线；后续独立云端通知另接渠道。

## Tasks

- [x] 1. `scripts/service_supervisor_core.py` + `scripts/tests/test_service_supervisor.py`：测试驱动状态机、退避、维护、告警、身份错误和重启限额。
- [x] 2. `deploy/local/research-task-runtime.py` API/Worker门禁分开，`research-service-health.py` 本机就绪只要求API；扩充现有门禁测试。
- [x] 3. `scripts/service_supervisor.py` + Windows适配器/通知脚本：单实例与控制锁、持久状态、状态页、身份保护、原任务管理内部角色操作。
- [x] 4. `deploy/local/manage-research-tasks.ps1` 守护安装与start/stop/restart衔接；回归既有手动任务测试。
- [x] 5. 独立开发配置生成、部署文档、集成验证；启用守护、测试通知、受控隧道恢复实验、确认实际页面可达。

## Execution ledger

- Scope: 用户已批准方案B，桌面通知优先；不在云端创建没有接收渠道的告警服务。
- Workspace: 当前项目含大量既有未提交修改，按用户项目授权就地做窄范围修改；不提交整仓、不另建不含本机部署文件的checkout。
- Before implementation: 原部署文件将备份到outputs/service-supervisor-before-20261207。
- Tasks 1–4: complete; new tests observed RED, then integrated 33 passed (outputs/pytest-supervisor-integrated). Existing manual-mode identity tests still pass.
- Launch-grace regression: Scheduler acceptance may precede the child PID by many seconds; tests failed before fix. Persist a 120s API / 60s other-role grace after accepted launch, while failed scheduler commands retain short backoff.
- Task 5: dev configuration generator and documentation ready; live enable, desktop notification and controlled recovery verification pending.
- Task 5: complete; guardian installed/enabled, Windows notification history contains test and recovery messages, controlled tunnel recovered in 20.72 seconds with API/Worker unchanged, independent dev API 8766 passed readiness then stopped. Status-page browser checks passed with zero JavaScript errors.
- Final fresh review: one P1 (unsafe live API idle inference), two P2 (dev runs under production backup root; control-lock timeout treated as singleton conflict). All resolved with RED→GREEN regressions.
- Ruling: live API HTTP failure is alert-only — some in-memory model work cannot be proven idle through SQL — tradeoff: a hung but live API requires explicit maintenance restart; dead API and tunnel recovery remain automatic.
- Ruling: interrupted stop persists maintenance but does not finish remaining stop actions automatically — conservative prevention of unintended process termination; documentation requires reissuing stop if its controller is interrupted.
- Dev output moved to data/dev/runs, disjoint from production runs; current-source sharing is documented and a separate checkout is needed for incompatible source versions.
- Live integration found Windows concurrent identity writers and reader/delete-sharing collisions. Unique temporary names, bounded replacement retry, and cleanup of newly spawned children on persistence failure added; regression tests observed failing before fixes.
- User explicitly approved enabling global Windows desktop notifications. ToastEnabled changed 0→1 and current-user notification service refreshed; actual GREAT notification history verified. No external notification channel configured.
- Final tests: `python -m pytest scripts/tests -q --basetemp outputs/pytest-supervisor-release` → 136 passed, 1 skipped; log outputs/service-supervisor-tests.txt. No unrelated repository modifications reverted or committed.
