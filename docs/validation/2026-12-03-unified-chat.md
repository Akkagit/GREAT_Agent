# 实验与文献对话界面改造验证

## 完成范围

- 实验首页以对话为主要内容，默认实验创建入口收在侧栏；删除装饰副标题、布局提示、恢复布局入口和重复说明。
- 普通对话和实验内对话支持直接新建、历史切换及首轮自动标题；实验内会话保留实验绑定，已有待审核提案需要先处理。
- 两个 Tab 的模型和分析深度改为发送左侧的小按钮；选择进入真实消息参数与运行预算。新建普通对话默认快速，历史未设置偏好保持旧预算。
- 首轮答案同时生成最多15字的标题，不额外调用模型；确定性执行确认使用“实验执行确认”。模型未给出有效标题时保留“新对话”。
- 知识库新建入口位于对话顶部，点击后聚焦输入；保留上传管理、检索范围、引用、公式和来源质量信息。
- 对话消息独立滚动，底部输入保持可见；窄屏按区域切换。
- 修复迟到历史列表覆盖新标题、初次加载时草稿丢失、缓存对话混合及重试创建后的草稿标识问题。恢复历史期间禁止发送，避免请求落到另一会话。

## 自动验证

- 前端全量运行：31文件、423项，420通过；3项失败来自移动端测试未暴露新隐藏的导航父容器，以及科研跨 Tab 测试缺少新增接口替身，已修正夹具。
- 对两个失败文件完整复验：112项通过，含新增2项实验会话恢复/创建回归；其余29文件的313项在全量运行中通过。日志：`outputs/unified-frontend-regression.log`、`outputs/unified-frontend-recheck.log`。
- 知识前端独立回归90项通过；移动新建入口后再验证新建重置/标题更新2项通过。日志：`outputs/knowledge-ui-regression.log`、`outputs/unified-knowledge-newchat.log`。
- 普通对话后端149项回归通过；补充新建快速默认、实验创建/提案标题、确定性执行标题后92项相关回归通过。日志：`outputs/workbench-controls-regression.log`、`outputs/workbench-title-default-tests.log`。
- 知识后端135项通过：预算上限、幂等身份、自动标题、来源权限、公式及流式回归。日志：`outputs/knowledge-backend-regression.log`。
- 前端构建、TypeScript及lint检查均通过。日志：`outputs/unified-build-final.log`、`outputs/unified-typecheck-final.log`、`outputs/unified-lint-final.log`。知识库新建入口移动后的最终构建亦通过（`outputs/unified-visual-build.log`）。构建保留已有大产物体积提示。
- 独立交叉代码审查及 `git diff --check` 已完成。

## 浏览器检查

以独立Chrome无头实例和合成API数据加载构建产物，无真实模型调用或用户数据写入。

- 1440×960、390×844：两个Tab均无页面横向/纵向溢出，长对话独立滚动，输入和发送位于可见区域。
- 模型/深度菜单可展开；手机材料/对话/证据切换正常。
- 测量：`outputs/unified-ui-metrics.json`；截图：`outputs/unified-{workbench,knowledge}-{desktop,mobile}-{chat,menu}.png`。

## 生效边界

前端已构建。未重启用户正在运行的服务；后端新接口、首轮命名及深度预算需要在重启服务后生效。未执行真实实验，未修改独立GREAT解算核心源码。
