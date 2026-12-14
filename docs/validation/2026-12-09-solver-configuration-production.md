# 多程序配置工作区正式上线记录

完成时间：2026-12-09T11:34:13.239477+08:00（北京时间）。

正式入口：https://great-assistant.com/?configuration=new 。从实验工作台的“选择程序与算例”进入；已有页面刷新后加载新版。

## 发布范围

上线 GREAT-PVT / GREAT-UPD 的多程序 XML 配置工作区，包括三种配置结构、九种示例任务、动态参数、手动和自然语言提案、上传及多文件绑定、检查、XML 预览与配置包导出。新模块执行能力仍为 false；原 PPPFLT 执行入口保留。本次没有迁移数据库、创建实验、调用外部模型或运行真实 GREAT。

## 发布与回退材料

- 正式服务使用现有 Windows 任务及服务守护管理。按维护停服、完整备份、前端切换和服务恢复顺序完成。
- 发布目录及源码快照：`F:\GREAT_Agent\data\activations\solver-configuration-20261209T031927Z`。
- 前端回退副本：`F:\GREAT_Agent\data\activations\solver-configuration-20261209T031927Z\previous-dist`。
- 正式运行数据备份：`F:\GREAT_Agent\backups\solver-configuration-20261209T031927Z`；含数据库、账号库、运行结果、知识库、配置及技能，校验通过，共 133 个清单文件、166055672 字节。
- 保留了 22 个旧版独有静态资源，已打开页面可继续请求此前的延迟加载文件。
- 前端 index SHA256：`81d2dc21d6fcf90d987644ee795f082be79303cc9673a086d33519efe30b3375`。
- 当前受检源码指纹：`9736f245c2af5f0f8c2fd75b3f12e8e3f2dc0e1613b5637d81d7badc625db670`，发布期间未变化。当前工作区包含原有未提交修改，已随发布保留，未覆盖用户修改。

## 完整发布检查

- 后端及脚本：1598 passed，5 skipped。
- 前端全量：44 个测试文件，517 passed。
- TypeScript、oxlint、独立构建全部通过；待发布构建与完整门禁产物逐文件摘要一致。
- 首次验证因脚本模块搜索路径未包含项目根而在收集阶段停止，未影响服务；在独立验证进程设置 PYTHONPATH=F:\GREAT_Agent 后完整重跑通过，未改正式配置。
- 完整报告：`outputs/solver-config-production-20261209/verification-final.json`。

## 正式环境验收

- API、科研 Worker、公网 SSH 隧道均运行，守护恢复且三个组件健康。
- 本机和公网登录页、认证后的新配置页面及程序目录正常。目录包含两个程序、三个配置结构，API Cache-Control 为 no-store。未认证访问返回 401。
- 真正的 HTTPS 浏览器验收通过：桌面 1740×1120，手机 390×844；选择 UPD / NL 正常，手机无整页横向溢出。
- 浏览器共 9 次同源只读请求，HTTP 错误 0、运行时异常 0、业务写入 0。维护会话只在内存传递，已撤销；临时浏览器配置目录已清理。
- 数据库版本保持 0013。发布前后实验 9、计划修订 14、日任务 2、执行尝试 2、科研运行 4、科研模型调用 14、对话运行 17、知识任务 6、模型用量记录 17，数量全部一致。

截图：`outputs/solver-config-production-20261209/production-desktop.png` 与 `production-mobile.png`。
机器记录：`release-state.json` 与 `public-browser-verification.json` 位于同一 outputs 目录。

配置规则、上传限制及后续执行适配边界见 [多程序配置工作区](../features/solver-configuration.md)。
