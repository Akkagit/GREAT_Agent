# 本机 API 冷启动等待窗口修复

用户执行 `deploy/local/manage-research-tasks.ps1 -Action start`，收到
`local API not ready within startup window`，启动停在 `--wait-local`，公网隧道未启动。

## 排查证据

- 首次查询实际宿主机状态时，API 与 ResearchWorker 的保存进程身份均匹配且运行；隧道未运行。
- 本机 `/login` 为 200；通过现有短期维护认证后，readiness 为 200 且 `ready=true`。
- 计划任务于北京时间 2026-12-07 09:30:53 启动，API 子进程于 09:31:14 创建，间隔约 21 秒。
- 独立只读导入 `great_agent.cli` 耗时 26.36 秒。启动链路耗时可超过原有 40 秒窗口，随后服务已正常就绪；证据支持冷启动等待过短。
- 重新执行原 start 命令后，复用现有 API/ResearchWorker，补启动隧道，本机与公网检查均通过。

## 修改

`deploy/local/research-service-health.py`：

- 本机等待上限由 40 秒改为 120 秒，仍需连续两次通过。
- 每次 HTTP 尝试单独创建并撤销维护会话，避免等待跨过会话原有 60 秒有效期。
- 超时输出最后一次检查异常、等待秒数及日志目录；缺失进程输出具体角色和原因。

原脚本备份：`outputs/research-service-health-before-20261207.py`。
部署脚本属于现有 Git 忽略的本机文件，本次修改直接保存在本机路径。

## 验证

- 新回归用例在修复前为 3 failed、3 passed，修复后 6 passed。
- 模拟第 45 秒与第 75 秒才就绪，使用真实 AuthStore 验证会话认证与撤销；两种情形均成功。
- 覆盖超时保留 HTTP 503 错误信息，以及原有的连续成功、失败超时和进程身份验证。
- 完整 `pytest scripts/tests -q` 在宿主机为 **103 passed, 1 skipped**。
- 沙箱内先有 13 项 `test_verify.py` 用例在 `Path.resolve(strict=True)` 遇到 WinError 5；相同测试集在宿主机重跑全部通过。
- 使用修复后的原 start 入口，输出 `local_ready=true` 与 `public_ready=true`，三个真实进程均在运行。

未执行停机冷重启；长时间启动通过隔离模拟覆盖，线上使用原入口验证现有服务及隧道。
