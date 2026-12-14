# 科研对话界面改造验证

## 已实现
- 科研页移除布局说明和恢复默认布局入口，保留拖拽及移动端分栏切换。
- 清理材料说明、英文装饰标题及长空态文案；证据身份、质量信息、报告及材料快照功能保留。
- 新建对话直接输入问题，首次发送建立会话并提交，无标题或目标表单。
- 首轮模型回答同时生成 conversation_title，后端清洗并限制15字，随回答事务保存。不新增模型调用；无效/缺失标题保留“新对话”，不影响回答。旧会话明确标题及后续轮次不改名。
- 模型和深度菜单位于发送按钮左侧，展示当前值，发送时自动保存配置。
- 首次提交、配置保存期间切换对话继续完成提交；不同对话的草稿和材料相互隔离；首次提交错误及恢复请求身份保留。

## 自动验证
- `cd frontend; npm test -- --run`：31个文件、416项测试通过。日志：`outputs/research-ui-full-tests.log`。
- `cd frontend; npm run lint`：通过。
- `cd frontend; npm run build`：通过（包含TypeScript检查）。日志：`outputs/research-ui-build.log`。Vite仍报告产物体积提示，无构建错误。
- `$researchTests = @(rg --files backend/tests -g 'test_research_*.py'); ./.venv/Scripts/python.exe -m pytest @researchTests -q --tb=short`：129 passed, 1 skipped。后端实现代理执行，原始输出保留在该代理工具记录。
- `git diff --check`：通过。

## 视觉检查
通过独立本地Chrome无头实例加载构建产物，以合成API响应检查布局和交互，没有调用真实模型或修改用户的科研数据。

- 1440×960：新建对话、首轮完成后标题与历史列表、底部紧凑输入区。
- 390×844：无横向溢出；输入框底部776px，发送按钮底部814px；深度菜单可展开，移动端三栏入口保留。
- 截图：`outputs/research-ui-desktop-new.png`、`outputs/research-ui-desktop-chat.png`、`outputs/research-ui-mobile-chat.png`、`outputs/research-ui-mobile-menu.png`。
- 独立代码复核已完成，发现的异步提交与材料草稿覆盖问题已修复并加入回归测试。

## 交付边界
未重启用户正在运行的应用服务。前端已重新构建；已有后端进程需要加载新代码后，首轮自动命名才会生效。未对真实模型做付费在线调用。
