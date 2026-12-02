#!/usr/bin/env bash
# 构建 macOS 安装包：dist/NetTally-<版本>-macos-<架构>.pkg 和同名 .tar.gz
# 依赖：Python 3 + pyinstaller、Xcode 命令行工具（swiftc、pkgbuild）
set -euo pipefail
cd "$(dirname "$0")/.."

VERSION="${1:-$(python3 -c 'import re;print(re.search(r"__version__ = \"(.+?)\"", open("nettally.py").read()).group(1))')}"
VERSION="${VERSION#v}"
ARCH="$(uname -m)"
NAME="NetTally-${VERSION}-macos-${ARCH}"

rm -rf build dist
mkdir -p build dist

pyinstaller --onefile --clean --noconfirm --name nettally \
  --exclude-module tkinter --exclude-module widget_tk \
  --distpath dist --workpath build/pyi --specpath build nettally.py
swiftc -O -target "${ARCH}-apple-macos12" -o dist/NetTallyWidget macos/NetTallyWidget.swift

./dist/nettally --version

# .pkg：程序装到 /usr/local/lib/nettally，命令链接到 /usr/local/bin/nettally，
# 装完后以当前登录用户身份执行 nettally install（开机自启 + 显示卡片）
ROOT=build/pkgroot
mkdir -p "$ROOT/usr/local/lib/nettally" "$ROOT/usr/local/bin" build/scripts
cp dist/nettally dist/NetTallyWidget "$ROOT/usr/local/lib/nettally/"
ln -sf ../lib/nettally/nettally "$ROOT/usr/local/bin/nettally"
cp packaging/macos/postinstall build/scripts/postinstall
chmod 755 build/scripts/postinstall
pkgbuild --root "$ROOT" --scripts build/scripts \
  --identifier io.github.aaaxianyu.nettally --version "$VERSION" \
  --install-location / "dist/${NAME}.pkg"

tar -czf "dist/${NAME}.tar.gz" -C dist nettally NetTallyWidget
ls -la dist
