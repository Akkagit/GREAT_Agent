# 连接助手 0.2.0 重构实施与验收

日期：2026-12-12。范围：great-assistant 应用、独立 Windows 助手及其发布验证；不涉及 GREAT 解算核心。沿用当前工作区已有实现，未重置或覆盖其他未提交修改。

后续：用户随后明确要求上线，发布进展与结果见[0.2.0 上线记录](2026-12-12-connector-rebuild-production.md)。下文保留实施完成时的候选包状态。

最新：随后按用户要求开展实机测试，修复两项实际故障并发布 0.2.1，见[实机验收与故障修复](2026-12-12-connector-0.2.1-acceptance.md)。

本轮状态：前四阶段的实现及自动化验证完成；第五阶段完成 0.2.0 候选构建、本机隔离安装验收与迁移兼容验证。干净 Windows 和真实公网跨机验收尚未完成，未进行正式发布或真实账号迁移。

## 实施顺序

1. 故障固化：保存 598 个既有源码、配置和测试文件的基线；新增正常期望的回归，首次执行 7 个 Python 用例和 1 个前端用例全部失败，确认覆盖审查发现的真实缺陷。
2. 统一来源：新增 `SourceGateway`，网页、私人聊天、主题检索和既有导入使用同一来源解析。connector 与 bridge 各用自己的适配器；未知 backend 明确拒绝。直接 ZoteroAPI 只接受 local/web。
3. 恢复：初始配对使用独立 bootstrap capability 恢复相同短码，不保存服务端明文凭据；已绑定唤起有同账号设备回执；本地批准摘要对账，拒绝静默扩大授权；暂停根据服务端状态阻止任务和探测。执行及回传记录使用 SQLite，敏感载荷仍由当前用户 DPAPI 加密，旧 JSON 缓存可读取。
4. 文件及导入：当前有效租约可接管同一任务、同一内容的附件；旧租约仍被拒绝。新增持久导入 operation、后台执行器、取消和最终事务校验。来源浏览返回任务并使用分页游标；文献登记与导入成功回执同事务提交。权限区分元数据和 PDF 目录。
5. 安装及迁移：生成 0.2.0 候选包，保留原 Windows AppId、身份目录及旧来源映射；统一验证纳入独立助手环境、测试及源码指纹。完整发布还需要下述外部验收。

本轮继续支持原 bridge、云端和服务器连接。第一方本机 MCP 使用已锁定的官方 SDK；共享 `great-connector-contracts` 包统一三端工具策略。高级远程 HTTP MCP 的协议替换、旧兼容入口的最终删除，以及第二个生产 provider 不包含在这次五阶段切换中，须遵守原方案的后续兼容观察条件。

## 验证证据

- [原始基线快照](../../outputs/connector-rebuild-20261212/baseline.zip)及[文件摘要](../../outputs/connector-rebuild-20261212/baseline-fingerprint.json)。
- [本轮改动清单](../../outputs/connector-rebuild-20261212/changes.json)：36 个既有文件修改、8 个新增源码/测试/包配置文件；基线文件没有删除。该清单按本轮开始时的文件字节比较，区别于包含用户原有工作的 Git diff。
- [交付完整性核对](../../outputs/connector-rebuild-20261212/integrity-check.json)：当前改动摘要、冻结构建输入、安装器字节和公钥目录摘要均与记录一致；[本轮差异](../../outputs/connector-rebuild-20261212/implementation.patch)包含新增文件，仅用于审阅，不应在当前工作区重复应用。
- 定向来源接线：25 passed。
- 恢复与设备协议：44 passed（当时尚未进入附件阶段的用例除外）。
- 文件与来源契约第一轮：29 passed。
- 新前端连接与来源浏览：34 passed；包括非固定偏移的游标往返、响应丢失后复用请求编号；TypeScript 检查通过。
- 恢复、构建、目录与协议扩展验证：87 passed。
- 最终提交注入取消、设备撤销、授权变更、错误 SHA-256，以及真实队列私人聊天和旧网页兼容：12 passed。
- [统一验证报告](../../outputs/connector-rebuild-20261212/verification.json)：2026-12-12 13:41:41（北京时间）完成，六项检查全部通过，退出码 0，耗时 596.547 秒；`source_unchanged:true`。
- [安装验收摘要](../../outputs/connector-rebuild-20261212/installation-summary.json)：0.2.0 冻结程序自检、隐藏窗口检查、真实 MCP stdio 协议握手、隔离安装/同版本修复/故障回退/恢复/卸载。

| 最终全量检查 | 结果 |
|---|---|
| 后台及脚本 | 1748 passed，5 skipped |
| 独立助手环境 | 76 passed |
| 前端 | 46 个文件，557 passed |
| TypeScript | 通过 |
| lint | 0 错误，2 项既有 effect 警告 |
| 前端生产构建 | 通过，产物摘要保存在验证报告中 |

以上全量共 2381 项通过，5 项跳过；前述定向测试属于重叠验证，不另行累计。源码摘要为 `5184e643acf4d8e91db5425dcdc1a009de1bfcdf755ac650fe3fcf7986c74462`。

保留了[首次全量记录](../../outputs/connector-rebuild-20261212/verification-first-run.json)：两个旧测试仅模拟账号身份、没有创建对应账号记录，在新增账号有效性校验下失败。已补齐测试数据库中的有效账号数据，未放松生产校验；随后重新执行上述完整验证。首次执行期间源码仍有修改，其结果不作为最终验收依据。

安装测试使用本工作机上的独立目录、注册表命名空间及测试 AppId；真实用户的协议处理器、自启和现有安装保持不变。路径覆盖 F 盘、中文和空格。故障回退用例预期安装器返回 1，验证旧入口恢复成功；其余安装及卸载用例返回 0。

安装器与冻结运行时的实际产物字节、源摘要和依赖版本记录于对应构建目录的 `build-receipt.json`。候选包尚未发布到公网分发目录，也未使用项目私钥生成新的发布清单。

构建证据：[0.2.0 构建回执](../../outputs/connector-rebuild-20261212/builds/build-20261212T052303Z-afa6fa46/build-receipt.json)、[安装验收明细](../../outputs/connector-rebuild-20261212/builds/build-20261212T052303Z-afa6fa46/installer-check.json)。截图中的 0.1.1 Type Mismatch 已在既有 0.1.2 安装脚本中修复，本次沿用该修复并重新运行真实安装生命周期测试。

候选包 SHA-256：`ebac55dabf61aa8791410ea4b25584c41bc11f3020e8d2c5f3783a4cd1d6300f`，大小 28,381,875 字节。build_id：`433cd930befbc14ab533b0a6129c4d1e17d618eda1a67c218ff46960b431a9df`。生成后再次对照构建输入，源文件摘要一致。

## 当前执行链路

下图表示选择本机助手来源时的执行路径。

```mermaid
flowchart LR
  Browser[网页浏览与导入] --> Submit[持久任务与导入 operation]
  Chat[私人聊天与主题检索] --> Gateway[SourceGateway]
  Gateway --> Submit
  Submit --> Device[设备长轮询与本地执行 journal]
  Device --> MCP[受管 MCP 会话]
  MCP --> Zotero[已批准的 Zotero 范围]
  Device --> Artifact[校验文件与当前租约]
  Artifact --> Import[后台导入执行器]
  Import --> Commit[文献与 operation 回执同事务提交]
  Commit --> Parser[既有解析队列]
```

新来源页的 HTTP 提交不等待电脑返回；同步门面暂留给既有聊天工具回调、建库/同步兼容路径和旧网页。它们共用 SourceGateway 和同一设备授权，但仍是后续 R6 清理的范围。新版主文献浏览和显式导入已使用持久任务。

## 升级和迁移约束

- 先部署匹配的后台与网页，再开放 0.2.0 助手更新。新助手的 bootstrap、launch ack 和运行期报告依赖新接口；不能把候选包单独替换到旧服务器的下载入口。
- 新网页导入必须传 `request_id`，返回可轮询的持久 operation。尚未刷新的 0.1.x 网页不传该字段时，暂由旧同步接口适配并返回原 KnowledgeAccepted，避免过渡期间改变响应格式；兼容层不再用于新版主浏览和导入路径。
- 后台表为增量创建；原 device、source、connection、tool_imports 和文献 SHA 去重记录保留。创建仓库和 schema 移到应用启动阶段，运行请求复用仓库。
- 原 0.1.x 身份和 grant 仍由原 Windows 用户解密，更新不清空凭据。新的本地日志和执行 journal 不替代原 identity/grant 文件。降级时旧版可以读取身份，但不理解新 journal；须先排空任务。
- bridge 迁移继续要求原 token、相同账号、本机批准和新服务成功 health。切换旧连接执行后端与撤销旧任务在同一事务完成；历史 connection ID 保持稳定，不双写导入。
- 按来源回退通过已有 migration rollback 恢复原 bridge；新设备来源禁用。新来源在回退后重新启用和迁移必须再次明确选择，不能在后台自动恢复权限。
- 后台回退前应停止新导入并排空 operation；如仍有未完成 operation，应保留数据库备份和队列记录，恢复 0.2.0 后继续处理。不能仅回退网页后把未完成导入当作已经成功。

## 仍需外部环境验收

以下不是本机自动化的测试成绩：两台干净 Windows 10/11、正式 AppId 安装升级卸载、真实公网账号绑定、真实 Zotero 库浏览/私人聊天/PDF 导入解析、系统休眠与网络切换恢复。当前会话没有这些独立机器和经过选择的真实资料环境。本轮未擅自部署公网、迁移真实账号来源或读取真实文献。

对外发布前应保存这些场景的 build_id、安装器 SHA-256、结果及时间；验证通过后再生成项目签名清单、切换分发入口。继续沿用用户已选择的免费 Ed25519 项目密钥校验，不要求购买 Windows 代码签名证书。
