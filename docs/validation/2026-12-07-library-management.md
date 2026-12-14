# 文献库管理实施与验证

本轮按已确认的[设计](../superpowers/specs/2026-12-07-library-management-design.md)修改当前工作区。保留原有未提交改动；未创建提交、推送或部署，未修改 GREAT 解算核心。使用说明和升级边界见[文献库管理](../library-management.md)。

## 交付行为

- 个人本机文件库、本地 Zotero 快照库、管理员发布的共享库；个人库与新会话默认私有，发布共享文献只允许管理员操作。
- 文件暂存、失败重试、取消和幂等提交；刷新恢复时保留尚未接收的原选文件，确认当前账号权限后才显示会话资料。
- 内容哈希与分层处理配置驱动持久复用；库内权限、来源定位及历史引用独立，解析变动不覆盖旧版本。
- Zotero 有界分类浏览、明确选择附件、实例与版本约束、书目更新和附件内容更新分开处理。
- 文献知识库默认对话；左侧当前库文献和历史、主区域建库、表单下方按钮。保留文档解析和 Zotero，MCP 归入工具服务。
- 普通对话无需预建空库，建立首库后仍有独立历史入口。读取文献清单失败时不清空已有绑定；文献不可用时等待用户确认新范围。

## 自动验证

所有数据库、原件、Zotero、账号和模型响应均为测试数据或模拟边界。没有访问真实文献库或调用实际模型。

| 检查 | 最终结果 |
| --- | --- |
| 后端与 scripts 完整套件 | 1548 项通过，5 项平台限制跳过，378.78 秒 |
| 登录／账号页面实际脚本（jsdom） | 5 项通过；清理建库草稿，旧注销广播不清除有效会话草稿 |
| 前端完整 Vitest | 40 个文件、486 项通过，194.47 秒 |
| 前端 TypeScript／Lint | 类型检查通过，Lint 无错误；保留 ZoteroResearchResults.tsx 的既有警告 |
| 前端独立构建 | 通过；Vite 保留入口 bundle 大小提示 |
| 最终真实构建浏览器检查 | 19 项通过；无意外 API 请求或 JavaScript 异常 |

命令均在项目虚拟环境或 frontend 目录运行。测试启动采用 Windows 本机子进程权限，前端使用显式 forks pool：

```powershell
.\.venv\Scripts\python.exe -m pytest backend/tests scripts/tests -q -ra --tb=short --basetemp=tmp/library-management-integration-final
npm test -- --run --pool=forks --maxWorkers=1
npm run typecheck
npm run lint
npm run build -- --outDir ../outputs/library-management-20261207/product-dist
node outputs/library-management-20261207/product-checks.mjs
```

首轮后端全量运行中，一项旧测试仍要求普通账号互相写入默认共享库。按本轮确认的权限契约，将其改为真实登录会话下的“管理员显式发布、成员只读、个人原件隔离”，相关 41 项通过后重新运行完整套件。

最终后端套件没有失败。五项跳过分别是四项当前账号不允许的符号链接测试，以及一项只适用于 POSIX 权限位的测试。完整输出保存在 `outputs/library-management-20261207/backend-integration-final.log`，前端输出在 `task-4-review-full.log`。

## 独立评审

权限与建库、内容复用、Zotero、无库普通对话、前端分别经过审查。最重要的修复包括发布排除文献仍保持不可见、强制重解析后的当前缓存选择、全文索引代际更新、备份实际内容校验、Zotero 实例约束和旧客户端分页，以及文献清单故障不得改写会话范围。

最终独立复核：内容复用 9 项、Zotero 13 项、无库对话 6 项、前端 8 项通过。各阶段结果不与完整套件相加；多数用例重叠。任务级差异、冻结哈希和评审记录保存在 `outputs/library-management-20261207/task-*-report.md`、`task-*-review.md` 及对应 diff 中。`final-implementation.diff` 相对本轮开始前的源码基线生成，包含 65 个代码／测试文件，避免把用户先前未提交改动计入本轮差异。

## 页面检查与截图

检查运行实际构建后的 React 应用。独立 localhost 服务提供模拟 API，无真实服务回退；Chrome 使用独立配置目录并在结束后关闭。覆盖桌面 1600×1000、手机 390×844、私有建库与失败重试、Zotero 建库、管理员发布、共享库只读、取消恢复、按库草稿、无库对话及建立首库后的历史与刷新恢复。

- [对话首页](../../outputs/library-management-20261207/product-home.png)
- [主区域创建文献库](../../outputs/library-management-20261207/product-create.png)
- [本地 Zotero 附件选择](../../outputs/library-management-20261207/product-create-zotero.png)
- [手机创建页面](../../outputs/library-management-20261207/product-mobile-create.png)
- [19 项结果及请求记录](../../outputs/library-management-20261207/product-checks.json)

## 本机运行状态与限制

本轮没有重启正在运行的 API／Worker，没有迁移真实数据库，也没有替换正式 `frontend/dist`。实际产物在 `outputs/library-management-20261207/product-dist`，入口为 `index-Cb1Mmdkv.js`。使用项目既有停止、完整备份、迁移至 0013、构建和启动流程后，新功能才进入当前服务。

历史重复物理内容和旧向量代际不在本轮自动删除。跨文件系统与 SQLite 的故障可留下无引用原件，详见使用说明。临时数据测试不代表真实 Zotero 设备连接质量、真实模型回答质量或大规模文献库性能。

## 后续本机迁移（2026-12-07）

用户随后明确授权数据库迁移。已通过原服务监护器进入维护状态，对实际 `data/great_agent.db` 完整备份、执行副本试迁移后，从 `0011` 升级至 `0013`。65 张原有表的数据哈希与行数保持一致，完整性和外键检查通过。API、科研 Worker、访问隧道和监护器均已恢复健康，本地就绪检查与公开登录页检查通过。未启动解算 Worker，未切换前端构建。

完整备份与迁移记录位于 `data/activations/library-migration-20261207-170412/`，其中 `runtime-backup/` 含原始配置、账号库和文献原件，应作为私有备份保存。本目录的 `summary.md` 记录核验文件和恢复状态。

## 后续前端发布（2026-12-07）

用户继续授权前端更新后，已将新版入口 `index-Cb1Mmdkv.js` 发布到当前 `frontend/dist`。重新构建的 66 个文件与验收产物一致，19 项隔离浏览器检查再次通过。先备份旧构建、原子增加新资源，最后原子替换 HTML，保留旧页面所需的 3 个资源。API、科研 Worker 和隧道未重启，PID 与健康状态保持不变。

通过真实服务验证 69 个文件的 HTTP 哈希和缓存头，并完成 6 项真实浏览器页面检查，涵盖普通对话入口、主区域建库、取消恢复和手机布局，没有资源或 JavaScript 错误。验证使用短期本地维护会话，结束即撤销；未创建测试库或调用模型。发布、回退副本与实际截图位于 `frontend/.releases/library-ui-20261207-171434/`，详见其 `summary.md`。
