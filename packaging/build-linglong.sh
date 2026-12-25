#!/usr/bin/env bash
# 在装了 linglong-builder 的 deepin 25 上打玲珑包：packaging/build-linglong.sh <输出目录>
# 用普通用户运行。产出 .layer 和 .uab 两种文件，架构跟当前机器一致。
set -euo pipefail
source_dir=$(realpath "$(dirname "$0")/..")
output=$(realpath "$1")
version=$(sed -n 's/^Version: //p' "$source_dir/packaging/deb/DEBIAN/control").0
yaml=packaging/linglong/linglong.yaml
grep -q "^  version: $version\$" "$source_dir/$yaml" || { echo "linglong.yaml 的版本和 control 不一致" >&2; exit 1; }
# 精简系统没有 /etc/localtime 时，导出 .uab 只报一句 bundle error。
[ -e /etc/localtime ] || { echo "缺少 /etc/localtime，请先装 tzdata 并设置时区" >&2; exit 1; }
work=$(mktemp -d)
# 玲珑的缓存目录里有不可读的子目录，要先改权限才删得掉。
trap 'chmod -R u+rwX "$work"; rm -rf "$work"' EXIT
cp -r "$source_dir/." "$work/"
cd "$work"
cp "$yaml" linglong.yaml
ll-builder build
ll-builder export --layer
ll-builder export
cp ./*.layer ./*.uab "$output/"
