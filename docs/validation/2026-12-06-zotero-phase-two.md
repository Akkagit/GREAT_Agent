# Zotero 第二阶段验收

实现：文献笔记/附件批注分页查看、BibTeX/RIS 导出、显式共享笔记、已选文献共享快照的模型工具、云端报告预览确认写回。

后端 `outputs/zotero-two-final-backend.log`：113 passed，含第二阶段、第一阶段、文献对话、报告、知识库 API、缓存、用量看板；最终元信息限长调整后 `outputs/zotero-two-last-phase-tests.log` 阶段 8 passed。

最终增补验证：`outputs/zotero-two-last-phase-tests.log` 为 29 passed，包含“查看 A 后远端变为 B，原预览哈希提交返回409，B不进入共享快照”。上游写请求412映射为可理解的版本更新冲突提示。

前端 `outputs/zotero-two-final-ui.log`：5 passed（报告预览确认、笔记共享确认、原 Zotero 功能）。typecheck/lint/build 均通过，构建为 `outputs/zotero-two-release`。桌面/手机浏览器 `outputs/zotero-two-browser-results.json` 无异常、无溢出；笔记面板截图 `outputs/zotero-two-notes-desktop.png` 和 `outputs/zotero-two-notes-mobile.png`。

独立只读审查发现 4 项 P2：整份长笔记被剔除、分页覆盖、共享确认未校验预览内容、全文模式不能调用笔记工具。已逐项修复并验证：保留带 coverage 的摘要；按来源页合并；GET 预览摘要与发布时重新读取内容哈希一致才提交；全文请求预读同一份发布资料。没有遗留次要问题或搁置判断。

权限验证：连接归属、默认禁止写回、开关关闭拒绝确认、无确认参数拒绝写入、跨账号预览不可见、HTML 转义、稳定 note key/token 幂等与目标版本冲突。已有 HTTP 日志上下文脱敏覆盖新 GET/POST；不向模型暴露密钥或写入工具。

边界：本地连接仍只读；报告写回通过具备写权限的云端连接。模型工具只检索本轮已选且已共享的 Zotero 书目/笔记快照；不在线扫描私人库。每轮最多 3 份辅助快照，每份最多 8 条、2400 正文/评论字符，coverage 标明缺口，全文页级证据仍来自原 PDF。

所有写入验证使用模拟 Zotero，不访问私人文献库、不执行真实写回、不调用付费模型。真实写回由用户在页面配置写权限、选目标、审核预览后确认。

全量前端曾出现旧实验工作台测试时序失败：发送按钮尚在等待异步模型/技能发现，测试立即取mock.calls导致undefined。已在测试等待按钮可发送和实际请求，不修改产品行为。该文件重跑73 passed；全量最终结果见 `outputs/zotero-two-all-green.log`。

数据库副本 `outputs/zotero-two-shadow-verification.json`：schema1→2 重复初始化幂等，保留6篇文献、14条用量，主业务0011保持兼容。运维与权限范围见 [功能文档](../features/zotero-tools.md)。

最终结果：全量前端 `outputs/zotero-two-all-green.log` 36文件463 passed；typecheck/lint/build通过。发布于北京时间2026-12-06 12:01，完整备份 `backups/zotero-two-20261206T040122Z`。`outputs/zotero-two-live-service-verification.json` 中9接口均200，已部署JS/CSS哈希与构建一致；`outputs/zotero-two-public-verification.json` 公网登录页200。真实模型调用0次，真实Zotero写入0次。
