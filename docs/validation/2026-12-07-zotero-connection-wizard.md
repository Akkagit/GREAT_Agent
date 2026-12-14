# Zotero 连接向导验收

已根据用户要求明确三种连接位置并上线分步向导。使用入口：“技能管理 → 工具服务 → Zotero → 添加连接”。使用说明见 [Zotero 工具服务](../features/zotero-tools.md)，设计与计划分别见 [设计](../superpowers/specs/2026-12-07-zotero-connection-wizard-design.md)、[计划](../superpowers/plans/2026-12-07-zotero-connection-wizard.md)。

我的电脑优先引导，网站服务器仅管理员可选。每种方式都解释首次与日常操作，保存或设备在线不等于连接成功。精确跟踪本次配对并检测其 Zotero；旧客户端和设备继续兼容，云端密钥不在浏览器持久化。

最终前端 41 文件 499 项通过、相关后端 56 项通过；类型检查与构建通过，无新增 lint 警告。独立前端与后端各 5 项审查验证通过，8 项模拟浏览器流程通过。测试使用临时库和模拟 Zotero；详情与日志见 `outputs/zotero-wizard-20261207/implementation.md` 及 `independent-review.md`。

发布目录 `data/activations/zotero-wizard-20261207-191403/` 保存完整运行备份、旧前端、发布清单和实际截图。维护前无活动任务，备份验证通过后增量建立配对跟踪表；原 74 张表数据校验一致，版本仍为 0013。新版入口 `index-DWwXbJFE.js` 的 69 个文件通过真实 HTTP 哈希验证，实际页面 5 项检查通过。API、科研 Worker、隧道、公开登录页和本地 readiness 均已恢复。没有代替用户进行真实设备配对，也没有读取实际 Zotero 或调用模型。

当前本机客户端依然需要 Python 3.11+ 和 httpx，向导如实说明并提供下载、参数及复制命令；不是独立 EXE，也不自动开启系统服务或开机启动。
