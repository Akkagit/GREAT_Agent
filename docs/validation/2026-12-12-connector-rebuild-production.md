# 连接助手 0.2.0 上线记录

后续实机验收发现并修复了配对事件覆盖、中文路径卸载残留两处故障，已发布 **0.2.1**。最新结果及仍未覆盖的环境见[0.2.1 实机验收报告](2026-12-12-connector-0.2.1-acceptance.md)。下文保留 0.2.0 上线时的记录。

用户于 2026-12-12 明确要求上线。匹配的后台、网页及 Windows 助手 0.2.0 已于北京时间 15:13:22 切换，15:40:15 完成下述接口、页面和网关侧完整安装包验收。当前测试客户端的外网下载偏慢，未完成客户端整包传输验证；该限制保留在发布记录中。

入口：https://great-assistant.com/?workspace=connectors 。刷新网页后可下载 0.2.0 安装器。现有账号、来源映射、助手身份及已导入材料保留。

## 发布范围与顺序

本轮上线统一来源解析、配对及授权恢复、持久导入任务、附件租约接管、连接状态刷新和共享 provider 策略。先停止受管服务、完成运行备份，切换网页并启动后台；确认 provider 1.1.0 的策略摘要及新导入接口可用后，才将安装包从 0.1.2 切换到 0.2.0。没有启动 GREAT 解算器，也没有替真实用户迁移来源或读取 Zotero 文献。

发布沿用已有 Ed25519 项目密钥，清单经过签名，安装器内容、大小和构建公钥摘要经过核对。Windows Authenticode 发布者状态仍为未验证，网页与更新流程保持原有如实提示。

## 构建和回退证据

- [完整测试报告](../../outputs/connector-rebuild-20261212/verification.json)：2381 项通过、5 项跳过；类型检查、lint、生产构建通过。此次上线前后源码须保持相同摘要。
- [发布状态与备份记录](../../outputs/connector-rebuild-release-20261212/release-state.json)。激活目录为 `data/activations/connector-rebuild-20261212T071153Z`，运行备份为 `backups/connector-rebuild-20261212T071153Z`，134 个文件已经完整性校验。
- 新网页构建与原测试产物的 66 个文件逐一一致，构建摘要 `45cad996b4d52171fc278980c9f1b11fa4dacd014e92a0c888b84fae5274ea80`；首页摘要 `d7fcf462077538b2cfcf114528c44161cb06b56f9a7cce4e7b617f9aff88f293`。
- 源码摘要 `5184e643acf4d8e91db5425dcdc1a009de1bfcdf755ac650fe3fcf7986c74462`；激活目录保存本次源码快照及重构前源码归档。旧网页和旧安装器分别保存在 `previous-dist`、`previous-distribution`，新网页保留了 29 个旧静态资源。
- 安装器 28,381,875 字节，SHA-256 `ebac55dabf61aa8791410ea4b25584c41bc11f3020e8d2c5f3783a4cd1d6300f`；build_id `433cd930befbc14ab533b0a6129c4d1e17d618eda1a67c218ff46960b431a9df`。
- [切换故障模拟](../../outputs/connector-rebuild-release-20261212/review-recovery-result.json)：正常发布、暂存文件改变、停止失败、启动失败、就绪失败、后台协议不匹配、恢复停止失败，共 7 项通过，模拟未调用生产命令。

维护回退须先停止受管服务并核对当前运行任务。网页与分发可使用上述旧目录恢复；运行备份不得覆盖已产生新数据的数据库。数据库新增表保持向后兼容，未执行主数据库 Alembic 升降级，版本仍为 `0013`。若需要回退后台，应从保留源码准备独立恢复版本，核对依赖和运行数据后切换，不能只回退网页就宣称所有后台代码已经回退。

## 线上验收

本机新接口、安装状态及业务记录检查通过；API、科研 Worker、隧道健康，守护已启用，维护模式已解除。发布前后业务记录数量保持一致，源码指纹保持一致。

- [公网接口与下载证据](../../outputs/connector-rebuild-release-20261212/public-api-verification.json)：设备、服务、目录、旧连接列表、安装状态均为 200 / no-store；provider 1.1.0 的策略摘要与已验证程序一致，新导入接口对不存在的 operation 返回预期业务错误 `IMPORT_NOT_FOUND`。
- [网关鉴权检查](../../outputs/connector-rebuild-release-20261212/gateway-verification.json)：匿名管理为 401，缺 Origin 的管理写请求为 403，畸形设备授权为应用 JSON 422，无效设备凭据为 401。缺 Bearer 和无效 Bearer 得到不同业务错误，确认网关继续保留设备凭据头。没有创建授权、设备或资料来源。
- [真实 Chrome 页面验收](../../outputs/connector-rebuild-release-20261212/public-browser-ui-verification.json)：桌面 1440×1000、手机 390×844，版本及下载入口、三个连接视图、手动绑定空表单、刷新通过；手机无横向溢出。25 次只读请求，业务写入、真实 Zotero 读取、模型调用、解算调用均为 0；JS/HTTP 错误为 0，临时浏览器配置已删除。[桌面截图](../../outputs/connector-rebuild-release-20261212/production-connectors-desktop.png)、[手机截图](../../outputs/connector-rebuild-release-20261212/production-connectors-mobile.png)。
- [网关侧整包下载](../../outputs/connector-rebuild-release-20261212/gateway-download-verification.json)：从现有网关使用正式 HTTPS 域名、正常账号鉴权及 TLS 校验，读取全部 28,381,875 字节，用时 7.142 秒，文件头、大小、SHA-256 与已验签清单一致。没有保存或执行安装器，没有修改网关文件。该结果不是另一台外网 Windows 下载完成的成绩。
- 三个旧静态资源的公网响应为 200，全文摘要与保留文件一致：`index-Cz9_WGV8.css`、`index-KuOGob52.css`、`pdf--8tIbM7D.js`。

首次客户端公网下载校验超过 240 秒窗口；第二次在 307.516 秒读到 4 MiB。真实浏览器也出现低吞吐，网关侧完成整包核对后停止了客户端重复的大文件验证请求，未把未完成的客户端传输标成通过。见[首次记录](../../outputs/connector-rebuild-release-20261212/public-download-first-attempt.json)、[第二次记录](../../outputs/connector-rebuild-release-20261212/public-download-second-attempt.json)、[浏览器客户端限制](../../outputs/connector-rebuild-release-20261212/browser-client-download-limitation.json)。当前证据表明后台至网关的整包传输可以完成，网关至当前测试网络的下载较慢；未更改云带宽、网络策略或购买额外服务。

浏览器核验脚本最初遗漏了版本字段投影，并沿用了偏短的页面窗口；已补齐字段，将页面与大文件下载分开验收。长页面检查期间通过进程标准输入更新临时会话，每个凭据仍只有效 60 秒，未写入文件、命令行或日志；各验证会话在结束后撤销或已到期。

## 尚未覆盖

干净 Windows 10/11、正式 AppId 的跨版本安装，以及真实用户的 Zotero 跨机浏览、聊天、PDF 导入和休眠恢复仍待实机验收。本次按用户的上线指令发布，上述项目继续列为待验收。现有本机隔离安装成绩见[重构实施验收记录](2026-12-12-connector-rebuild.md)。
