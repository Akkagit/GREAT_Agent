# Zotero 第一阶段验证

完成时间：2026-12-06 11:40（Asia/Shanghai）。

## 实现范围

技能管理工具服务页、本机/云端只读连接、账号隔离、Windows DPAPI、分页浏览与检索、指定 PDF 共享确认、来源事务绑定、既有解析缓存复用。说明见 [使用与运维文档](../features/zotero-tools.md)。

## 自动验证

- `outputs/zotero-final-backend-tests.log`：60 passed，覆盖 adapter、routes、原知识库 API、缓存、技能解析器、用量看板、runtime schema、技能路由。
- 真实 PDF 测试验证首次解析、从 Zotero 导入相同字节跨库复用缓存、内容变化生成独立快照和保留旧版本。
- 真实认证中间件测试验证 Cookie 身份、跨账号连接不可见、本机管理员限制、伪造身份头无效、跨来源写请求拒绝。
- `outputs/zotero-final-frontend-tests.log`：35 文件、461 passed；offset 状态重构后 `outputs/zotero-review-fixed-frontend.log` 定向 3 passed。
- `outputs/zotero-final-build.log`：typecheck/build 通过；lint 通过。构建保留既有大 bundle 提示。
- `outputs/zotero-browser-results.json`：桌面 1600×1050、手机 390×844，无横向溢出、无运行时异常、字体与主导航一致、多附件选择、提交前共享确认。截图 `outputs/zotero-desktop.png`、`zotero-mobile.png`、`zotero-services-desktop.png`、`zotero-services-mobile.png`。
- `outputs/zotero-shadow-verification.json`：复制数据库后重复初始化幂等；保留 6 篇已有文献、14 条用量记录，主业务 schema 0011 不变。

## 独立审查与修复

一次只读复核发现三项 P2，均用新增测试先复现失败，再修复并通过回归：
1. 对 Zotero HTTPX/HTTPCore 日志作上下文隔离脱敏，签名下载 URL 和认证信息不进入日志，其他 HTTP 日志保留。
2. 分类分页请求加锁，按服务端 offset 推进并按 key 去重，连续点击不会跳过分类。
3. 固定保存时的规范授权目录，发现目录被 junction/symlink 重定向后拒绝读取。

无遗留次要发现，无搁置判断。

## 上线检查

- 停机前 7 类任务表均空闲；完整备份 `F:/GREAT_Agent/backups/zotero-20261206T033820Z`。
- `outputs/zotero-deployment.json`：tool schema 1、runtime schema 0011、原静态资源保留。
- `outputs/zotero-live-service-verification.json`：9 个线上 API 均 200，PaperJoy 仍启用，index 与 JS/CSS 哈希和本次构建一致。
- 公网首次探测失败发生在隧道启动窗口；`outputs/zotero-public-recheck.json` 确认 https://great-assistant.com/login 返回 200，约 3.11 秒。
- 本机 Zotero 根 API 返回 200；未查询实际私有条目、未读取 Codex 凭据、未自动创建生产连接。

## 验证边界

云端与导入链路使用模拟 Zotero、生成 PDF 与临时数据库。真实云端 key、实际 Zotero 私人/群组库和 WebDAV 附件尚未做数据访问验收，需用户在页面配置连接并明确选择附件。无真实模型请求、无模型额度消耗。当前附件地址白名单不适配任意第三方文件托管地址；云端不支持的文件可从本机授权目录导入。
