# 远程 Zotero 桥接器

默认 Windows 方式已提供免 Python 桌面助手：网页“我的电脑 → 下载连接包”，完整解压后双击 `GREAT-Zotero-Connector.exe`，确认目录后自动连接，网页自动显示结果。以后双击助手恢复连接。下文的 Python ZIP、CMD/PowerShell 配置仅为“手动连接（高级）”备用流程。

网页现有分步入口：“技能管理 → 工具服务 → Zotero → 添加连接 → 我的电脑”。它会解释读取位置、引导下载和填写本机目录、生成可复制命令，并按本次配对检测准确设备。管理既有设备使用“已配对电脑”。以下命令为同一流程的手动用法。

Windows 配对命令已增加终端选择，默认 CMD，PowerShell 需切换后复制。先完整解压 ZIP，双击其中的 `open-client.cmd`，它会在正确目录打开 CMD；也可在解压文件夹地址栏输入 `cmd` 后回车。先执行向导中的“检查客户端目录”，确认能看到 `great-zotero-bridge.py`。在 `C:\Users\用户名` 等其他目录直接运行相对脚本路径会找不到文件。原 PowerShell 单引号命令不能直接粘贴到 CMD。

网站工具管理中的“远程电脑 Zotero”生成5分钟、单次配对码。设备客户端以这个码换取只属于当前账号和固定文献库/分类的设备令牌。服务端仅保存令牌SHA256摘要；浏览器不接收设备令牌。设备持续主动HTTPS轮询网站，不开入站端口。

## 使用

1. 网站填写设备名、个人/群组库ID（本地个人库通常为0）、可选分类key，生成配对码。
2. 下载“桥接客户端 ZIP”并在运行 Zotero 的电脑解压。ZIP包含所需最小Python模块，不要求安装整个GREAT项目。
3. 安装Python3.11+，执行 `python -m pip install httpx`。在 Zotero 设置中启用“允许其他应用程序与 Zotero 通信”。
4. 配对（示例目录需替换成实际 Zotero/storage 或链接附件目录）：

   `python great-zotero-bridge.py --config device.json pair --server https://great-assistant.com --library-type users --library-id 0 --root "C:/Users/你的用户名/Zotero/storage"`

   客户端交互提示时输入一次性码；库类型、ID与分类必须和网站一致。多个附件目录重复指定 `--root`。限定分类用 `--collection-key ABCD1234`。
5. `python great-zotero-bridge.py --config device.json run` 保持客户端运行。网站刷新设备/连接后在文档来源选择该连接浏览与导入。

`device.json` 含设备令牌，客户端以600文件权限创建；Windows应放在仅本账号可访问的用户目录，不要提交版本库或发给别人。配对成功后不会打印令牌。现有配置不会自动覆盖，重新配对使用新文件或先明确删除旧文件。

## 权限与行为

- 固定只读操作：连接测试、分类、条目检索/元数据、附件、笔记/批注、书目导出、PDF下载。客户端拒绝任意shell、URL、额外参数和库/分类变更。
- 本地API固定127.0.0.1:23119，附件限于配对时本机明确批准的真实目录。设备任务不能指定根目录。客户端复用既有Zotero适配器的范围/文件哈希/版本/路径校验。
- PDF流式上传到网站临时目录，最大50MiB，不以base64存入数据库。服务端再次验证PDF头、大小、SHA256和文件名，任务文件句柄由服务器绑定，不信任客户端提供的file_job。
- 每设备最多8个待处理请求。请求约90秒超时，失联、撤销、任务过期不能发布入库。设备撤销立即停用连接并取消未完成任务；网站账号停用同样拒绝设备访问。
- 队列内容是临时操作结果，设备claim时清理过期10分钟以上的任务和附件；临时目录不属于持久知识库材料。已有明确导入的文献快照独立保留。
- 默认不在后台自动启动、不注册服务或计划任务。关闭终端即停止桥接。可在网站撤销设备，之后客户端需要重新配对。

## 集成接口

`initialize_bridge(database_path)`幂等初始化；`BridgeAPI(connection,store=BridgeStore(database_path))`与ZoteroAPI的同步只读契约一致。API路由前缀`/api/v1/tool-bridge`。`/device/`是独立Bearer/一次码认证路径，仅绕过网站Cookie/Origin流程，仍校验Host。管理与客户端下载路径继续要求当前网站账号登录。

验证：`backend/tests/test_zotero_bridge.py` 使用临时库/模拟设备，不访问真实Zotero或模型。
