#!/bin/zsh
# 编译并安装到 ~/Applications/主机安全纳管与CMDB.app
set -euo pipefail
root="${0:A:h:h}"
name="主机安全纳管与CMDB"
dest="$HOME/Applications/$name.app"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
command -v swiftc >/dev/null || { echo "缺少 swiftc，请先运行 xcode-select --install"; exit 1; }

echo "运行单元测试…"
(cd "$root" && python3 -B -m unittest discover -s tests -q)

app="$work/$name.app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
swiftc -O "$root/app/main.swift" -o "$app/Contents/MacOS/HostSecOps" -framework Cocoa -framework WebKit
cp "$root/app/Info.plist" "$app/Contents/Info.plist"
cp -R "$root/server" "$root/web" "$app/Contents/Resources/"
find "$app/Contents/Resources" -name __pycache__ -type d -prune -exec rm -rf {} +
codesign --force --sign - "$app"

mkdir -p "$HOME/Applications"
if [[ -d "$dest" ]]; then rm -rf "$dest"; fi   # 数据在 Application Support，不在 App 包内
mv "$app" "$dest"
echo "已安装：$dest"
