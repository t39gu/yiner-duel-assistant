#!/usr/bin/env bash
set -euo pipefail

# 银耳斗技小助手 一键发布脚本（管理员专用）
# 用法：
#   ./scripts/publish.sh init [v1.0.0]          # 首次建仓、推送代码、自动打包 Windows 版并上传首批数据包
#   ./scripts/publish.sh data [更新说明]         # 仅发布新的模型与对局数据包（日常训练完模型后用这个）
#   ./scripts/publish.sh app <vX.Y.Z> [说明]    # 改了代码后发布新版 Windows 客户端并附带最新数据包

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

REPO_NAME="yiner-duel-assistant"
GITHUB_OWNER="${GITHUB_OWNER:-t39gu}"
FULL_REPO="${GITHUB_OWNER}/${REPO_NAME}"

die() {
  echo "[错误] $*" >&2
  exit 1
}

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "未找到命令：$1，请先安装后再运行。"
}

check_gh_auth() {
  require_cmd git
  require_cmd gh
  gh auth status >/dev/null 2>&1 || die "GitHub CLI (gh) 尚未登录，请先运行：gh auth login"
}

find_latest_bundle() {
  local manifest="data/releases/manifest.json"
  if [ ! -f "$manifest" ]; then
    echo ""
    return 0
  fi
  local bundle_name
  bundle_name="$(python3 -c 'import json; d=json.load(open("data/releases/manifest.json", encoding="utf-8")); print(d.get("bundle_filename",""))' 2>/dev/null || true)"
  if [ -n "$bundle_name" ] && [ -f "data/releases/$bundle_name" ]; then
    echo "data/releases/$bundle_name"
  else
    echo ""
  fi
}

wait_for_win_build() {
  local tag="$1"
  echo "[等待] 已推送标签 ${tag}，正在等待 GitHub Actions 自动打包 Windows 绿色版（约 4~6 分钟）..."
  sleep 6
  local run_id
  run_id="$(gh run list --workflow="build-windows.yml" --limit 5 --json databaseId,headBranch,status \
    -q ".[] | select(.headBranch == \"${tag}\") | .databaseId" | head -n 1 || true)"
  if [ -z "$run_id" ]; then
    run_id="$(gh run list --workflow="build-windows.yml" --limit 1 --json databaseId -q '.[0].databaseId' || true)"
  fi
  if [ -n "$run_id" ]; then
    echo "[日志] 追踪构建任务 #${run_id} ..."
    gh run watch "$run_id" --exit-status
  else
    echo "[提示] 未自动定位到构建任务，请在网页查看：https://github.com/${FULL_REPO}/actions"
  fi
}

upload_bundle_to_tag() {
  local tag="$1"
  local bundle_path
  bundle_path="$(find_latest_bundle)"
  if [ -z "$bundle_path" ]; then
    echo "[跳过] 未在 data/releases/ 找到导出的更新包（manifest.json + bundle-*.zip），稍后可在网页后台导出后运行 ./scripts/publish.sh data"
    return 0
  fi
  echo "[上传] 正在上传数据包到 Release ${tag}：manifest.json + $(basename "$bundle_path")"
  gh release upload "$tag" "data/releases/manifest.json" "$bundle_path" --clobber
  echo "[完成] Release 地址：https://github.com/${FULL_REPO}/releases/tag/${tag}"
}

cmd_init() {
  local tag="${1:-v1.0.0}"
  check_gh_auth

  if [ ! -d ".git" ]; then
    echo "[1/4] 初始化 Git 仓库..."
    git init -b main
  fi

  git add .
  if ! git diff --cached --quiet; then
    git commit -m "init: yiner-duel-assistant ${tag}"
  else
    echo "[1/4] 工作区无新改动，跳过 commit。"
  fi

  if ! git remote get-url origin >/dev/null 2>&1; then
    echo "[2/4] 创建公开 GitHub 仓库 ${FULL_REPO} 并推送代码..."
    gh repo create "$REPO_NAME" --public --source=. --remote=origin --push
  else
    echo "[2/4] 推送代码到已有远程仓库..."
    git push -u origin main
  fi

  echo "[3/4] 打标签 ${tag} 触发 Windows 绿色版自动构建..."
  if git rev-parse "$tag" >/dev/null 2>&1; then
    echo "      标签 ${tag} 已存在，直接推送。"
  else
    git tag "$tag"
  fi
  git push origin "$tag"

  wait_for_win_build "$tag"

  echo "[4/4] 附带上传首批模型与战报数据包..."
  upload_bundle_to_tag "$tag"

  echo ""
  echo "=========================================="
  echo "  首次发布全部完成！"
  echo "  下载页：https://github.com/${FULL_REPO}/releases/latest"
  echo "=========================================="
}

cmd_data() {
  local notes="${1:-更新最新全服高分战报、热门阵容与推荐模型}"
  check_gh_auth

  local bundle_path
  bundle_path="$(find_latest_bundle)"
  [ -n "$bundle_path" ] || die "未找到数据包！请先在网页管理员后台「数据同步」点击「导出更新包」。"

  local version
  version="$(python3 -c 'import json; d=json.load(open("data/releases/manifest.json", encoding="utf-8")); print(d.get("version",""))')"
  [ -n "$version" ] || version="data-$(date +%Y%m%d-%H%M)"

  echo "[发布] 正在创建数据更新 Release：${version}"
  echo "       文件：manifest.json + $(basename "$bundle_path")"
  if gh release view "$version" >/dev/null 2>&1; then
    gh release upload "$version" "data/releases/manifest.json" "$bundle_path" --clobber
  else
    gh release create "$version" \
      "data/releases/manifest.json" \
      "$bundle_path" \
      --title "数据与模型更新 (${version})" \
      --notes "$notes"
  fi

  echo ""
  echo "=========================================="
  echo "  数据包已发布！所有玩家现在点击「检查更新」即可一键升级。"
  echo "  Release：https://github.com/${FULL_REPO}/releases/tag/${version}"
  echo "=========================================="
}

cmd_app() {
  local tag="${1:-}"
  local notes="${2:-银耳斗技小助手客户端更新 ${tag}}"
  [ -n "$tag" ] || die "请指定版本号，例如：./scripts/publish.sh app v1.0.1"
  [[ "$tag" == v* ]] || die "客户端版本号必须以 v 开头，例如 v1.0.1"
  check_gh_auth

  git add .
  if ! git diff --cached --quiet; then
    git commit -m "release: ${tag} - ${notes}"
  fi
  git push origin main

  if ! git rev-parse "$tag" >/dev/null 2>&1; then
    git tag "$tag"
  fi
  git push origin "$tag"

  wait_for_win_build "$tag"
  upload_bundle_to_tag "$tag"

  echo ""
  echo "=========================================="
  echo "  新版 Windows 客户端已发布！"
  echo "  下载页：https://github.com/${FULL_REPO}/releases/tag/${tag}"
  echo "=========================================="
}

case "${1:-}" in
  init)
    cmd_init "${2:-v1.0.0}"
    ;;
  data)
    cmd_data "${2:-}"
    ;;
  app)
    cmd_app "${2:-}" "${3:-}"
    ;;
  *)
    cat <<EOF
银耳斗技小助手 一键发布脚本

用法：
  ./scripts/publish.sh init [v1.0.0]         首次建仓、推送代码、自动打包 Windows 版并上传首批数据包
  ./scripts/publish.sh data [更新说明]        日常训练完新模型后，一键发布最新数据包（无需重打 exe）
  ./scripts/publish.sh app <vX.Y.Z> [说明]   修改代码后，推送并自动打包新版 Windows 客户端
EOF
    exit 1
    ;;
esac
