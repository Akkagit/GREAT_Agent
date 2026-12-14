# 无付费证书的连接助手发布

2026-12-09：用户明确不购买 Windows 代码签名证书，要求替换实现。采用项目密钥签署发布清单，保留一次安装的通用本机助手。

0.1.1 已于同日 16:32 开放下载，部署及验证结果见 [免费发行记录](../validation/2026-12-09-great-connector-free-release.md)。

## 用户体验

用户从已登录的 GREAT 连接中心下载一个安装器，安装后打开助手、确认账号和读取范围。以后恢复连接沿用已保存绑定，添加 Zotero 不再单独下载安装依赖。网页和助手明确提示当前 Windows 发布者尚未验证。

普通 Windows 设置下可能出现下载或运行确认。该实现不保证在所有系统策略下都可运行；机构设备若禁止未验证发布者程序，仍需其设备管理员批准。程序不会修改防护设置、自动绕过提示或向 Windows 安装根证书。后续更新由助手下载并复核项目签名与摘要，用户确认后正常交由 Windows 打开安装器。

## 两种发布身份

| 信任类型 | 必须校验 | Windows 发布者状态 |
|---|---|---|
| `project-key` | 独立预配 Ed25519 公钥签名、完整大小和 SHA-256、构建时公钥摘要 | `authenticode_verified:false`，无发布者指纹；不宣称 Windows 已验证 |
| `authenticode` | 上述校验及运行程序、安装器的 Windows 签名 | 严格 `true`、有效发布者指纹；助手仍执行 Windows 验签 |

签名覆盖 `trust_profile`。不能仅把旧清单的 `authenticode_verified` 改为 false 就发布，也不能使用下载响应携带的新公钥替换已有信任。安装器内嵌公钥和后台 `config/connector-release-keys.json` 必须相同。构建回执绑定完整公钥目录摘要，阻止同一个 key ID 在构建后换公钥。

## 密钥

`scripts/connector_release.py init-key` 生成免费的 Ed25519 项目发布密钥。私钥保存在指定 vault 中，使用当前 Windows 用户 DPAPI 加密并限制目录 ACL；不导出 PEM，不复制进安装器，也不写入日志。公钥可用于审计和固化部署。

初始化（已完成，不要删除已有 vault 后重新生成同名身份）：

```powershell
connector/.venv/Scripts/python.exe scripts/connector_release.py init-key --vault-root data/release-private/connector --public-keys config/connector-release-keys.json --key-id great-connector-20261209
```

已有 vault 会复用同一密钥。公钥文件不匹配或 key ID 改变会拒绝，需要显式设计密钥轮换。保持当前 Windows 用户配置和加密 vault 的受控备份；丢失该身份会影响后续更新签名。其保护依赖当前用户及主机安全，不是独立硬件密钥或外部 CA 的发布者认证。

## 构建与发布

```powershell
.venv/Scripts/python.exe scripts/build_connector.py --compiler outputs/connector-20261209/tools/inno/ISCC.exe --output outputs/connector-free-release-20261209/builds --public-keys config/connector-release-keys.json
```

不传 `--signtool` 或证书参数。构建仍执行隔离程序自检、界面检查及真实 MCP 握手，生成 `build-receipt.json`。仅凭旧测试 EXE 和新公钥不能发布，必须重建以嵌入公钥。

```powershell
connector/.venv/Scripts/python.exe scripts/connector_release.py publish --vault-root data/release-private/connector --public-keys config/connector-release-keys.json --key-id great-connector-20261209 --build-receipt BUILD_DIRECTORY/build-receipt.json --destination STAGED_DISTRIBUTION_DIRECTORY
```

此命令从 DPAPI 在内存中取密钥，核对构建产物和内嵌公钥摘要，再签署完整清单。先发布到暂存目录，待测试及运行数据备份通过后切换至 `data/distributions/great-connector`。后台不自动从该分发目录导入公钥。

## 更新保护

下载和启动安装器前各验一次签名、大小和摘要。Windows 的互联网下载来源标记会保留；更新下载也写入该标记。正常 ShellExecute 调用固定文件和固定参数，不使用提权或绕过保护的开关，系统拒绝时不回退为直接 CreateProcess 启动。等待在途任务、取消等待、健康检查后切换版本及失败回退机制继续使用。

这能校验“来自已固定 GREAT 项目密钥的发行文件”和完整性，不能让 Windows 把首次安装器显示为受信任 CA 核验的发布者。网页提示必须与此保持一致。
