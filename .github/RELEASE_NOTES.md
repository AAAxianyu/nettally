## 下载哪个文件

| 系统 | 安装包 | 便携版 |
| --- | --- | --- |
| macOS（Apple 芯片） | `NetTally-*-macos-arm64.pkg` | `NetTally-*-macos-arm64.tar.gz` |
| Windows 10/11（x64） | `NetTally-*-windows-x64-setup.exe` | `NetTally-*-windows-x64.zip` |
| Linux（x64，Debian/Ubuntu 系） | `nettally_*_amd64.deb` | `NetTally-*-linux-x64.tar.gz` |

- **macOS**：安装包没有 Apple 开发者签名，双击会被拦下。到「系统设置 → 隐私与安全性」里点「仍要打开」再装。装完会自动开始统计，并在右下角显示卡片。
- **Windows**：安装包没有代码签名，SmartScreen 提示时点「更多信息 → 仍要运行」。装完会自动开始统计并显示卡片，开机自启。
- **Linux**：`sudo dpkg -i nettally_*_amd64.deb` 之后，用普通用户运行 `nettally install`。

装好后在终端运行 `nettally status` 查看今日用量，`nettally set daily_limit_gb 30` 修改每日上限。完整说明见 [README](https://github.com/AAAxianyu/nettally#readme)。
