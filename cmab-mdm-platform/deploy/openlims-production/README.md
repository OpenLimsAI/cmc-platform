# OpenLIMS 公网生产镜像构建（cmab-mdm-maibo）

适用于 `prometheus` 主机上 `cmab-mdm-maibo-backend-1` / `cmab-mdm-maibo-web-1`。

## 为什么不能直接用 `backend/Dockerfile`

生产后端经 `MDM_OIDC_INTERNAL_URL=https://iam.openlims.ai` 访问统一身份，该域名在容器网络内解析到 `iam-proxy`（内网 Caddy 签发证书）。生产运行时基础镜像额外信任了 `maibo-caddy-root` 根证书；通用 `backend/Dockerfile` 没有这一层。

2026-12-07 曾用通用 Dockerfile 构建 `0cf65b6` 并上线，后端 OIDC discovery 报 `CERTIFICATE_VERIFY_FAILED`，`/api/v1/auth/oidc/login` 返回 `50311`「统一登录未启用或配置不可用」，导致全员无法登录主数据管理。容器健康检查只探测 `/health`，所以没有发现。

## 规则

1. 生产镜像只能用本目录的 `Dockerfile.backend` / `Dockerfile.web`，基于已验证的运行时基础镜像只替换应用层。
2. 必须执行 `build-and-verify.sh <源码目录> <40 位 SHA>`，两项自检通过后才能修改 `compose.current.json`。
3. 切换后核验 `GET /mdm/api/v1/auth/oidc/login` 为 `303`，`Location` 指向 `https://iam.openlims.ai/login/oauth/authorize`；失败立即回滚到上一版镜像。
4. 保持 2 份 Compose 文件（`compose.consolidated.json` + `compose.current.json`），切换前备份 `compose.current.json`（`0600`）。
