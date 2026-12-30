# GREAT Assistant 在本地 Linux 环境的 PostgreSQL 演练

本目录用于本机隔离演练。`profile = "cloud"` 选择 PG、单进程 API 与禁用服务器本机解算的配置。所有演练流量限定在 Unix socket 或回环地址。模板默认拒绝写入，不含账户密码、短信密钥、模型凭据、文献、安装包和域名证书。部署前还需单独完成真实双端验收、授权、流量和恢复检查。

## 准备环境和发布物

1. 使用独立的 Linux 用户和私有实例目录。PG 18 仅通过 Unix socket 监听，普通 API 角色 `great_api` 和备份角色 `great_backup` 无建库建角色权限、无超级用户权限。使用独立的数据库所有者初始化和恢复，在空目标库安装 `vector` 扩展到受信的 `public` 模式，并撤销普通用户对该模式的 CREATE 权限。数据库登录使用本地 peer 映射或 SCRAM，禁止在命令行中写明文密码。
2. 按指定 Git 提交导出源码至新目录。用已安装 uv、Python 3.11、Node 24 和 npm 的构建用户在根目录运行 `bash deploy/linux/build.sh`。发布目录与实例目录必须分离。构建后验证 `sha256sum --check --quiet release.sha256`，固定目录权限使 API 无权写入。发布目录需要包含前端、配置、安装好的虚拟环境、迁移和演练脚本。按已核验清单单独准备 `data/releases` 下的桌面安装包和签名清单，以及 `data/distributions/great-connector` 对应的文件。
3. 使用 `umask 077`。下文 `RELEASE` 为发布目录，`INSTANCE` 为尚未创建的实例路径，`MODEL` 为本机已核对指纹的 E5 ONNX 目录，`SNAP` 为独立只读快照路径，`PGHOST` 为本地 socket 目录，`PGPORT` 为该实例端口。`PGDATABASE` 必须与目标一致。运行前清除开发仓的 `PYTHONPATH` 和代理、模型与短信环境变量。Linux 受控目录须预留解密、转储和完整文件副本的空间。

## 冻结、导入和验证

在源端独立停止写入后，用旧环境兼容的新代码运行 `python -m great_agent.pg.snapshot SOURCE OUT`。源目录须含 `data` 和 `runs`，OUT 必须为新路径。快照使用 SQLite backup 接口逐库捕获，多库一致性依赖调用方提前停写。`files.json` 包含文件摘要，需另存可信清单。禁止将快照放进发布目录或 Git。

以下命令在隔离 Linux 的发布根目录运行。`SOURCE_RUNS` 是旧库记录中的 Windows 运行目录。`SHARED_COUNT` 仅在逐库核过原有共享语义后填入，默认应为 0。模拟批次与真实业务库严格分开。

```bash
set -euo pipefail
umask 077
export PATH="$RELEASE/.venv/bin:$PATH"
unset PYTHONPATH
export PGDATABASE=great_import_lab
createdb "$PGDATABASE"
psql -X -v ON_ERROR_STOP=1 -c 'REVOKE CREATE ON SCHEMA public FROM PUBLIC' -c 'CREATE EXTENSION vector'
run_migration() {
  python -m great_agent.pg.migrate "$1" --database "$PGDATABASE" --site lab --batch "$BATCH" \
    --snapshot "$SNAP" --source-runs "$SOURCE_RUNS" --runs "$INSTANCE/runs" \
    --legacy-shared "$SHARED_COUNT" --model "$MODEL/model_qint8_avx512_vnni.onnx" --tokenizer "$MODEL/tokenizer.json"
}
run_migration preflight
python deploy/linux/instance_files.py stage "$SNAP" "$INSTANCE"
run_migration import-sqlite
# 仅在需要 E5 向量时执行。短语索引随导入完成。
run_migration reindex
run_migration verify
python deploy/linux/instance_files.py verify "$SNAP" "$INSTANCE"
alembic -c backend/alembic_pg.ini -x database="$PGDATABASE" current
```

导入仅接收 SQLite 版本 `0014`。每次重试用另一空库和新目录。导入事务依次执行 `pg_0001.sql`、`pg_0002.sql`，登记版本并回填首代词法索引。若单独验证空结构，在另一只装有 vector 的 PG 18 空库运行 `alembic -c backend/alembic_pg.ini -x database="$PGDATABASE" upgrade head`，切勿对待导入库预先建表。Alembic 使用 `ops.alembic_version`，不提供删除式降级。旧 SQLite 保留本机维护链。迁移文件的对应关系见 [SQLite 清单](sqlite-disposition.md)。

`verify` 只用于未放写的原始批次。核对许可、用量、引用、历史请求、原件、技能归档、日志和结果文件后，保留离线库。单独核对共享库的具体 ID、账号权限和所有在途调用。批次中未决科研费用保持冻结，旧登录和配对需重新建立。不得将未确认结果解释成可以重发。手机号标识密钥只在有权限的 Windows 源端比对。受 DPAPI 保护的旧外部凭据须另行授权重绑。

## 已有 PG 库的升级与词法回退

先停止 API、排空写入并关闭 `ops.site.writable`。用旧发布物保存并验证升级前备份。在隔离克隆上以数据库所有者运行下列命令，`PGDATABASE`、`PGHOST`、`BATCH` 和站点须与目标一致。预留新旧两代倒排、WAL 和临时排序空间。

```bash
lexical() {
  python -I -B -m great_agent.pg.migrate "$@" --database "$PGDATABASE" --site lab --batch "$BATCH"
}
alembic -c backend/alembic_pg.ini -x database="$PGDATABASE" upgrade head
psql -X -v ON_ERROR_STOP=1 -f deploy/linux/roles.sql
lexical verify-lexical
```

升级在同一事务内从旧库所有非空规范正文回填倒排和短语索引。导入和升级都以章节与正文为依据，逐版本分批重算词项、词频、文档长度、文档频率及带位置和权重的短语向量。同步验证本地证据版本、文档、序号和规范块的对应关系。空文本和合法零词块单列统计。升级保留原解析、共享映射和 E5 向量。初次从 SQLite 导入时，启用向量检索还需执行上文的 `reindex` 并单独核对向量覆盖。

已部署库先执行 `roles.sql`。需要单独修复短语时，停写后运行 `lexical reindex-phrases`，再运行 `lexical verify-lexical`。整个短语重建只用本地正文和 PG，失败时回滚。API 启动及切代后按数据库、代次和分析器共享一次覆盖检查。常规就绪请求只复核结构、状态和权限。部署和备份前须执行离线深检。

以后仅重建词法统计时，在相同的离线条件下先用 `lexical verify-lexical` 记录活动代次，再执行 `lexical reindex-lexical`。重建在提交前补齐并发发布的完整版本。需要回退时，用 `lexical activate-lexical --generation "$PREVIOUS_GENERATION"` 指定记录的旧代次。该操作会补齐后来发布的正文，拒绝不兼容的分词器或统计不一致的代次。两种操作都保留上一代，均无需启动 E5。完成后运行 `lexical verify-lexical` 并复核权限和检索结果。恢复旧版 `pg_0001` 备份时使用与备份匹配的旧发布物和空库，验证成功后再按上述步骤升级。

### 保留可回退的代次

每次重建都会增加一整代索引。先记录 `SELECT generation,analyzer,created_at FROM app.lexical_generations ORDER BY generation` 的输出，确认活动代和待保留的回退代。停写并保留独立的已验证备份后，运行 `lexical prune-lexical --generation "$PREVIOUS_GENERATION"`。该命令补齐并核验回退代，核验活动代，删除两者以外的全部代次。若两代相同、权限失效或校验失败，清理整体回滚。用 `lexical verify-archive` 复核保留代次。可用 `pg_total_relation_size('app.lexical_postings')` 和各代行数估算空间，删除后物理页面通常留给 PG 重用。

### 在 pg_0002 上切换检索版本

服务器环境变量 `GREAT_AGENT_RETRIEVAL_PROFILE` 可设为 `v2` 或 `v3`。未设置或值无法识别时按 `v2` 处理。请在 Alembic、迁移命令、API 和 worker 中使用同一份发布物和相同配置。下文的 `export` 只影响当前终端，服务环境需单独配置并重启。

词法代次独立于 PDF 版面设置。S3.2 在 Alembic 首次升级、SQLite 导入和 `reindex-lexical` 时默认创建 `bm25-v4`。旧代保留原有分词、长度和统计定义，发布仍按活动代写入。`GREAT_AGENT_LEXICAL_ANALYZER` 只影响新代，在需要重建历史分析器时可明确指定 `bm25-v2` 或 `bm25-v3`。不支持的值会被拒绝。构建配置不会改写历史迁移。

在已有 `pg_0002` 库升级时，先按上节流程停写、备份并核验站点。使用兼容三代分析器的发布物。记录旧代编号并将以下命令的输出保留在本地。

```bash
lexical verify-lexical
PREVIOUS_GENERATION=$(psql -XAt -v ON_ERROR_STOP=1 -c 'SELECT generation FROM app.lexical_state WHERE singleton')
test -n "$PREVIOUS_GENERATION"
printf 'previous generation = %s\n' "$PREVIOUS_GENERATION"
GREAT_AGENT_LEXICAL_ANALYZER=bm25-v4 lexical reindex-lexical
lexical verify-lexical
psql -X -v ON_ERROR_STOP=1 -c 'SELECT generation,analyzer FROM app.lexical_state JOIN app.lexical_generations USING (generation)'
```

回退时停写，使用同一份新发布物。若存在保留的旧代，可执行 `lexical activate-lexical --generation "$PREVIOUS_GENERATION"` 并运行 `lexical verify-lexical`。若没有旧代，可按需执行 `GREAT_AGENT_LEXICAL_ANALYZER=bm25-v2 lexical reindex-lexical` 再校验。切换代次不会回退查询代码、解析结构、向量或业务写入。切回旧版应用与归档需另用匹配的发布包和新库。

切换词法代次不会重算 E5，也不会改变已有正文。旧 PDF 要应用 V3 版面解析和结构切片，须在 V3 配置下重新解析并发布新文档版本。回退词法代次也不会撤销已发布的新切片。旧会话继续绑定原版本。

## 仅在一次性克隆上运行

1. 从已核验、无人连接的离线库创建专用的 `great_lab_*` 克隆，并为该克隆复制新的实例目录。永远保留一个未放写的源批次。`psql -X -v ON_ERROR_STOP=1 -f deploy/linux/roles.sql` 分配权限。独立配置 `pg_hba.conf`，仅允许授权角色通过指定 socket 访问克隆。只有克隆库所有者可在校验站点和批次后设置 `ops.site.writable=true`。结束时先停测试进程再重置为 false。
2. 复制 `api.toml.example` 到私有目录，逐项设置实际路径、端口、库名、批次。仅对该克隆同时开启 `permit_writes`。以 `LoadCredential` 或 0700 私有目录 `CREDENTIALS_DIRECTORY` 提供 `db_password` 和 `app_key`，文件权限 0600。`app_key` 为本次隔离环境独立生成的 Fernet 密钥。`backup_key` 由备份进程独立持有。生产环境还需验证密钥托管、轮换和异机恢复。
3. 启动入口为 `.venv/bin/great-agent api --config "$LAB_CONFIG"`。数据库锁只保护本库的 API 所有者。跨库或异机单站写入仍需维护窗口和独立放行记录。服务进程必须先退出，再运行下面的独占测试。错误站点、错误批次、错误角色或旧所有者不得重新放行。

```bash
python scripts/pg_rehearsal.py "$LAB_CONFIG"
python scripts/pg_gateway_rehearsal.py "$LAB_CONFIG"
python deploy/linux/check_ordering.py "$LAB_CONFIG"
python deploy/linux/check_failures.py "$LAB_CONFIG"
python deploy/linux/check_api.py "$LAB_CONFIG" 45
python deploy/linux/check_uploads.py
```

这些测试会新增账号、转交资源、修改短信测试状态、轮换游标、写入模拟事件、重建部分索引和撤销设备。第一项依赖本次业务快照的固定样本，须用全新克隆。故障测试要求本机所有者连接参数与配置一致。负载测试须在已安装虚拟环境内运行。网关测试使用真实 Caddy 与回环 HTTP，SSE 与请求体由测试处理器提供，授权和下载走真实服务。限值以完整请求体计算，4、34、52、65 MiB 分别保护配置、技能、文献和附件，应用仍独立执行文件限制。

## S3.1 的 PostgreSQL 回归

仅在安装了 PostgreSQL 18、pgvector、libacl、GnuPG 的隔离 Linux 构建机上运行。不要把真实归档放入 CI。运行 `bash deploy/linux/check_pg.sh` 将创建新的私有 Unix socket 集群、两个普通数据库角色和合成文件，退出时清理。GitHub 的 Linux 作业另外用独立的非特权用户 `nobody` 检查 ACL。测试覆盖真实授权重试、重复 Token、用户名和手机号冲突、技能 ZIP 安装与预览隔离、30 组双入口词法检索、撤权、同版本并发发布、写锁超时、归档拒绝条件及还原后的权限。CI 使用确定性的向量替身，真实模型对照单独在本地做。

在已授权、允许写入的一次性 `great_lab_*` 副本上运行下列检查。API 进程须先停止。PG 所有者连接参数和配置中的库名、socket、端口须一致。评测会新增测试会话。模型只使用本机 E5。

```bash
python deploy/linux/check_retrieval.py "$LAB_CONFIG" "$SNAP" "$LABELS" "$NEW_REPORT"
python deploy/linux/check_mixed.py "$LAB_CONFIG" --seconds 600 --repeats 3
python deploy/linux/check_mixed.py "$LAB_CONFIG" --seconds 60 --repeats 1 --largest
```

单文献对照要求标注文件的 `document_sha256` 唯一对应已授权的共享文献，`cases` 至少 30 项，各含唯一 `id`、`query` 和正确片段的 `expected` 序号数组（从 0 起）。可用 `critical=true` 标记关键题。脚本核对两端版本、片段 ID、序号、原文与章节，在临时 SQLite 副本重建 Qdrant。报告中 `rank` 为正确证据在前五条中的首个排名，0 表示未命中。比较 SQLite FTS5 与 PG 词法、旧混合与 PG 混合。任一混合通道降级、命中数下降或关键题在 PG 漏检均失败。真实标注和报告保存在项目外的私有目录。合成样例与自动拟题不代替人工审定。

PG 使用授权范围内的 BM25。V4 以正文和章节的词元、中文二元组计长，编号和同义词不额外增加长度。按同义组取最高贡献，保留精确缩写及英文邻接短语，覆盖率对显式缺失编号扣分。单字带句尾标点仍可查找，混合查询最多补充四个孤立汉字，排除常见虚词。纯单字使用独立位置扫描。向量先映射并按父片取最佳段，再截前 20。RRF 常数为 60，词法相对分上限 0.6，覆盖率贡献上限 0.2。单个、同分和微差候选不再获得满额相对分。报告区分发布数、应有段数、实际向量、有效父片和是否真正融合。对照时可附加 `--baseline "$OLD_REPORT"`，脚本同时核对旧报告的 SQLite 对照和两个 PG 前五命中总数，列出退化题号。

### S3.2 发布与重试演练

解析结果发布在一个事务中先写入不可见的数据，临近提交才取得 writer 锁并复验所有权、来源与活动版本。暂时性数据库异常按约 1、4、16 秒退避，最多额外三次。已知失败会记录，提交结果未知先查状态。重试检查点保存在实例 staging，绑定作业、原件摘要、解析配置和结果。备份前应等待带检查点的重试结束。未结检查点或损坏的重试元数据会阻止生成可用归档。不要手工调整重试字段或复制暂存结果。

以下压测仅适用于预置有已发布共享 GNSS 文献、无在途任务的专用 `great_lab_publish_*` 克隆。脚本将写入临时用户和仅含测试元数据的作业，不能用该库制备备份或上线。每一档均从原始只读库另建克隆，更新配置和环境变量，各跑三轮。0 表示重放块数最多的共享版本。压测结束后关闭克隆写入并销毁专用实例。

```bash
python -I -B deploy/linux/check_publication.py "$LAB_CONFIG" --clients 5 --sizes 0 240 510 900
python -I -B deploy/linux/check_publication.py "$OTHER_LAB_CONFIG" --clients 10 --sizes 0 240 510 900
```

混合负载使用进程内 ASGI、桌面续期、真实 PDF 子进程裁剪和本地向量重建。默认对小文献反复发布，`--largest` 改测最大点数文献。每轮各跑一次单用户和 5 并发，另跑最多 60 秒的 10 并发压力档。不要把这些延时当作公网 SLA。管理员可从 `/api/v1/diagnostics` 的 `pg_locks` 读取进程内计数。p95 和最大值仅取每类最近 512 个样本，毫秒计。`wait` 表示取锁耗时，`until_checkin` 从拿锁量到连接归还，包含提交和池操作。`writer.busy` 与 `pool.timeout` 要分别检查。索引发布按版本复核原发布指针及正文，竞争失败会整体回滚。账号转交、权限变更和设备操作仍按原事务顺序执行。写锁等待超时仍为 2 秒。

## 维护、备份和恢复

安装并核对 `great-api.service`、`great-backup-access.service`、`great-backup.service` 与 `great-failure@.service` 模板。先替换路径、服务账号和环境值，再运行 `systemd-analyze verify`。Linux 账号 `great-api` 和 `great-backup` 均为非 root，UID 必须不同。数据库账号分别是 `great_api` 与 `great_backup`。先由数据库所有者预置两个独立的普通 LOGIN 角色，禁止继承其他写权限，用 `pg_ident.conf` 配合本地 peer 认证或独立的私有凭据。备份账号须可读发布树与模型，不能修改它们。不向它提供 API 凭据。

保持 `UMask=0077`。使用支持 POSIX ACL 的文件系统与 `libacl.so.1`。实例父目录须能由两个服务用户穿越。由 API 用户在新实例部署完毕、核过文件清单后执行一次初始化。它会建立缺少的空业务目录并设置专用 ACL，覆盖原有访问 ACL。只在专用实例目录使用。实例根与 `data` 仅授予穿越权限。备份用户只读 `runs`、`data/knowledge`、`data/skills`、`data/releases`、`data/distributions`。所有凭据和其他私密内容须留在五棵目录之外。不要放入软链接、硬链接、设备文件或旧数据库。

```bash
export GREAT_API_USER=great-api GREAT_BACKUP_READER=great-backup
"$RELEASE/.venv/bin/python" -I -B -m great_agent.pg.file_access initialize
```

1. 网关演练只绑定回环，使用指定 Host。创建 `GREAT_STATUS` 下的 `maintenance` 文件，确认 HTML 和 JSON 均为 503 且有 Retry-After、no-store。排空请求，停止 API 和所有写入者，由所有者关闭数据库写许可，确认无其他客户端。备份模板要求 `/run/great-gateway/maintenance` 存在。
2. 备份单元先以 API 身份执行 `prepare`，补齐运行日志等新增文件的 ACL。准备阶段不会创建缺失的业务目录。PDF 和技能 ZIP 使用临时文件发布前显式设 ACL，保留严格 umask。备份单元再以只读备份账号执行，任一目录不可访问或缺失、引用失配、重复硬链接、复制前后文件变化均拒绝生成最终包。文献和技能校验 SHA-256，结果文件另核对数据库长度，日志按引用核对存在，所有文件核对实际摘要。
3. 配置 `PGDATABASE`、`PGHOST`、`PGPORT`、`INSTANCE`、`RELEASE`、`MODEL`、`APP_KEY_VERSION`、`BACKUP_KEY_VERSION` 与 `CREDENTIALS_DIRECTORY/backup_key`。密钥版本只是标识。`backup.env` 需指定备份用户可写的新绝对路径 `BACKUP_ARCHIVE`，例如放在 `/var/lib/great-backup` 下。每批独立命名，保留上一份已验证的归档。单元会自动先执行权限准备。手工演练时依次切换对应的 Linux 账号。

```bash
# API 用户
"$RELEASE/.venv/bin/python" -I -B -m great_agent.pg.file_access prepare
# 只读备份用户
PGUSER=great_backup bash "$RELEASE/deploy/linux/offline-backup.sh" "$BACKUP_ARCHIVE"
```

备份在确认无其他客户端后，以 `great_backup` 开启只读、可重复读事务，核验 API 和备份权限、活动代、全部历史代的现有版本、短语和文件引用。通过后导出同一快照交给 `pg_dump --snapshot`，保持导出事务直到转储结束。事务结束后再核对文件和数据库摘要。任何环节失败都不发布归档，保留上一份备份。旧代允许尚未补入切代后才发布的文档，重新激活时会先补齐。

恢复使用独立的数据库所有者连接，须能安装 vector 扩展。文件操作以目标 API 用户或受控恢复管理员执行。恢复时只向该进程临时提供所需凭据，禁止把所有者凭据放进 API 服务环境。目标目录必须不存在，父目录必须存在且可信。两个普通数据库角色须预先存在。保留维护状态。

```bash
export PGDATABASE=great_restore_lab
export INSTANCE="$NEW_EMPTY_INSTANCE_PATH"
export EXPECTED_SITE=lab EXPECTED_BATCH="$BATCH"
export GREAT_API_USER=great-api GREAT_BACKUP_READER=great-backup
createdb "$PGDATABASE"
bash "$RELEASE/deploy/linux/restore.sh" "$BACKUP_ARCHIVE"
# 以下两步只适用于尚未产生业务写入的原始批次
python "$RELEASE/deploy/linux/instance_files.py" verify "$SNAP" "$INSTANCE"
run_migration verify
```

恢复前校验归档格式、站点、批次、密钥版本、发布与模型摘要、转储和文件清单。数据库在单事务中还原，保持 `writable=false`。随后对实际目标文件重新比对数据库引用，交接文件属主和 ACL，自动执行 `roles.sql` 并检查权限。单独实测 API 能读业务表且不能改 `ops.site`、备份用户能读取却不能改业务数据。任何失败均隔离新库和目录，不覆盖原库，不重用半成品，不自动重发外部操作。

新归档使用格式 3。还原后在交接文件和授权前执行 `verify-archive`，从正文再次独立核验。旧归档须用匹配的旧发布物离线恢复，独立核对完整快照、补授权后再生成新格式。归档不含完整发布物、模型本体或密钥。另存可信的源提交、发布物、构建依赖和工具链版本、`release.sha256`、模型和独立密钥。目标机可以重新构建，必须通过原清单摘要和逐文件校验。清单不覆盖全部系统库与解释器，迁移时不要直接复制含绝对路径的虚拟环境。异机复建和业务放写仍需单独验收。
