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
run_migration reindex
run_migration verify
python deploy/linux/instance_files.py verify "$SNAP" "$INSTANCE"
alembic -c backend/alembic_pg.ini -x database="$PGDATABASE" current
```

导入仅接收 SQLite 版本 `0014`。每次重试用另一空库和新目录。导入事务直接执行 `pg_0001.sql` 和版本登记。若单独验证空结构，在另一只装有 vector 的 PG 18 空库运行 `alembic -c backend/alembic_pg.ini -x database="$PGDATABASE" upgrade head`，切勿对待导入库预先建表。Alembic 使用 `ops.alembic_version`，不提供删除式降级。旧 SQLite 保留本机维护链。迁移文件的对应关系见 [SQLite 清单](sqlite-disposition.md)。

`verify` 只用于未放写的原始批次。核对许可、用量、引用、历史请求、原件、技能归档、日志和结果文件后，保留离线库。单独核对共享库的具体 ID、账号权限和所有在途调用。批次中未决科研费用保持冻结，旧登录和配对需重新建立。不得将未确认结果解释成可以重发。手机号标识密钥只在有权限的 Windows 源端比对。受 DPAPI 保护的旧外部凭据须另行授权重绑。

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

## 维护、备份和恢复

`great-api.service`、`great-backup.service` 和 `great-failure@.service` 是模板。先替换路径和角色，用 `systemd-analyze verify` 验证。失败事件仅写本机日志。网关 `Caddyfile` 默认绑定回环，演练设 `GREAT_LISTEN=http://:端口`，使用指定 Host，禁止直达 API 的外部连接。创建 `GREAT_STATUS` 下的 `maintenance` 文件后确认 HTML 和 JSON 均为 503，带 Retry-After 和 no-store。等待在途请求排空，停止 API 与所有写入者，关闭数据库写许可并检查无活动连接。

使用 `PGDATABASE`、`PGHOST`、`PGPORT`、`INSTANCE`、`RELEASE`、`MODEL`、`APP_KEY_VERSION`、`BACKUP_KEY_VERSION` 和私有的 `CREDENTIALS_DIRECTORY/backup_key`。密钥版本只是标识。备份用户须可读实例和发布文件，不能改动应用。systemd 模板的 `backup.env` 还需指定 `BACKUP_ARCHIVE` 为备份用户可写的绝对新路径，可置于 StateDirectory。每批独立命名，保留上一验证成功的批次。

```bash
bash deploy/linux/offline-backup.sh "$BACKUP_ARCHIVE"
export PGDATABASE=great_restore_lab
export INSTANCE="$NEW_EMPTY_INSTANCE_PATH"
export EXPECTED_SITE=lab EXPECTED_BATCH="$BATCH"
createdb "$PGDATABASE"
bash deploy/linux/restore.sh "$BACKUP_ARCHIVE"
python deploy/linux/instance_files.py verify "$SNAP" "$INSTANCE"
run_migration verify
```

恢复由能安装扩展的受控恢复角色执行。解密后先核对加密包内的清单、发布和模型摘要、密钥版本、数据库转储、文件和路径，再在单事务内恢复。恢复库保持禁止写入，不继承角色授权。备份格式针对离线演练，不覆盖外部密钥、完整发布物和模型本体，它们须另外保全。校验失败则隔离该批次和新目录，不覆盖旧库、不复用残留目录、不自动重发外部操作。已有新写入时只从最新可信 PG 数据继续恢复。
