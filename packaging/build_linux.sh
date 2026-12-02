#!/usr/bin/env bash
# 构建 Linux 安装包：dist/nettally_<版本>_amd64.deb 和 dist/NetTally-<版本>-linux-x64.tar.gz
# 依赖：Python 3（带 tkinter）+ pyinstaller + psutil、dpkg-deb
set -euo pipefail
cd "$(dirname "$0")/.."

VERSION="${1:-$(python3 -c 'import re;print(re.search(r"__version__ = \"(.+?)\"", open("nettally.py").read()).group(1))')}"
VERSION="${VERSION#v}"

rm -rf build dist
mkdir -p build dist

pyinstaller --onefile --clean --noconfirm --name nettally \
  --hidden-import widget_tk --hidden-import psutil \
  --distpath dist --workpath build/pyi --specpath build nettally.py
./dist/nettally --version

PKG=build/deb
mkdir -p "$PKG/DEBIAN" "$PKG/usr/bin" "$PKG/usr/share/doc/nettally"
cp dist/nettally "$PKG/usr/bin/nettally"
cp README.md LICENSE "$PKG/usr/share/doc/nettally/"
cat > "$PKG/DEBIAN/control" <<EOF
Package: nettally
Version: ${VERSION}
Section: net
Priority: optional
Architecture: amd64
Maintainer: AAAxianyu <AAAxianyu@users.noreply.github.com>
Recommends: libnotify-bin
Homepage: https://github.com/AAAxianyu/nettally
Description: Daily network traffic tally with desktop widget
 NetTally counts how much data this computer sends and receives each day,
 warns when a daily limit is reached and shows a small always-on widget.
 Run "nettally install" after installing to enable autostart.
EOF
dpkg-deb --build --root-owner-group "$PKG" "dist/nettally_${VERSION}_amd64.deb"

tar -czf "dist/NetTally-${VERSION}-linux-x64.tar.gz" -C dist nettally
ls -la dist
