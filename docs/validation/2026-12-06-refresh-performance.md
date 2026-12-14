# 页面刷新传输优化

问题：公网刷新慢。本机 API 初始化约 0–16 ms；公网登录响应约 1–2 秒。浏览器实际加载确认版本化主脚本 1,700,391 字节，未压缩，认证中间件又统一覆盖为 no-store，普通刷新反复下载脚本与样式。

修复：静态站点开启 gzip；仅成功返回的带哈希构建资源使用 private, max-age=31536000, immutable。HTML、账号、API、文献文件和错误响应继续 no-store。静态资源仍经过登录验证；Range 与 HEAD 保持原有语义。API 和 SSE 不经过静态压缩。

验证：

- `outputs/refresh-delivery-final-tests.log`：57 passed、2 skipped，覆盖压缩内容、304、未登录、注销后请求、字节范围及既有认证/私有材料/会话权限。
- `outputs/refresh-browser-before.json` / `refresh-browser-after.json`：真实 Chrome 访问本机服务，仅限本机的短期诊断身份，不输出私人正文。冷加载 1,847,448 → 591,834 字节；普通刷新 1,800,936 → 47,602 字节，减少约 97.4%，脚本与样式缓存命中。
- `outputs/refresh-delivery-live.json`：主脚本线上本机进程 gzip 后 520,409 字节，与原构建解压后逐字节一致；HTML 与数据接口仍 no-store。
- 启动管理器 local_ready/public_ready 均通过，三个实际进程在线。未消耗模型额度。
- 完整备份：`backups/refresh-delivery-20261206T103319Z`。

上述浏览器耗时为本机结果，不代表用户公网耗时。公网链路延迟仍存在；本次已消除每次刷新重复下载大包的已验证瓶颈。普通刷新可以复用缓存，强制刷新仍会重新下载压缩资源。
