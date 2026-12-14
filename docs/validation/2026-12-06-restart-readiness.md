# 重启后502与启动就绪修复

用户报告重启后502。首次检查时本机 `/login` 已200，公网跳转登录页200（约4.25秒），说明故障并非持续API崩溃。实际API/ResearchWorker进程存在，但计划任务为Ready；日志有“Saved PID is live; no process was replaced”，表明只看Scheduler状态会误判/重复尝试启动。

发现启动入口并发启动Worker/API/隧道后立即返回，没有等待API就绪；在API尚未监听/隧道建立过程中访问公网会出现502窗口。

修改：
- `deploy/local/research-service-health.py`核对保存进程的PID/创建时间/可执行路径/参数，拒绝误认复用的PID；检查无需模型。
- 管理脚本start先复用/启动Worker/API，等待本机readiness两次成功，再复用/启动隧道，等待公网登录页两次200。
- 超时返回错误，保留日志供排查；不自动杀进程或更改自动启动策略。
- status增加process_running，不用计划任务Ready/Running替代真实子进程状态。

验证：`outputs/restart-readiness-tests.log` 10 passed（进程身份、暂时502重试、连续成功要求、超时失败、原手动任务与schema门禁）。对现有运行服务执行修复后的start，输出local_ready/public_ready均true，三个真实进程均running；没有停止在运行的服务、未调用模型或启动解算。

仍存在正常停机/重启时的短暂不可访问期。新检查保证启动命令完成时已验证公网可用，不承诺停机过程零中断。纯手动模式下电脑重启后仍需执行start。
