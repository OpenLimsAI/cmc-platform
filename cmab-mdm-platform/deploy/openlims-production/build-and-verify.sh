#!/usr/bin/env bash
# 在生产主机上从「已解包的 cmab-mdm-platform 源码目录」构建候选镜像，并在切换前强制自检统一登录链路。
# 用法：build-and-verify.sh <源码目录> <40位提交SHA>
# 自检失败时退出非零，禁止继续修改 compose.current.json。
set -euo pipefail

SRC="${1:?用法: build-and-verify.sh <cmab-mdm-platform 源码目录> <提交SHA>}"
REV="${2:?缺少提交 SHA}"
[[ "$REV" =~ ^[0-9a-f]{40}$ ]] || { echo "提交 SHA 必须为 40 位小写十六进制" >&2; exit 2; }
SHORT="${REV:0:12}"
HERE="$(cd "$(dirname "$0")" && pwd)"
BACKEND_BASE="${BACKEND_RUNTIME_BASE:-cmab-mdm:maibo-4777522-backend}"
WEB_BASE="${WEB_RUNTIME_BASE:-cmab-mdm-web:swiss-v2-b9edf15835a1}"
NETWORK="${MDM_INTEGRATION_NETWORK:-mdm-maibo-integration}"
ISSUER="${MDM_OIDC_INTERNAL_URL:-https://iam.openlims.ai}"
BACKEND_TAG="cmab-mdm:maibo-${SHORT}-backend"
WEB_TAG="cmab-mdm-web:maibo-${SHORT}"

docker build -f "$HERE/Dockerfile.backend" --build-arg RUNTIME_BASE="$BACKEND_BASE" \
  --build-arg SOURCE_REVISION="$REV" -t "$BACKEND_TAG" "$SRC/backend"
docker build -f "$HERE/Dockerfile.web" --build-arg RUNTIME_BASE="$WEB_BASE" \
  --build-arg SOURCE_REVISION="$REV" -t "$WEB_TAG" "$SRC/frontend"

echo "== 自检 1/2：候选后端在生产集成网络内可完成 OIDC discovery（TLS 信任 iam-proxy）"
docker run --rm --network "$NETWORK" --read-only --entrypoint python "$BACKEND_TAG" -c "
import json, sys, urllib.request
url = '${ISSUER}'.rstrip('/') + '/.well-known/openid-configuration'
doc = json.loads(urllib.request.urlopen(url, timeout=10).read())
assert doc.get('authorization_endpoint'), 'discovery 缺少 authorization_endpoint'
print('OIDC discovery OK:', doc['issuer'])
"

echo "== 自检 2/2：候选前端包含 /mdm/ 基址入口"
docker run --rm --entrypoint sh "$WEB_TAG" -c 'grep -q "/mdm/assets/" /usr/share/nginx/html/index.html && echo "web index OK"'

echo "候选镜像已通过自检："
docker image inspect "$BACKEND_TAG" "$WEB_TAG" --format '{{index .RepoTags 0}} {{.Id}}'
echo "切换后仍须核验：GET /mdm/api/v1/auth/oidc/login 返回 303 且 Location 指向 ${ISSUER}/login/oauth/authorize"
