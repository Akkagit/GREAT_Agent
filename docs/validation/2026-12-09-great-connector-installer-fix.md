# 连接助手 0.1.2 安装错误修复

2026-12-09：用户在 0.1.1 安装器的 Ready to Install 页面点击安装，遇到 `Runtime error (at 3:96): Type Mismatch`。修复包 **0.1.2 已替换正式下载入口**：https://great-assistant.com/?workspace=connectors 。旧下载文件不会自动改变，需关闭旧窗口后重新下载。

## 原因和修复

`VersionDirectory()` 调用运行期 Pascal 的 `GetDateTimeString` 时，给两个 Char 参数传入空字符串。Inno 编译器接受了脚本，但实际展开安装目标目录时抛出类型错误。此前的编译、冻结程序启动和 MCP 检查没有执行这个安装回调，因此未发现问题。

已通过一个不安装文件、不写注册表的最小 Inno 程序复现相同错误，日志为 `outputs/connector-installer-fix-20261209/date-probe-before.log`。修复为 `GetDateTimeString('yyyymmddhhnnsszzz', #0, #0)`，保持原有版本目录生成方式。

实际安装回退测试还暴露了 INI 接口丢弃命令外层引号的问题，恢复后的协议命令可能与原值不同。恢复日志现以 UTF-8 十六进制存储字符串，保留引号、中文和空格；旧格式仍可读取。没有改变 Windows 防护、发布身份、账号绑定或 Zotero 数据。

## 增加实际安装门禁

新增 `scripts/check_connector_installer.py`：编译并实际执行与产品共用的 Pascal 回调，只替换为唯一测试 AppId、注册表子树、快捷方式及输出目录。安装目录包含中文和空格，不覆盖真实协议、自启动或用户安装。安装完成后执行测试卸载，并验证真实入口前后未变。

最终 0.1.2 冻结程序实际通过：

| 场景 | 结果 |
|---|---|
| 首次安装 | 退出 0，程序健康检查、版本指针和快捷方式正确 |
| 同版本重复安装 | 退出 0，新目录启用，旧目录保留，自启动偏好正确 |
| 健康检查不匹配导致更新失败 | 退出 1，原版本、带引号协议命令、自启动及快捷方式完整恢复 |
| 失败后恢复安装并关闭自启动 | 退出 0，正常启用并移除测试自启动项 |
| 测试卸载 | 退出 0，真实用户入口未变化 |

`scripts/build_connector.py` 现将上述检查作为必过门禁。回执绑定安装脚本摘要；发布函数拒绝未通过实际安装检查的构建。检查使用独立测试标识，并非在另一台干净系统上安装正式 AppId，也不等于已经自动完成用户当前安装。

首轮集成测试目录过深，碰到 Windows 路径长度限制，门禁正确拒绝了该构建；已把测试安装目录改为工作区 outputs 下的短路径，仍保留中文和空格覆盖。修复后重新完整构建通过，失败构建未发布。

## 回归和发布

- 构建、密钥及后端分发回归：**74 passed**。
- 独立助手完整回归：**68 passed**。
- 冻结程序离线自检、隐藏 UI、现代和旧式真实 MCP 握手通过。
- 最终构建目录：`outputs/connector-installer-fix-20261209/builds/build-20261209T092857Z-16791fbc`。
- 安装器：27,706,388 字节，版本 **0.1.2**。
- 安装器 SHA-256：`63557143b9970fb94787973d9765c2c43c17ce0ac9aa0f38676e5ab6dff3407a`。
- 冻结程序 SHA-256：`b5169159eb5959c4f4a78ccf44928b396d64efd9e6e71aa039a2550e2669ab17`。
- 继续使用原有固定公钥和免费的 `project-key` 清单签名，Windows 发布者仍未验证，没有更换密钥或安装根证书。
- 旧包先备份后撤下，回退与审计目录：`data/activations/connector-installer-fix-20261209T092949Z`。正式分发目录仅替换安装器和清单，未重启 API、Worker 或隧道，未迁移业务数据库。
- 公网完整下载摘要与清单一致；真实浏览器桌面及手机均显示 0.1.2，运行时和 HTTP 错误为 0。没有执行公网下载的安装器；安装执行证据来自前述隔离门禁。
- 并发下载期间两次网关探测发生连接中断/超时；本机服务一直健康，下载完成后独立重测全部通过，未修改网关配置。

机器证据位于 `outputs/connector-installer-fix-20261209/`，包括 `release-state.json`、`public-api-verification.json`、`public-browser-verification.json`、`gateway-verification.json`、构建回执和安装日志。用户可以继续选原安装目录；无需删除 Zotero 或手动清理用户绑定。
