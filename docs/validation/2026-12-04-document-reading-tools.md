# 文献阅读与解析工具验证

本轮范围：单份全文、页引用、解析结果缓存、稳定模型前缀及受支持技能解析器入口。
管理看板不在本轮范围；没有新增真实模型请求。

## 功能验证

- 后端知识库、引用、解析、技能接入与迁移回归：485 passed，1 skipped。
- 双栏顺序后续修复：83 passed；只通过完整、精确、无歧义的原文片段映射重排。
- 首轮标题不破坏稳定前缀；报告后对同版本材料追问继续全文阅读。
- 同文件跨库复用解析，生成独立目标版本和引用；强制重解析不命中缓存。
- 技能解析入口固定版本与包摘要，停用/更新阻止新选择，重复请求仍返回已受理任务。
- 未支持的适配器和脚本命令不可选；当前宿主适配器为 pdfplumber/Docling。

## 实际文献的本地模拟验证

`outputs/verify-document-reading-local.py` 以只读数据库加载 Tao 16 页与 PaperJoy，
使用真实对话引擎和 HTTP MockTransport，真实模型请求数为 0。
每页非空白字符均完整保留且无重复，页引用偏移与哈希匹配原文；16 页均进入实际出站载荷。
首轮与追问的稳定正文/技能前缀完全相同。

全文序列化字符从 142645 降为 68250，减少 52.15%。
这是字符测量，实际供应商 token 数、缓存命中和费用降幅均未测量。
7 页能证明与已保存元素顺序精确映射，另外 9 页保留原始全文并标明顺序未验证。
公式、复杂表格和图片仍需原文核对，不把文本覆盖完整声称为语义解析完全正确。

结果：`outputs/document-reading-local-verification.json`。

## 数据库迁移演练

在生产数据库一致性副本上从 0010 升至 0011；所有表记录数保持不变，
旧引用正文及偏移摘要保持不变，SQLite integrity_check=ok，foreign_key_check=0。
原生产库在演练阶段未修改。结果：`outputs/document-reading-migration-verification.json`。

## 部署

前端相关117项测试、typecheck、lint、生产构建通过；桌面/手机8项浏览器检查通过，
无真实API/模型请求或脚本异常。修复了隐藏聊天区域仍占空间，以及解析器不可用原因截断。
临时浏览器与预览服务已关闭。记录：`outputs/document-reading-ui-metrics.json`。

维护前7类任务表均无活动任务。完整备份位于
`backups/document-reading-20261204T124110Z`，生产数据库成功迁移至0011，
旧前端hash资源保留，index最后发布。首次启动发现本机保护脚本硬编码0010，
导致短暂502；已修正为读取`RUNTIME_SCHEMA_REVISION`，3项门禁回归RED→GREEN，
随后于北京时间20:45重新启动API与科研服务。

最终六个认证后接口均返回200，包括`/api/v1/knowledge/parsers`；
实际服务的index与JS/CSS哈希匹配构建目录。公网`https://great-assistant.com/`
返回200；生产SQLite integrity_check=ok、foreign_key_check=0。
检查记录：`outputs/document-reading-live-service-verification.json`、
`outputs/document-reading-deployment.json`。
