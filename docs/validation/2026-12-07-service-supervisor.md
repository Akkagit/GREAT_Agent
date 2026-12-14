# 服务守护 B 方案验证

2026-12-07，Windows 当前用户部署；本次未修改独立 GREAT 解算核心，未调用模型或重放科研任务。

- 计划任务 `GREATAgent-ServiceSupervisor` 已启用：隐藏、当前用户 InteractiveToken、普通权限、登录触发、每分钟兜底触发、失败重试 3 次。原 API/Worker/SSH 任务保持由守护单独控制。
- 独立状态页 `http://127.0.0.1:8767/`：真实三个组件就绪，浏览器维护模式/断线显示验证通过，JavaScript 异常 0。证据 `outputs/service-supervisor-browser.json`、`outputs/service-supervisor-status.png`。
- 最终受控隧道实验：原 SSH PID 17168 停止，自动恢复为 34420；约 20.72 秒后公网登录返回 200。API 21480、科研 Worker 34604 保持不变。重复运行守护命令未产生第二实例。证据 `outputs/service-supervisor-recovery.json`。
- 较早演练同时遇到网关 SSH 22 端口真实超时，超过当时 100 秒测试窗口；守护持续退避后恢复。本机守护不能保证外部网络中断在固定时限内恢复。
- Windows 桌面通知：原全局 ToastEnabled=0；用户明确同意开启后改为 1，并刷新当前用户通知服务。Windows GREATServices 通知历史中确认了测试通知和真实隧道恢复通知。中文通知点击可打开状态页。
- 维护与故障模拟：持久维护禁止恢复；停止失败仍尝试其他角色且保持维护；维护锁竞争不使守护退出；科研未知调用阻止 Worker 而不阻止 API；PID 身份不符不停止；通知失败可见并重试；API 冷启动宽限及重试预算可跨守护重启保留。
- 开发实例：`config/local-dev.toml`，端口 8766、独立 `data/dev/great_agent.db`、`data/dev/knowledge`、`data/dev/runs`。独立数据库初始化完成，API 就绪实测通过后清理此次临时开发进程；科研 Worker 和解算器禁用。证据 `outputs/service-supervisor-dev.json`。
- 完整脚本测试：136 passed，1 skipped；`outputs/service-supervisor-tests.txt`。包括 Windows 文件写入竞争和记录保存失败不得留下未登记子进程的回归。

最终复核修复了活动对话/解析状态遗漏、开发目录被生产备份遍历、维护锁超时退出守护三项问题。部分 API 模型调用只存在于内存，因此首版对“进程仍活着但 HTTP 不就绪”仅告警，等待维护重启；进程退出的恢复自动执行。电脑关机、休眠、未登录期间无法发桌面通知。

原本机部署文件备份位于 `outputs/service-supervisor-before-20261207`；功能说明与命令见 `docs/deployment/service-supervisor.md`。
