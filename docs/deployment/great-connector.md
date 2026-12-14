# GREAT 本机连接助手部署与维护

日期：2026-12-09。对应已审核的 [设计方案](../superpowers/specs/2026-12-09-great-connector-mcp-design.md)。网页、后端与设备网关规则已上线。用户随后决定不购买 Windows 代码签名证书，首发分发方式改为免费项目密钥校验，见 [无付费证书发布说明](great-connector-project-key.md)。下文正式 Authenticode 流程保留为可选发布方式，不再是首发要求。实际部署及回退证据见 [正式部署记录](../validation/2026-12-09-great-connector-production.md)。

## 用户路径

网页“连接中心”是资料来源与设备的统一入口。Windows 用户首次安装一个 `GREAT-Connector-Setup.exe`，助手已经包含运行环境与第一方 Zotero MCP，无需 Python、Node、Codex、命令行或解压依赖。程序与账号、设备绑定数据分开保存。

1. 已安装时，在网页点“打开 GREAT 连接助手”；操作系统确认应用协议后打开助手。打不开时可从开始菜单打开，并用助手显示的短码手动绑定。
2. 网页核对账号、设备名称与配对码，明确确认绑定。刷新或重新启动会恢复已有绑定。
3. 在连接中心添加 Zotero，选择已绑定电脑和文献范围；个人库默认 `users/0`，群组库需指定库 ID。
4. 在本机助手中确认该服务的库范围和附件目录。Zotero 须保持运行，并在其高级设置中允许本机其他应用通信。助手不会修改 Zotero 的设置。
5. 回网页浏览分类、条目、笔记与附件。选择文献后导入目标知识库，进入现有解析、阅读和科研流程。个人库为默认目标，共享库需要明确选择与确认。

连接中断保留绑定与已导入材料。访问尚未取得的本地 PDF 需要来源电脑、助手和 Zotero 在线。需要重新授权时使用同一助手，不重新生成安装包。

首版受管本机目录随应用发布，仅包含 `great-zotero`，可创建相互独立的实例。远程 HTTP MCP、Zotero 云端与服务器来源保留在“其他连接方式”。运行器支持独立 MCP 会话；新增第三方本机服务仍需要审核、打包和能力适配，不等于已开放任意本机命令或任意 MCP 的文献浏览界面。

## 运行与数据

- `connector/` 是独立 Windows 包与独立 `uv.lock`，固定官方 MCP SDK 及打包依赖。
- 第一方服务通过 Zotero Local API 读取文献，不直接打开 Zotero SQLite。所选 PDF 经路径范围、大小、文件类型和 SHA-256 校验后上传。
- 本机身份、授权范围及待回传任务使用当前用户 DPAPI；目录配置不随网页任务任意扩大。后台只保存设备令牌摘要，浏览器管理接口和设备 Bearer 接口分别鉴权。
- 后台新增连接器表使用独立 schema 标记及事务建表，不修改原有连接数据。新旧来源通过映射保留历史导入引用。
- 设备主动发起 HTTPS 请求；不需要在用户电脑暴露入站 HTTP 端口。服务进程由助手独立监督，退出助手清理其子进程。
- 程序目录与身份目录分开。升级不覆盖身份；卸载不自动删除用户来源文件。

## 构建

构建机需要 Windows、项目 Python 环境、`uv`、Inno Setup 编译器。终端用户不需要这些工具。先在 `connector/` 执行 `uv sync --frozen --group build`，然后从项目根执行：

```powershell
.venv/Scripts/python.exe scripts/build_connector.py --compiler C:/BuildTools/Inno/ISCC.exe --output outputs/connector-builds
```

构建脚本只复制助手和第一方 MCP 所需的少量后端模块。冻结程序保留 MCP 标准输入输出通道，同时隐藏交互控制台；打包后在隔离的本地状态目录和收紧 PATH 中执行离线自检、隐藏窗口检查及真实 stdio 握手。构建目录生成 `build-receipt.json`、`mcp-check.json` 和编译日志。

未提供签名参数会生成仅用于本地检查的测试包。它不会被自动复制到网站分发目录，也不会通过发布校验。

## 正式发布信任

正式包需要两类独立签名：Windows 代码签名证书签署运行程序和安装器；Ed25519 私钥签署发布清单。服务端部署的公钥和安装包内置公钥须预先一致，私钥不进入仓库或安装包。

```powershell
.venv/Scripts/python.exe scripts/build_connector.py --compiler C:/BuildTools/Inno/ISCC.exe --output outputs/connector-builds --public-keys C:/ReleaseSecrets/connector-public-keys.json --signtool C:/BuildTools/signtool.exe --certificate-thumbprint CERTIFICATE_THUMBPRINT
```

`scripts.build_connector.publish(installer, runtime, destination, signing_key, key_id, keys)` 是显式发布入口。它要求未改变的签名构建回执、内嵌公钥、同一可信 Windows 发布者以及匹配的 Ed25519 私钥；先冻结并核验文件字节，再签署清单，最后原子写入分发文件。单独复制 EXE 或制作 SHA 文件不会发布成功。

后台需要管理员分别配置：

- `config/connector-release-keys.json`：可信公钥字典，格式为 `{"key-id":"base64-encoded-ed25519-public-key"}`。该文件不从分发清单自动导入。
- `data/distributions/great-connector/GREAT-Connector-Setup.exe`：签名安装器。
- `data/distributions/great-connector/installer-manifest.json`：发布函数生成的签名信封。

没有可信完整发布时，`GET /api/v1/connectors/client/windows/status` 返回 `available:false`，网页解释安装器未发布。下载和更新路由返回明确的不可用状态。清单签名、字段、文件大小或摘要错误同样拒绝分发。

## 网关

上线前必须把以下两个设备路径放在浏览器 Basic Auth、Origin 检查及移除 Authorization 规则之前：

```caddyfile
@connector_device path /api/v1/tool-bridge/device/* /api/v1/connectors/device/*
handle @connector_device {
    reverse_proxy 127.0.0.1:18765 {
        transport http {
            response_header_timeout 60s
        }
    }
}
```

其余路径继续使用现有网页登录和同源校验。设备路径须保留 `Authorization: Bearer ...`，并继续由后端检查 Host、设备身份、账号启用、归属、授权范围及任务租约。不能扩大匹配为整个 `/api/v1/connectors/*`，否则会改变浏览器账号管理接口的保护。

仓库 `deploy/gateway/Caddyfile.example` 是带 Basic Auth 的试用网关示例；当前 owner 公网使用应用登录。2026-12-09 部署只合入设备路径规则，保留实际站点的应用登录及 staging import；后续也不能直接套用示例 Basic Auth。

## 发布验收

自动化覆盖和本机打包结果见 [验收记录](../validation/2026-12-09-great-connector-mcp.md)。对外开放下载前，还须在另一台无 Python/Node/Codex 的 Windows 电脑，经真实公网域名验证首次安装、绑定、Zotero 浏览与导入、重启/休眠/断网恢复，以及签名升级失败回退。安装器编译、离线打包测试和模拟 HTTP 测试不能替代这些实机验收。
