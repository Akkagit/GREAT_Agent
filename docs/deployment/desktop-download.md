# 官网和 Windows 安装包

默认构建包含两个入口。FastAPI 在 `/` 提供公开首页，在 `/?workspace=research` 和 `/?workspace=knowledge` 提供原有的工作区。正式站点保持 `web_auth_enabled = true`。匿名访问只额外开放首页、指定的官网静态文件、当前 EXE 和校验文件的 GET 与 HEAD 请求。账号、工作区资源、实验文件及原有业务接口沿用各自的鉴权规则。

## 更新下载版本

1. 将同一份已试装的 Windows x64 安装包和校验文件发布到 [GitHub Releases](https://github.com/Akkagit/GREAT-Assistant-Releases/releases)。标签为 `v版本号`，文件名为 `GREAT-Assistant-Setup-版本号-x64.exe`。预发布版也使用固定标签。
2. 在 `frontend/desktop-release.json` 中记录版本号、是否预发布、文件字节数和小写 SHA-256。首页、工作区下载弹窗和服务端校验清单由这份文件生成。
3. 将该 EXE 放入部署实例的 `data/releases/` 目录。目录已被 Git 忽略，安装包无需进入源码仓库。采用新文件名保留上一版，便于回滚。
4. 使用 `npm --prefix frontend run build` 生成完整构建。按现有部署流程同步后端与前端并重启 API。服务在启动时校验安装包。缺包、校验失败或文件被替换时，下载入口转向同版本的 GitHub 资产。

## 验收

- 未登录访问 `/` 应显示官网。进入科研分析或知识库后登录，应回到所选页面。未登录访问 `/api/v1/auth/me` 应返回 401。
- 使用首页主按钮下载 EXE，通过 `/downloads/SHA256SUMS.txt` 校验。文件由本站提供时支持范围请求。安装指南下方另有 GitHub 直链。
- 如果外层网关仍使用邀请试用的全站 Basic Auth，公网访问会先出现网关验证。核对实际网关配置，保留业务和账号的鉴权。
- 在需要保留现网构建的环境中，可使用 `npm --prefix frontend run build -- --outDir ../tmp/site-check/frontend/dist` 隔离构建。Vite 开发和预览服务使用 GitHub 下载。只需调试原本的本地实验界面时，使用 `npm --prefix frontend run dev -- --mode workbench`。
