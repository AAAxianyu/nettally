# NetTally

**本机每日流量记账**。统计这台电脑每天收发了多少数据，快用完或超出每日上限时提醒你。屏幕右下角有一张常驻的小卡片，单击可以看到今天的流量都花在了哪里。

适合手机热点、按流量计费的网络、限量的云主机或代理线路这类场景，避免某一天不知不觉用掉太多。

支持 macOS、Windows、Linux。数据全部存在本机，程序本身不联网。

## 功能

- **每日计数**：每 60 秒读一次物理网卡的累计收发字节，按本地日期累加。重启、睡眠、跨天、网卡计数归零都能正确处理。默认不统计回环、VPN 隧道和虚拟网卡，避免同一份流量被重复计算。
- **分级提醒**：用到上限的 50%、80% 时弹系统通知；到 100% 再弹一个警告框；超出以后每多用 1 GB 再提醒一次。比例都可以改。
- **超限动作**：可以配置一条命令，第一次超限时自动执行，比如关掉 Wi-Fi。
- **桌面卡片**：常驻在屏幕右下角，显示今日用量、进度条、上传下载量和当前速率。
  - 拖动卡片可以移动位置，拖动左上角的斜纹可以缩放。
  - 右键可以切换置顶，或者把卡片放回右下角。
- **明细面板**：单击卡片打开。
  - macOS：今天各应用的用量排行，以及现在正在用流量的应用和它们的实时速率，每秒刷新。
  - Windows / Linux：各网卡的实时速率、今天按小时的用量、近 7 天的记录。
- **命令行**：`nettally status` 显示今日用量、按小时分布、应用排行和近 7 天的历史。

## 安装

到 [Releases](https://github.com/AAAxianyu/nettally/releases) 下载对应系统的安装包。

### macOS（Apple 芯片）

1. 下载 `NetTally-*-macos-arm64.pkg`，双击安装。
2. 安装包没有 Apple 开发者签名，第一次打开会被系统拦下。到「系统设置 → 隐私与安全性」里点「仍要打开」再装。
3. 装完会自动开始统计，右下角会出现卡片，之后每次登录自动运行。命令装在 `/usr/local/bin/nettally`。

### Windows 10 / 11（x64）

1. 下载 `NetTally-*-windows-x64-setup.exe` 运行，不需要管理员权限。
2. 安装包没有代码签名，SmartScreen 提示时点「更多信息 → 仍要运行」。
3. 装完会自动开始统计并显示卡片，开机自启。安装目录会加进 PATH，重新打开终端就能用 `nettally` 命令。

不想安装的话，也可以下载 `*.zip` 便携版，解压后运行 `nettally.exe install`。

### Linux（x64）

```bash
sudo dpkg -i nettally_*_amd64.deb
nettally install
```

- 其他发行版可以下载 `*.tar.gz`，把里面的 `nettally` 放进 PATH，再运行 `nettally install`。
- `install` 要用普通用户身份运行，不要加 sudo。
- 系统支持 `systemd --user` 时，后台采样用它来跑；不支持时改用桌面自启动。
- 有图形界面时会同时启用桌面卡片。
- 想收到系统通知，需要装 `libnotify-bin`（提供 `notify-send` 命令）。

### 从源码运行

需要 Python 3.9 或更高版本。Windows 和 Linux 另外需要 `pip install psutil`；macOS 只用系统自带的命令，不需要额外依赖。macOS 的桌面卡片用 Swift 编写，安装时会用 Xcode 命令行工具现场编译。

```bash
git clone https://github.com/AAAxianyu/nettally.git
cd nettally
python3 nettally.py install
```

## 使用

| 命令 | 作用 |
| --- | --- |
| `nettally install [秒]` | 安装后台采样（默认每 60 秒一次）和桌面卡片，开机自启 |
| `nettally status` | 今日用量、按小时分布、应用排行、近 7 天 |
| `nettally set daily_limit_gb 30` | 修改配置，立即生效，不用重启 |
| `nettally config` | 查看全部配置 |
| `nettally detail` | 打开明细面板（等同单击卡片） |
| `nettally widget` | 重新显示桌面卡片（退出卡片之后用） |
| `nettally reset` | 把今天的流量清零，从现在重新累计（会先备份 `state.json`，昨天及之前的记录不变） |
| `nettally stop` | 停止后台采样和卡片，下次登录仍会自动运行 |
| `nettally uninstall` | 卸载后台采样和卡片，历史数据保留 |

`status` 的输出示例：

```
今天 2026-12-01  （计入网卡：en0）
  下载 1.21 GB   上传 300.90 MB
  计入用量 1.51 GB / 30 GB  [#.............................] 5.0%
  最近 60 秒平均速率 209.50 KB/s

按小时（收+发）：
  18:00   703.41 KB  #
  19:00     1.51 GB  #########################

近 7 天：
  2026-11-30     4.90 GB
  2026-12-01     1.51 GB
```

### 桌面卡片

| 操作 | 效果 |
| --- | --- |
| 单击 | 打开或关闭明细面板 |
| 拖动 | 移动卡片，位置会记住 |
| 拖动左上角斜纹 | 放大或缩小，右下角固定不动 |
| 右键 | 查看明细、置顶显示、放回右下角、恢复默认大小、退出卡片 |

「置顶显示」默认开着，卡片浮在所有窗口上面。关掉以后，在 macOS 上卡片会留在桌面图标那一层，像桌面小组件一样被窗口挡住。

## 配置项

用 `nettally set <配置项> <值>` 修改。

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| `daily_limit_gb` | `10` | 每日上限，单位 GB（按 1000³ 字节计） |
| `warn_at` | `0.5,0.8,1.0` | 用到上限的这些比例时提醒 |
| `count` | `both` | `both` 收发都算，`rx` 只算下载，`tx` 只算上传 |
| `over_limit_repeat_gb` | `1` | 超限后每多用多少 GB 再提醒一次，`0` 表示不再提醒 |
| `on_limit_cmd` | 空 | 第一次超限时执行的命令，例子见下面 |
| `interface_include` | 按平台 | 计入哪些网卡（正则）。macOS 默认 `^en\d+$` |
| `interface_exclude` | 回环、VPN、虚拟网卡 | 排除哪些网卡（正则） |
| `track_processes` | `true` | 按应用统计（仅 macOS） |
| `keep_days` | `400` | 每日历史保留的天数 |

超限时自动断网的例子：

```bash
# macOS：关掉 Wi-Fi
nettally set on_limit_cmd "networksetup -setairportpower en0 off"
# Linux：关掉无线
nettally set on_limit_cmd "nmcli radio wifi off"
# Windows：禁用 WLAN（需要管理员权限的终端）
nettally set on_limit_cmd "netsh interface set interface WLAN disable"
```

## 各平台的差异

| | macOS | Windows | Linux |
| --- | --- | --- | --- |
| 网卡计数 | `netstat -ib`（64 位） | psutil | psutil（`/proc/net/dev`） |
| 按应用统计 | ✅ 基于 `nettop`，按 `.app` 归并 | — | — |
| 实时速率 | 按应用 | 按网卡 | 按网卡 |
| 系统通知 | 通知中心 + 警告框 | 托盘气泡 + 消息框 | `notify-send`，有 zenity / kdialog 时也弹警告框 |
| 开机自启 | LaunchAgent | 注册表 `HKCU\…\Run` | `systemd --user` 或 XDG autostart |
| 桌面卡片 | 原生 Swift（毛玻璃，圆角） | tkinter（Windows 11 有圆角） | tkinter |

Windows 和 Linux 上，没有找到不需要管理员权限、又能按进程统计流量的接口，所以那两个平台的明细面板显示的是各网卡的实时速率和按小时的用量。

## 数据存放位置

| 系统 | 目录 |
| --- | --- |
| macOS / Linux | `~/.nettally/` |
| Windows | `%LOCALAPPDATA%\NetTally\` |

目录里各文件的用途：

- `config.json`：配置
- `state.json`：当天的计数状态
- `daily.csv`：每日历史，可以直接用表格软件打开
- `nettally.log`：提醒记录和错误日志

设置环境变量 `NETTALLY_DIR` 可以改用其他目录。

## 卸载

```bash
nettally uninstall
```

运行之后再删掉程序本身：

- macOS：`sudo rm -rf /usr/local/lib/nettally /usr/local/bin/nettally`
- Windows：在「设置 → 应用」里卸载 NetTally（会自动执行 uninstall）
- Linux：`sudo apt remove nettally`

历史数据不会自动删除，不需要的话手动删掉上面的数据目录。

## 统计口径

- 用量是网卡层面的字节数，包含 TCP/IP 头部，和运营商的计费口径接近，但不会完全一致。
- macOS 的应用排行来自后台常驻的 `nettop` 连续采样，只作参考。每次请求都新建、用完就关的短连接也会计入对应进程。网卡总量减去各应用合计的部分单独列为「未归属」一行（系统进程、采样间隙里已退出的进程等），超额提醒的「今日大户」里也会显示它。VPN 客户端进程的流量，可能会和它转发的应用流量重复计算，这时「未归属」会偏小。
- 电脑睡眠期间的流量，会在唤醒后的第一次采样里计入。

## 从源码构建安装包

推送 `v*` 标签后，GitHub Actions（`.github/workflows/release.yml`）会自动构建三个平台的安装包并发布 Release。在本地构建：

```bash
pip install pyinstaller psutil
bash packaging/build_macos.sh      # macOS：.pkg + .tar.gz
bash packaging/build_linux.sh      # Linux：.deb + .tar.gz
pwsh packaging/build_windows.ps1   # Windows：setup.exe + .zip（需要 Inno Setup 6）
```

## License

[MIT](LICENSE)
