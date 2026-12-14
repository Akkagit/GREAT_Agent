# 管理员模型调用看板验证

实施依据：用户审核第二版渲染图，要求仅管理员右上角入口、保留三工作区tab，字体统一。

## 实现

- `monitoring/usage.py`：主库附加物理调用账本、ContextVar身份隔离、流式及非流式计量、失败/取消部分用量保留。
- 共用模型传输及文献翻译/公式模型均接入；科研提交账号持久化到受理预算，后台执行按该账号计量。
- `api/usage.py`：管理员校验、日期和账号/模块/模型/技能筛选、趋势、分页/聚合/CSV。
- `AdminUsage.tsx`：审核布局、未知值、错误/重试、返回工作区和明细下钻。
- 统一UI字体变量，替换各工作区历史Bahnschrift标题字体；代码/数学专用字体保留。

## 验证结果

- 后端三工作区/鉴权/流式联合：87 passed。
- 新增计量、历史去重、可信账号与取消用量：7 passed。
- 翻译/公式及计量补充回归：81 passed，另1项测试夹具导入错误随后修正并通过。
- 前端全量：34文件、458 tests passed；typecheck、lint通过，生产构建完成。
- 桌面1600×1050、手机390×844浏览器检查：三tab、字体一致、2图表、明细行、无页面横向溢出；403后旧数据清除。
- 浏览器运行时异常0；全部模型测试使用mock，实际付费模型调用0。

浏览器记录：`outputs/admin-usage-browser-results.json`，截图
`outputs/admin-usage-desktop.png`、`outputs/admin-usage-mobile.png`。

在真实数据库一致性副本上验证：14条科研物理调用有实际输入/输出usage，重复初始化不重复导入；
历史账号、首字、精确耗时保持未知，runtime schema/integrity检查通过。
记录：`outputs/admin-usage-shadow-verification.json`。

## 发布

7类任务表无活动任务后停止现有服务，完成全量备份
`backups/admin-usage-20261205T165916Z`，初始化附加账本并发布静态资源。
保留0011版本和原业务表，未执行解算程序。旧hash资源保留，index最后发布。
北京时间2026-12-06 00:59重启现有API/科研worker/隧道。

最终管理员看板及另外六个接口均200；实际index/JS/CSS哈希与构建匹配，公网GET200。
记录：`outputs/admin-usage-deployment.json`、`outputs/admin-usage-live-service-verification.json`。

## 数据解释

历史普通对话无usage时不能恢复真实token；看板从部署后的实际请求开始持续采集。
当前成功率表示物理请求完成，不代替业务引用校验。未知用量不补零，已知用量汇总有覆盖率提示。
非流式首字始终未知；取消/失败已经收到usage时照常保留。
模型费用、管理员价格表与业务校验结果账本不在此次已审核页面范围。
