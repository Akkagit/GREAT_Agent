# 无文献对话与 Zotero 目录验证

2026-12-06：允许空 selected 文献会话；新会话增加账号私有 ACL；接入实际只读分类/书目工具和零模型目录快捷查询。

验证记录：
- 后端相关回归：`outputs/open-literature-final-backend.log`，141 项通过。
- ACL HTTP 专项与实时工具审查修复：`outputs/open-literature-review-fixes.log`，18 项通过。
- 审查后 engine/service/ACL/tools：`outputs/open-literature-final-focused.log`，63 项通过。
- 前端全量：`outputs/open-literature-all-frontend.log`，38 文件、468 项通过；后续局部 UI 修复另有定向日志。
- `outputs/open-literature-browser-results.json`：桌面及手机模拟 API 验收，不勾文献、无模型凭据的快捷发送、私有标记、目录显示、无横向溢出。
- `outputs/open-literature-real-directory.json`：当前用户已配对的本机 Zotero 真实只读验证，18 个分类，2.98 秒，0 次模型请求；目录正文仅保存在限制访问的本机目录。

独立审查发现并修复：目录意图过宽、慢连接超时、连接列表调用未记入工具执行记录；补充无模型配置快捷发送及工具回答隐藏模型流占位。既有论文引用校验保持，实时数据仅查询当前账号连接。

未请求真实付费模型，没有导入或写回私人论文。上线后服务和静态资源匹配验证保存在 `outputs/open-literature-live-service-verification.json`，部署备份在 `outputs/open-literature-deployment.json`。

最终补充：前端定向 23 项通过，typecheck/lint 与构建通过；桌面/手机浏览器 2 场景、0 异常。部署前 8 类任务表均空闲，完整备份 `backups/open-literature-20261206T095056Z`。启动后 local_ready/public_ready 均为 true；11 项受保护 API 返回 200，线上 JS `index-DeS3IqEM.js` 与新构建一致。
