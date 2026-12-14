# 多程序 XML 配置工作区验收

2026-12-09。配置与导出功能已实现并在独立实例验证，未切换正式服务，未迁移正式数据库，未运行真实 GREAT。独立 GREAT 核心源码未修改。

## 可用内容

- GREAT-PVT 原生 XML 的 PPPFLT / RTKFLT。
- GREAT-UPD 的 process/updmode 及 ambiguity/upd 两种结构，共九种示例任务配置。
- 模板、用户 XML、动态表单、自然语言提案、版本冲突检查及原文保留。
- 账号所属草稿及上传，文件 / 文件夹选择、唯一匹配、逐项及按用途多文件绑定。
- 输入完整性检查、XML 预览、含输入与摘要的配置包导出。大包由浏览器直接下载，不在页面 JavaScript 中构造整包 Blob。

真实 UPD 网页执行、上游实验产物引用、统一数据集和分块续传仍需后续适配。本轮的模型验证使用模拟上游，浏览器使用手动提案和合成 GNSS 文件；未调用外部模型，也不代表数值结果验证。

## 检查结果

| 检查 | 结果 | 说明 |
| --- | --- | --- |
| 后端配置、配置读取、计划校验、PVT 适配器、mock 解算回归 | 77 passed | 使用工作区内独立临时目录、模拟模型及模拟解算器 |
| 最后修订的配置模块 | 22 passed | 额外复核 IF 分支 AMBFLAG13 条件、双账号登录、多个文件替换及下载临时包清理 |
| 前端全量 | 516 passed | 初版功能完成后的全量检查 |
| 最终页面及 App 回归 | 20 passed | 后续多文件绑定、行内核验状态和浏览器原生下载已包含 |
| TypeScript | 通过 | 最终源码 |
| oxlint | 通过 | 无新增告警；保留原有 ZoteroResearchResults 的 effect 告警 |
| Vite 独立构建 | 通过 | 产物保存至 outputs，不替换 frontend/dist |
| 真实浏览器 | 通过 | 12 项检查，Runtime 异常 0；桌面与 390px 手机视口 |

浏览器顺序：选择 GREAT-UPD / NL → 载入真实结构模板 → 提交 30→60 秒提案 → 接受为新修订 → 上传四个合成文件 → 唯一匹配 → 将 AMBUPD 类替换为两个文件 → 检查 → XML 预览 → 刷新恢复 → 手机布局无整页横向溢出。

截图与机器可读清单：

- `outputs/solver-configuration-20261209/upd-nl-proposal.png`
- `outputs/solver-configuration-20261209/upd-nl-inputs.png`
- `outputs/solver-configuration-20261209/upd-nl-xml-preview.png`
- `outputs/solver-configuration-20261209/upd-nl-mobile.png`
- `outputs/solver-configuration-20261209/browser-validation.json`

Windows 沙箱内的 asyncio / TestClient 在创建 socketpair 时阻塞，已通过线程堆栈定位；相关异步测试和临时浏览器验证改在允许本机套接字的隔离运行环境执行。测试及服务均未读取正式配置。Windows 沙箱拒绝硬链接发布文件，已改为 Windows 原子、不覆盖的 rename，保留并发冲突测试；深层目录使用扩展路径。

实施前保存 App.tsx、app.py、config.py 的工作区原件，并逐一比较最终差异，仅新增本功能接入，保留原有未提交修改。临时验证实例和本轮阻塞的测试进程在完成后关闭。

使用与扩展边界见 [多程序配置工作区](../features/solver-configuration.md)。
