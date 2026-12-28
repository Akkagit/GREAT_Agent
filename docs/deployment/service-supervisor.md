# Windows 服务守护（B 方案）

本机守护分别检查网页 API、科研 Worker 和公网 SSH 隧道，通常每 10 秒检查一次。它运行在独立的隐藏任务 `GREATAgent-ServiceSupervisor` 中，Windows 登录后启动；任务失败后重试，并有每分钟的兜底触发。进程锁和任务的 IgnoreNew 设置共同防止重复实例。

独立状态页：<http://127.0.0.1:8767/>。页面只监听本机，只读，在 API 不可用或维护停止时仍可查看；检查心跳超过 45 秒会显示状态过期。

## 日常使用

首次安装并启用（已有三个服务任务须已安装）：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File F:\GREAT_Agent\deploy\local\manage-research-tasks.ps1 -Action enable-guard
```

日常开发通常无需手动启动服务。维护或更新需要停止、重新启动时：

```powershell
# 进入持久维护模式并停止三个服务；守护和状态页继续运行。
powershell.exe -NoProfile -ExecutionPolicy Bypass -File F:\GREAT_Agent\deploy\local\manage-research-tasks.ps1 -Action stop
# 恢复自动守护；启动是异步的，请从状态页确认是否就绪。
powershell.exe -NoProfile -ExecutionPolicy Bypass -File F:\GREAT_Agent\deploy\local\manage-research-tasks.ps1 -Action start
# 维护停止后再恢复守护；任一停止失败则留在维护模式。
powershell.exe -NoProfile -ExecutionPolicy Bypass -File F:\GREAT_Agent\deploy\local\manage-research-tasks.ps1 -Action restart
powershell.exe -NoProfile -ExecutionPolicy Bypass -File F:\GREAT_Agent\deploy\local\manage-research-tasks.ps1 -Action status
```

`stop` 在任何停止动作之前写入 `data/service-supervisor/control.json`；即使守护崩溃或电脑重启，维护状态仍保留。如果停止命令本身中途被关闭，需要再执行一次 `stop`，完成尚未停止的组件。`start` 清除上次恢复预算并恢复监控。不要直接关闭底层 Python/SSH 或手动禁用单个任务来做维护，那会被识别成故障。`start-role` / `stop-role` 是守护内部接口，日常不要直接使用。仅更新守护代码时，可运行 `scripts/manage-service-supervisor.ps1 -Action reload`，保持业务服务和维护状态不变。

## 恢复与通知规则

- 进程退出：校验登记的 PID、创建时间、可执行文件和参数后，仅恢复对应组件。身份不符时显示阻塞原因。
- HTTP 故障：公网隧道连续不就绪至少 60 秒才考虑重启，且等待本机 API 就绪再拉起。API 已退出时自动恢复；API 仍在运行却不就绪时通知人工检查，通过 `restart` 维护重启。部分模型调用只在内存中记录，首版无法可靠确认活进程完全空闲，因而不自动杀掉它。
- 失败请求按 5、15、30、60 秒退避；调度器已接受启动时，API 至少等 120 秒、其他组件至少等 60 秒再尝试。API/Worker 每 10 分钟最多 3 次恢复，隧道持续限频重试。
- 科研 Worker 启动前仍拒绝未完成科研任务或未知模型结果；不自动重放可能计费的调用。API 只要求数据库版本正确，不被 Worker 的任务门禁阻塞。守护不迁移数据库、不启动 GREAT 解算 Worker。
- 故障持续约 60 秒发一条 Windows 桌面通知，恢复再发一条；发送失败会记录并重试。点通知可打开本机状态页。
- 桌面通知依赖电脑运行且当前用户已登录。关机、休眠、退出登录期间无法通知；勿扰模式或 Windows 通知设置可能隐藏弹窗。需要离线告警时另接独立云端渠道。

发送测试通知：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File F:\GREAT_Agent\scripts\manage-service-supervisor.ps1 -Action notify-test
```

持久状态、最近 100 条恢复事件和滚动日志在 `F:\GREAT_Agent\data\service-supervisor`；服务原日志仍在 `data/activations/public-gateway-20261118`。状态页不展示凭据或科研内容。

## 移动硬盘上的本机服务

当部署目录为 `F:\GREAT_Agent` 且已有守护任务时，可为当前用户安装 `GREATAgent-StorageRecovery`。安装时记录当前 F 盘的卷标识。移动硬盘和系统电源策略保持原样。此任务不唤醒电脑，Windows 用户登录、解锁、系统恢复或 F 盘挂载时运行。开发版桌面端也能在连接失败时请求运行，每分钟最多一次。

```powershell
# 安装或更新
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File F:\GREAT_Agent\scripts\manage-storage-recovery.ps1 -Action install
# 查看触发器和最近一次结果
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File F:\GREAT_Agent\scripts\manage-storage-recovery.ps1 -Action status
# 检查一次
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File F:\GREAT_Agent\scripts\manage-storage-recovery.ps1 -Action run
# 仅移除附加恢复任务，保留原守护程序和业务服务
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File F:\GREAT_Agent\scripts\manage-storage-recovery.ps1 -Action remove
```

唤醒时如果 F 盘尚未挂载，脚本可能无法启动。系统会在 F 盘挂载事件到达时再次触发任务，任务失败后也会每分钟重试一次，最多三次。脚本启动后每两秒检查一次，最多等待三分钟。只有卷标识匹配、部署文件齐全、控制文件明确允许自动恢复、原守护任务身份及命令正确时，才会请求启动已停止的守护任务。整个过程不改变维护状态，不停止正在运行的守护或业务进程。实际服务恢复沿用原有的进程身份、任务保护和重试规则。

任务结果 0 表示 API 已恢复，或当前处于维护、任务禁用等无需启动的状态。结果 2 表示等待超时。请结合[本机状态页](http://127.0.0.1:8767/)核对心跳和组件状态。硬盘断开或系统休眠期间无法保证服务在线。若反复出现 Windows 磁盘或延迟写入错误，应检查连接和供电，维护前备份数据。

离线模拟测试使用 `scripts/tests/test-storage-recovery.ps1`，不触碰实际任务、运行状态和数据库。

## 独立开发实例

`scripts/prepare_dev_config.py` 从本机配置生成 `config/local-dev.toml`，存在时拒绝覆盖。开发端口默认 8766，数据库为 `data/dev/great_agent.db`，知识库为 `data/dev/knowledge`，运行目录为 `data/dev/runs`。科研 Worker 默认禁用，解算器指向不存在的开发占位路径。主实例的数据不复制到开发库。

```powershell
$env:__PYVENV_LAUNCHER__='F:\GREAT_Agent\.venv\Scripts\python.exe'
& 'D:\Python311\python.exe' F:\GREAT_Agent\scripts\prepare_dev_config.py
# 只初始化开发数据库；检查路径后执行。
& 'D:\Python311\python.exe' -m great_agent.cli migrate --config F:\GREAT_Agent\config\local-dev.toml
& 'D:\Python311\python.exe' -m great_agent.cli api --config F:\GREAT_Agent\config\local-dev.toml
```

开发实例不注册公网隧道、不受生产守护控制。两者仍共用当前源码；需要同时修改不兼容版本时，应另外使用 Git worktree/独立虚拟环境。桌面通知接口与任务重试设置参考 [Microsoft ToastNotifier 文档](https://learn.microsoft.com/en-us/uwp/api/windows.ui.notifications.toastnotificationmanager.createtoastnotifier) 和 [TaskSettings 文档](https://learn.microsoft.com/en-us/windows/win32/taskschd/tasksettings)。
