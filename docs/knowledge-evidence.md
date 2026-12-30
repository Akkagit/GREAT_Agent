# 文献问答证据与 PDF 重解析

默认检索配置和显式 `GREAT_AGENT_RETRIEVAL_PROFILE=v3` 都使用同一套证据总预算。配置切换会改变版面、切片和证据选择。旧会话保留原始版本号和引用范围，仍按当前权限检查可读性。

## 复核问答

- 同时检查 `retrieval_passes` 里的检索前五名、实际发送的证据编号和保存的 `source_spans`。补表和补充数量证据只调整本轮引用顺序。原检索次序应当能从跟踪记录还原。
- 快速问答总共两轮检索。尾问和缺失时的标识符重试共用第二轮。首轮有结果时，先合并两轮候选，再按发给模型的 JSON 实际长度分配摘录。第二轮空、重复或过长时，首轮的完整候选仍可用。单轮证据表至多 8 项，序列化后至多 5,200 个字符。
- 逐例核对定量问题中的上限或下限、计量对象、原句与单位。额外证据必须来自同一文档版本。遇到无法整句容纳的数字或公式时，保留已有可用证据。带 `clipped_quantity_unverified` 的内容需要回到原文核对，尤其是符号、小数点和指数。
- 表题和后文应来自同一文档、同一版本、连续的块。跨页表体还要求下一页及相符的列结构。跨页普通语句续接和表体匹配是两种独立判断。

## 估算并分批验证解析成本

PDF 坐标仍保存为旋转后 MediaBox 左上角坐标。解析时使用 CropBox 与 MediaBox 的可见交集，保留合法组合字符并记录异常对象。解析配置键已更新为 `pdfplumber-media-3`。这次变化不改写原始 PDF，不自动重建历史版本，也不会改变 Docling 或纯文本的缓存键。

1. 从隔离库提取在用的 pdfplumber 文档，按文件 SHA-256 和目标配置去重。用目标环境实际的 `parser_cache_descriptor("pdfplumber", "application/pdf", max_pages=...)` 与 `processing_keys(sha256, descriptor)` 计算解析键、分块键和全文检索键。页数上限、依赖版本和 v2/v3 配置要与工作进程一致。
2. 以目标解析键匹配 `knowledge_extraction_heads`，再按分块键和同一次提取的 `extraction_hash` 匹配 `knowledge_artifacts`。分别统计尚无提取、只有提取、已有完整切片的不同内容数。首次处理新键可能增加一套正文和索引。主动重解析仍会运行解析器，跨库上传才走缓存复用判断。
3. 在隔离副本中先试一份原件，再跨库上传相同原件，最后对原文档重解析。核对旧会话引用的版本、文本、偏移和页框，撤权后应不可用。保留旧提取和历史引用，不要直接修改旧版本的配置键。
4. 将旋转、裁切、组合字符、非零原点双栏、公式与跨页表格作为首批样本。每批通过后再扩大范围。对照发布耗时、队列等待和索引增量，出现引用错位、符号缺失或反复重试时暂停后续批次。

在独立 PG 验证库中，于试验前、首次新键发布后及同键复用后分别执行以下只读查询。两次采样期间保持同一词法代次，向量启用时等候对应文档发布完成。统计覆盖全库，采样期间应避免其他写入。

```sql
SELECT
  (SELECT count(*) FROM app.knowledge_documents) AS documents,
  (SELECT count(*) FROM app.knowledge_artifacts) AS artifacts,
  (SELECT count(*) FROM app.knowledge_chunks WHERE text <> '') AS canonical_chunks,
  (SELECT generation FROM app.lexical_state WHERE singleton) AS active_generation,
  (SELECT count(*) FROM app.lexical_postings p
    JOIN app.lexical_state s ON s.generation = p.generation AND s.singleton) AS active_postings,
  (SELECT count(*) FROM app.knowledge_segment_vectors) AS stored_vectors,
  (SELECT count(*) FROM app.knowledge_segment_vectors v
    JOIN app.knowledge_index_segments s ON s.id = v.segment_id
    JOIN app.knowledge_publications p ON p.generation_id = s.generation_id) AS published_vectors;
```

同键复用会增加本地文档和引用映射。对于已有完整实体及对应索引的同一内容，非空正文块、活动倒排记录和向量数量应保持稳定。向量关闭时单独核验词法结果。

## 本地回归入口

新增的 `backend/tests/test_knowledge_evidence_regressions.py` 和 `backend/tests/test_knowledge_pdf_boundaries.py` 覆盖默认与 v3 配置。后者用 PDFium 验证实际可见区域与高亮框位置，并在 SQLite 里验证跨库复用、重解析及历史引用。PG 实体增量需按上面的步骤另测。
