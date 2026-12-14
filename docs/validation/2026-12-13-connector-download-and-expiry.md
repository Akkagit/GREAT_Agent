# 连接助手下载与旧包过期处理（2026-12-13）

本次保留正式安装程序 0.2.1，修改下载接口与连接中心说明，并调整现有公网网关的 TCP 拥塞控制。用户电脑桌面已放置与正式发布包逐字节一致的 `GREAT-Connector-Setup-0.2.1.exe`，可以直接安装。

## 查明的问题

- 截图中的 `GREAT Zotero 连接助手` 是旧便携版。桌面旧配置中的首次授权已经在北京时间 2026-12-09 10:01:44 过期。旧包嵌入五分钟授权码，慢下载或几天后再打开都会失败；过期的是授权码。新版通用安装程序不包含该授权码，安装后才进行设备授权。
- 修复前，公网下载接口无 `Accept-Ranges`、`ETag` 或 `HEAD` 支持，发送 `Range` 仍返回完整 `200` 响应，连接中断只能重新传输。
- 本机读取后台 256 KiB 用时 0.781 秒；同一下载经公网 HTTPS 用时 15.532 秒。直接从网关通过 SSH 读取 256 KiB 也用了 27.453 秒。网关 TCP 状态显示重复重传与较小拥塞窗口，说明问题不局限于前端或安装包生成。

## 实施与证据

1. 网关使用已安装内核 `5.10.134-19.1.al8.x86_64` 自带的 BBR，先设置五分钟自动回退并实测，再持久化。未购买服务、升级内核、重启 Caddy 或更改认证配置。持久化文件为 `/etc/sysctl.d/90-great-connector-network.conf` 与 `/etc/modules-load.d/great-connector-tcp-bbr.conf`。内核文档说明拥塞控制的配置及继承行为；阿里云文档列出的早期 4.19 内核问题不适用于此次已核对的 5.10 内核：[Linux IP sysctl](https://www.kernel.org/doc/html/latest/networking/ip-sysctl.html)、[阿里云 BBR 说明](https://help.aliyun.com/en/alinux/support/how-does-the-tcp-congestion-control-algorithm-bbr-affect-network)。
2. 在用户这台 Windows 电脑经正式 HTTPS 域名完整下载 **28,382,008 字节**，用时 **93.344 秒**，平均 **296.9 KiB/s**，SHA-256 与独立可信发布清单一致。这是一次实际测量，不承诺所有网络或时间段的速度；既有 TCP 连接不会因修改默认值自动切换算法。
3. 浏览器和设备下载路由共用已通过签名及哈希校验的内存快照，支持 `HEAD`、单段 `Range`、`206`、`416`、强 `ETag` 与 `If-Range`。版本校验值不匹配时返回完整 `200`，防止不同版本拼接。多段或不支持的范围请求回退到完整响应。登录和设备令牌认证保持独立；不重新打开未经校验的文件路径。
4. 连接中心增加可展开的旧包迁移说明，明确从开始菜单打开 **GREAT Connector**；新版短码过期只需获取新码，无需重下安装程序。保留旧版已绑定授权及已导入文献。
5. 通过现有守护控制锁只重启 API，并保留旧前端资源供已打开页面使用；业务表记录数、数据库版本与安装包保持不变。源文件与前端回滚副本位于 `data/activations/connector-download-20261213T110459Z`，守护已恢复原来的启用状态。

## 验证范围

- 后端分发及认证 **86 项通过**。新增的范围、续传与权限回归在修复前有 15 项失败，修复后通过。
- 连接中心前端 **28 项通过**；TypeScript 检查、生产构建和 lint 完成。Lint 有两项原有的 effect 警告，构建保留原有大分块提示。
- 本机与正式公网均验证：HEAD 200、范围及尾段 206、越界 416、旧校验值回退 200、未登录 GET/HEAD 401，以及浏览器 Cookie 不能访问设备更新路由。
- 上线后，在公网完整响应读取 1,048,576 字节时主动断开，再用相同 ETag 从该偏移恢复。续传返回 206，最终合并得到完整 28,382,008 字节，SHA-256 匹配签名清单；含中断与恢复的总耗时为 122.672 秒。
- 正式站点浏览器验证了展开的过期说明、标签切换及刷新；桌面 1440 像素和手机 390 像素布局通过，无水平溢出，无脚本或 HTTP 错误。只读探测会话和临时浏览器资料已清理；未绑定用户设备、读取真实 Zotero 内容或调用模型。

验收文件保存在 `outputs/connector-download-20261213`：`public-full-download.json`、`public-resume-verification.json`、`verification.json`、`publication.json`、`browser/public-browser-ui-verification.json`。安装包 SHA-256：`1472d8edda10117f7fb5cfb489ad57f3d77c8cdd45a8da5a7ea94cadf09fe0b1`。

如需撤销网关调优，将 `net.ipv4.tcp_congestion_control` 恢复为原值 `cubic`，并移除上述两个此次新增的持久化文件；无需重启网关。BBR 模块可以保留加载状态。

本次未变更安装器，也没有重新声明干净 Windows 系统的安装验收。研究 Worker 原有的 `identity_unverified` 状态不属于此次下载修复，发布过程未停止或替换该进程。
