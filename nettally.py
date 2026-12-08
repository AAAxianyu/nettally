#!/usr/bin/env python3
"""NetTally —— 本机每日流量记账（macOS / Windows / Linux）

每分钟读一次物理网卡的累计收发字节数，按本地日期累加当天用量；
到达设定比例时弹系统通知，超过每日上限时弹警告框，还可以执行一条自定义命令。
屏幕右下角有一张常驻小卡片显示今日用量，单击打开明细面板。

用法：
  nettally install [秒]          安装后台采样（默认每 60 秒）和桌面卡片，开机自启
  nettally status                查看今天用量、按小时分布、应用排行、近 7 天
  nettally set daily_limit_gb 20 修改配置（config 查看全部配置项）
  nettally config                查看当前配置
  nettally widget                显示桌面卡片（退出卡片后用）
  nettally detail                打开"今日流量明细"面板（等同单击卡片）
  nettally stop                  停止后台采样和卡片（保留开机自启，下次登录照常运行）
  nettally uninstall             卸载后台任务和卡片（数据保留）
  nettally sample                手动采样一次
  nettally reset                 把今天的流量清零，从现在重新累计（先备份 state.json）
  nettally daemon [秒]           前台运行采样循环（开机自启调用的就是它）
  nettally --version             显示版本
"""
import csv
import json
import os
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime

__version__ = "0.1.0"
APP = "NetTally"

IS_MAC = sys.platform == "darwin"
IS_WIN = os.name == "nt"
IS_LINUX = sys.platform.startswith("linux")
FROZEN = getattr(sys, "frozen", False)  # PyInstaller 打包后的可执行文件

if IS_WIN:
    import msvcrt
else:
    import fcntl


def _default_data_dir():
    if os.environ.get("NETTALLY_DIR"):
        return os.path.expanduser(os.environ["NETTALLY_DIR"])
    if IS_WIN:
        return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), APP)
    return os.path.expanduser("~/.nettally")


DATA_DIR = _default_data_dir()
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
STATE_PATH = os.path.join(DATA_DIR, "state.json")
HISTORY_PATH = os.path.join(DATA_DIR, "daily.csv")
LOG_PATH = os.path.join(DATA_DIR, "nettally.log")
LOCK_PATH = os.path.join(DATA_DIR, ".lock")
DETAIL_FLAG = os.path.join(DATA_DIR, "show_detail")   # Windows/Linux 卡片轮询它来打开明细面板

# macOS launchd
LABEL = "io.github.aaaxianyu.nettally"
WIDGET_LABEL = LABEL + ".widget"
PLIST_PATH = os.path.expanduser(f"~/Library/LaunchAgents/{LABEL}.plist")
WIDGET_PLIST = os.path.expanduser(f"~/Library/LaunchAgents/{WIDGET_LABEL}.plist")
MAC_WIDGET_NAME = "NetTallyWidget"

# 各平台默认计入的网卡：只算物理网卡，避免 VPN 隧道、虚拟网卡与回环重复计数
if IS_MAC:
    DEFAULT_INCLUDE = r"^en\d+$"
elif IS_LINUX:
    DEFAULT_INCLUDE = r"^(en|eth|wl|ww|usb)"
else:
    DEFAULT_INCLUDE = r".*"
DEFAULT_EXCLUDE = (r"(?i)loopback|^lo\d*$|vethernet|virtual|vmware|vbox|hyper-v|docker|^veth|^br-|^virbr"
                   r"|tailscale|wireguard|zerotier|^utun|^tun|^tap|tap-windows|bluetooth|isatap|teredo|\*")

DEFAULT_CONFIG = {
    "daily_limit_gb": 10,              # 每日上限（GB，按 1000^3 计）
    "warn_at": [0.5, 0.8, 1.0],        # 到达上限的这些比例时提醒
    "count": "both",                   # both=收+发，rx=只算下载，tx=只算上传
    "interface_include": DEFAULT_INCLUDE,  # 计入哪些网卡（正则）
    "interface_exclude": DEFAULT_EXCLUDE,  # 排除哪些网卡（正则）
    "over_limit_repeat_gb": 1,         # 超限后每多用这么多 GB 再提醒一次（0 = 不再提醒）
    "on_limit_cmd": "",                # 首次超限时执行的命令
    "track_processes": True,           # 按应用统计（目前仅 macOS，基于 nettop）
    "keep_days": 400,                  # daily.csv 保留天数
}

GB = 1000 ** 3


# ---------- 工具函数 ----------

def human(n):
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1000 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1000


def log(msg):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")
    except OSError:
        pass


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return default


def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    saved = load_json(CONFIG_PATH, {})
    if "interface_regex" in saved and "interface_include" not in saved:  # 兼容早期配置
        saved["interface_include"] = saved.pop("interface_regex")
    cfg.update(saved)
    return cfg


def pick(rx, tx, mode):
    return rx if mode == "rx" else tx if mode == "tx" else rx + tx


class FileLock:
    """跨平台文件锁。blocking=False 时拿不到锁抛 OSError（用于单实例）。"""

    def __init__(self, path, blocking=True):
        self.path, self.blocking, self.f = path, blocking, None

    def __enter__(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.f = open(self.path, "a+")
        if IS_WIN:
            self.f.seek(0)
            mode = msvcrt.LK_NBLCK
            while True:
                try:
                    msvcrt.locking(self.f.fileno(), mode, 1)
                    break
                except OSError:
                    if not self.blocking:
                        self.f.close()
                        raise
                    time.sleep(0.2)
        else:
            flags = fcntl.LOCK_EX | (0 if self.blocking else fcntl.LOCK_NB)
            try:
                fcntl.flock(self.f, flags)
            except OSError:
                self.f.close()
                raise
        return self

    def __exit__(self, *exc):
        try:
            if IS_WIN:
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(self.f, fcntl.LOCK_UN)
        finally:
            self.f.close()


def app_dir():
    """可执行文件（打包后）或脚本所在目录。"""
    if FROZEN:
        return os.path.dirname(os.path.realpath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def self_cmd(windowed=False):
    """用来在后台重新启动自己的命令行前缀。"""
    if FROZEN:
        exe = sys.executable
        if IS_WIN and windowed:  # Windows 上后台进程用无控制台版本，避免弹黑框
            w = os.path.join(app_dir(), "nettallyw.exe")
            if os.path.exists(w):
                exe = w
        return [exe]
    py = sys.executable
    if IS_WIN and windowed:
        w = os.path.join(os.path.dirname(py), "pythonw.exe")
        if os.path.exists(w):
            py = w
    return [py, os.path.abspath(__file__)]


def spawn_detached(args):
    kw = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "stdin": subprocess.DEVNULL}
    if IS_WIN:
        kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED | NEW_GROUP | NO_WINDOW
    else:
        kw["start_new_session"] = True
    return subprocess.Popen(args, **kw)


def pid_path(name):
    return os.path.join(DATA_DIR, f"{name}.pid")


def write_pid(name):
    with open(pid_path(name), "w") as f:
        f.write(str(os.getpid()))


def kill_pid(name):
    try:
        pid = int(open(pid_path(name)).read().strip())
    except (OSError, ValueError):
        return
    try:
        if IS_WIN:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
        else:
            os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    try:
        os.remove(pid_path(name))
    except OSError:
        pass


# ---------- 系统通知 ----------

def _as_quote(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _powershell(script):
    import base64
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    spawn_detached(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-EncodedCommand", enc])


def notify(title, msg, alert=False):
    try:
        if IS_MAC:
            subprocess.run(["osascript", "-e",
                            f"display notification {_as_quote(msg)} with title {_as_quote(title)} "
                            f"sound name \"Glass\""], timeout=10, capture_output=True)
            if alert:  # 警告框会阻塞到点掉为止，放到独立进程
                spawn_detached(["osascript", "-e",
                                f"display alert {_as_quote(title)} message {_as_quote(msg)} as critical"])
        elif IS_WIN:
            t, m = title.replace("'", "''"), msg.replace("'", "''")
            _powershell(
                "Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing;"
                "$n=New-Object System.Windows.Forms.NotifyIcon;"
                "$n.Icon=[System.Drawing.SystemIcons]::Warning;$n.Visible=$true;"
                f"$n.ShowBalloonTip(10000,'{t}','{m}','Warning');Start-Sleep -Seconds 12;$n.Dispose()")
            if alert:
                _powershell("Add-Type -AssemblyName System.Windows.Forms;"
                            f"[System.Windows.Forms.MessageBox]::Show('{m}','{t}','OK','Warning')|Out-Null")
        else:
            if shutil.which("notify-send"):
                args = ["notify-send", "-a", APP] + (["-u", "critical"] if alert else []) + [title, msg]
                subprocess.run(args, timeout=10, capture_output=True)
            if alert:
                if shutil.which("zenity"):
                    spawn_detached(["zenity", "--warning", "--title", title, "--text", msg])
                elif shutil.which("kdialog"):
                    spawn_detached(["kdialog", "--title", title, "--sorry", msg])
    except Exception as e:  # 通知失败不影响计数
        log(f"通知失败: {e!r}")


# ---------- 读取计数 ----------

def boot_time():
    if IS_MAC:
        out = subprocess.run(["sysctl", "-n", "kern.boottime"], capture_output=True, text=True).stdout
        m = re.search(r"sec = (\d+)", out)
        return int(m.group(1)) if m else 0
    import psutil
    return int(psutil.boot_time())


def iface_filter(cfg):
    inc = re.compile(cfg.get("interface_include") or ".*")
    exc_s = cfg.get("interface_exclude") or ""
    exc = re.compile(exc_s) if exc_s else None
    return lambda name: bool(inc.search(name)) and not (exc and exc.search(name))


def read_interfaces(cfg):
    """返回 {网卡: [累计收字节, 累计发字节]}。"""
    ok = iface_filter(cfg)
    result = {}
    if IS_MAC:
        # macOS 用 netstat：64 位计数，不会像部分 psutil 版本那样 4GB 回绕
        out = subprocess.run(["netstat", "-ib"], capture_output=True, text=True, timeout=10).stdout
        for line in out.splitlines()[1:]:
            f = line.split()
            if len(f) < 10 or not f[2].startswith("<Link#"):
                continue
            name = f[0].rstrip("*")
            if not ok(name):
                continue
            try:  # 从右往左取，避免 Address 列为空时错位：... Ibytes Opkts Oerrs Obytes Coll
                result[name] = [int(f[-5]), int(f[-2])]
            except ValueError:
                continue
        return result
    import psutil
    for name, c in psutil.net_io_counters(pernic=True).items():
        if ok(name):
            result[name] = [int(c.bytes_recv), int(c.bytes_sent)]
    return result


# --- 按应用统计（macOS，nettop） ---

_libproc = None
_app_cache = {}


def path_to_app(path):
    if "WebKit.framework" in path and "Networking" in path:
        return "Safari / WebKit 网络服务"
    m = re.search(r"/([^/]+)\.app/", path + "/")
    return m.group(1) if m else os.path.basename(path)


def app_name(pid, fallback):
    """按可执行文件路径归并到应用：取最外层 .app 的名字，否则取文件名。"""
    global _libproc
    if pid in _app_cache:
        return _app_cache[pid]
    path = ""
    try:
        import ctypes
        if _libproc is None:
            _libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
        buf = ctypes.create_string_buffer(4096)
        if _libproc.proc_pidpath(int(pid), buf, 4096) > 0:
            path = buf.value.decode("utf-8", "replace")
    except Exception:
        pass
    name = path_to_app(path) if path else fallback
    _app_cache[pid] = name
    return name


class NettopStream:
    """常驻一个 nettop 连续采样，按进程累计收发字节。

    `nettop -L 1` 单次快照只算进程当前还开着的连接：每次请求都新建、用完就关的
    短连接程序，读数会随连接关闭变小，这部分流量就统计不到。连续模式（-L 0）下
    nettop 会把采样期间关闭的连接也累加进进程总数，所以改为常驻读取。
    每个 nettop 实例的第一段输出只当基线（里面是启动前就有的连接的历史累计）。
    """

    INTERVAL = 5            # nettop 采样间隔（秒）
    RESTART_SECS = 3600     # 定期重启，防止 nettop 记着的已关闭连接越积越多

    def __init__(self):
        self.lock = threading.Lock()
        self.pending = {}   # {"进程名.pid": [收, 发]}，上次 take() 之后新增的量
        self.proc = None
        self.started = 0
        self.last_take = 0

    def _start(self):
        # 输出接到伪终端上：接管道时 nettop 会攒满缓冲区才写，要等很久才读得到
        import pty
        master, slave = pty.openpty()
        try:
            self.proc = subprocess.Popen(
                ["nettop", "-P", "-L", "0", "-s", str(self.INTERVAL), "-n", "-x", "-t", "external",
                 "-J", "bytes_in,bytes_out"],
                stdin=subprocess.DEVNULL, stdout=slave, stderr=subprocess.DEVNULL)
        except Exception as e:
            log(f"启动 nettop 失败: {e!r}")
            os.close(master)
            self.proc = None
            return
        finally:
            os.close(slave)
        self.started = time.time()
        out = os.fdopen(master, "r", encoding="utf-8", errors="replace", newline="")
        threading.Thread(target=self._read, args=(out,), daemon=True).start()

    def _stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None

    def _read(self, out):
        last, block, blocks = {}, {}, 0
        try:
            for line in out:  # nettop 退出后伪终端读到 EIO，循环随之结束
                line = line.rstrip("\r\n")
                if line.startswith(","):  # 表头：上一段采样结束
                    if block:
                        self._commit(last, block, baseline=blocks == 0)
                        blocks += 1
                    block = {}
                    continue
                f = line.split(",")
                if len(f) < 3 or not f[0]:
                    continue
                try:
                    block[f[0]] = [int(f[1]), int(f[2])]
                except ValueError:
                    continue
        except OSError:
            pass
        finally:
            out.close()

    def _commit(self, last, block, baseline):
        with self.lock:
            for key, (pin, pout) in block.items():
                p = last.get(key)
                if not baseline:
                    # 首次出现的进程：nettop 启动时它还没有连接，累计量全是之后产生的
                    din, dout = (pin, pout) if p is None else (max(0, pin - p[0]), max(0, pout - p[1]))
                    if din or dout:
                        acc = self.pending.setdefault(key, [0, 0])
                        acc[0] += din
                        acc[1] += dout
                last[key] = [pin, pout]

    def take(self):
        """返回 (上次调用的时间, 之后各进程新增的 {"进程名.pid": [收, 发]})，并清空。"""
        if self.proc is None or self.proc.poll() is not None or time.time() - self.started > self.RESTART_SECS:
            self._stop()
            self._start()
        with self.lock:
            out, self.pending = self.pending, {}
        since, self.last_take = self.last_take, time.time()
        return since, out


UNATTRIBUTED = "未归属（系统/已退出进程等）"  # 卡片里也用这个名字


def update_apps(state, stream):
    since, deltas = stream.take()
    if state.get("reset_at", 0) > since:  # 这段增量里有 reset 之前的流量，整段丢掉
        return
    for key, (din, dout) in deltas.items():
        name, pid = key.rsplit(".", 1)
        acc = state["apps_today"].setdefault(app_name(pid, name), [0, 0])
        acc[0] += din
        acc[1] += dout


def unattributed(state):
    """网卡总量减去已归到各应用的部分（收、发分别算，不小于 0）。

    VPN 客户端会和它转发的应用重复计数，这时应用合计可能超过网卡总量，这里只会偏小。
    """
    apps = state.get("apps_today", {}).values()
    rx = state["today"]["rx"] - sum(v[0] for v in apps)
    tx = state["today"]["tx"] - sum(v[1] for v in apps)
    return [max(0, rx), max(0, tx)]


# ---------- 历史记录 ----------

def write_history(date, today, keep_days):
    rows = {}
    if os.path.exists(HISTORY_PATH):
        with open(HISTORY_PATH, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                rows[r["date"]] = r
    rows[date] = {"date": date, "rx_bytes": today["rx"], "tx_bytes": today["tx"],
                  "total_bytes": today["rx"] + today["tx"]}
    dates = sorted(rows)[-int(keep_days):]
    with open(HISTORY_PATH + ".tmp", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["date", "rx_bytes", "tx_bytes", "total_bytes"])
        w.writeheader()
        for d in dates:
            w.writerow(rows[d])
    os.replace(HISTORY_PATH + ".tmp", HISTORY_PATH)


def read_history(n=7):
    if not os.path.exists(HISTORY_PATH):
        return []
    with open(HISTORY_PATH, encoding="utf-8") as f:
        return list(csv.DictReader(f))[-n:]


def new_day(date):
    return {"date": date, "today": {"rx": 0, "tx": 0}, "hours": {}, "apps_today": {},
            "alerts_sent": [], "over_reminded_gb": 0, "limit_cmd_done": False}


# ---------- 采样 ----------

def sample(cfg, stream=None):
    os.makedirs(DATA_DIR, exist_ok=True)
    with FileLock(LOCK_PATH):
        return _sample(cfg, stream)


def _sample(cfg, stream=None):
    now = datetime.now()
    date = now.strftime("%Y-%m-%d")
    boot = boot_time()
    ifaces = read_interfaces(cfg)
    state = load_json(STATE_PATH, None)
    first_run = state is None
    if first_run:
        state = new_day(date)
        state.update({"boot": boot, "ifaces": ifaces, "last_ts": time.time()})
    state.setdefault("apps_today", state.pop("procs_today", {}))
    state.pop("procs_prev", None)  # 旧版快照基线，已不用

    # 跨天：把昨天写进历史，今天清零
    if state["date"] != date:
        write_history(state["date"], state["today"], cfg["keep_days"])
        keep = {k: state[k] for k in ("boot", "ifaces", "last_ts") if k in state}
        state = new_day(date)
        state.update(keep)

    # 网卡增量
    d_rx = d_tx = 0
    rebooted = state.get("boot") != boot and abs(state.get("boot", 0) - boot) > 2
    if not first_run:
        for name, (rx, tx) in ifaces.items():
            prev = state["ifaces"].get(name)
            # 新网卡 / 重启 / 计数器归零：本次读数即为归零后的全部增量
            if prev is None or rebooted or rx < prev[0] or tx < prev[1]:
                prev = [0, 0]
            d_rx += rx - prev[0]
            d_tx += tx - prev[1]
    state["ifaces"] = ifaces
    state["boot"] = boot
    state["today"]["rx"] += d_rx
    state["today"]["tx"] += d_tx
    hour = f"{now.hour:02d}"
    state["hours"][hour] = state["hours"].get(hour, 0) + d_rx + d_tx
    ts = time.time()
    state["last_rate"] = {"bytes": d_rx + d_tx, "secs": ts - state.get("last_ts", ts)}
    state["last_ts"] = ts

    # 只有后台常驻采样带着 nettop 流；status 等临时采样不动应用统计，
    # 它们记下的网卡增量会先算进"未归属"，等后台把这段时间的进程增量补上
    if IS_MAC and cfg.get("track_processes") and stream is not None:
        update_apps(state, stream)
    if state.get("apps_today"):
        state["unattributed"] = unattributed(state)
    else:
        state.pop("unattributed", None)

    check_limits(cfg, state)
    save_json(STATE_PATH, state)
    write_history(date, state["today"], cfg["keep_days"])
    return state


def top_apps(state, mode, n=3):
    items = [(name, pick(v[0], v[1], mode)) for name, v in state.get("apps_today", {}).items()]
    if state.get("unattributed"):
        items.append((UNATTRIBUTED, pick(*state["unattributed"], mode)))
    items.sort(key=lambda x: -x[1])
    return [x for x in items[:n] if x[1] > 0]


def check_limits(cfg, state):
    limit = cfg["daily_limit_gb"] * GB
    if limit <= 0:
        return
    used = pick(state["today"]["rx"], state["today"]["tx"], cfg["count"])
    ratio = used / limit
    tops = "、".join(f"{n} {human(b)}" for n, b in top_apps(state, cfg["count"]))
    tail = f"\n今日大户：{tops}" if tops else ""

    crossed = [w for w in sorted(cfg["warn_at"]) if ratio >= w and w not in state["alerts_sent"]]
    if crossed:
        w = crossed[-1]
        state["alerts_sent"].extend(crossed)
        over = w >= 1.0
        title = "今日流量已超上限" if over else f"今日流量已用 {w:.0%}"
        msg = f"已用 {human(used)} / 上限 {cfg['daily_limit_gb']} GB{tail}"
        notify(title, msg, alert=over)
        log(f"提醒: {title} {msg.replace(chr(10), ' ')}")

    if ratio >= 1.0:
        if cfg.get("on_limit_cmd") and not state.get("limit_cmd_done"):
            state["limit_cmd_done"] = True
            log(f"执行超限命令: {cfg['on_limit_cmd']}")
            kw = {"creationflags": 0x08000000} if IS_WIN else {"start_new_session": True}
            subprocess.Popen(cfg["on_limit_cmd"], shell=True, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, **kw)
        step = cfg.get("over_limit_repeat_gb") or 0
        if step > 0:
            extra_gb = int((used - limit) // (step * GB)) * step
            if extra_gb > state.get("over_reminded_gb", 0):
                state["over_reminded_gb"] = extra_gb
                msg = f"已超出上限 {human(used - limit)}，今日共 {human(used)}{tail}"
                notify("流量仍在超额消耗", msg)
                log(f"超额提醒: {msg.replace(chr(10), ' ')}")


def cmd_reset(cfg):
    """把今天的计数清零：先备份 state.json，网卡基线取当前读数，之后从零开始累计。"""
    with FileLock(LOCK_PATH):
        state = load_json(STATE_PATH, None)
        if state is None:
            print("还没有任何记录，无需清零。")
            return
        backup = f"{STATE_PATH}.bak-{datetime.now():%Y%m%d-%H%M%S}"
        shutil.copy2(STATE_PATH, backup)
        date = datetime.now().strftime("%Y-%m-%d")
        if state.get("date") != date:  # 跨天后还没采样过：先把那天写进历史
            write_history(state["date"], state["today"], cfg["keep_days"])
        now = time.time()
        # 网卡基线换成此刻的读数，否则上次采样到现在的流量会被算进清零后的今天
        state = new_day(date)
        state.update({"boot": boot_time(), "ifaces": read_interfaces(cfg), "last_ts": now,
                      "reset_at": now})
        save_json(STATE_PATH, state)
        write_history(date, state["today"], cfg["keep_days"])
    log(f"今日计数已清零（备份 {backup}）")
    print(f"已把 {date} 的流量清零，从现在开始重新累计（原记录备份在 {backup}）。")


def run_daemon(interval):
    try:
        lock = FileLock(os.path.join(DATA_DIR, "daemon.lock"), blocking=False).__enter__()
    except OSError:
        log("已有后台采样在运行，本实例退出")
        return
    write_pid("daemon")
    log(f"后台采样启动（v{__version__}），间隔 {interval} 秒")
    stream = NettopStream() if IS_MAC else None
    try:
        while True:
            try:
                cfg = load_config()  # 每轮重读配置，改配置不用重启
                sample(cfg, stream if cfg.get("track_processes") else None)
            except Exception as e:
                log(f"采样出错: {e!r}")
            time.sleep(interval)
    finally:
        lock.__exit__(None, None, None)


# ---------- 命令 ----------

def cmd_status(cfg):
    state = load_json(STATE_PATH, None)
    if not state or time.time() - state.get("last_ts", 0) > 15:  # 后台刚采过就不重复采
        state = sample(cfg)
    mode = cfg["count"]
    rx, tx = state["today"]["rx"], state["today"]["tx"]
    used = pick(rx, tx, mode)
    limit = cfg["daily_limit_gb"] * GB
    pct = used / limit * 100 if limit else 0
    bar_len = 30
    filled = min(bar_len, int(pct / 100 * bar_len))
    print(f"今天 {state['date']}  （计入网卡：{', '.join(sorted(state['ifaces'])) or '无'}）")
    print(f"  下载 {human(rx)}   上传 {human(tx)}")
    print(f"  计入用量 {human(used)} / {cfg['daily_limit_gb']} GB  "
          f"[{'#' * filled}{'.' * (bar_len - filled)}] {pct:.1f}%")
    lr = state.get("last_rate", {})
    if lr.get("secs", 0) > 0:
        print(f"  最近 {lr['secs']:.0f} 秒平均速率 {human(lr['bytes'] / lr['secs'])}/s")

    hours = {h: v for h, v in state["hours"].items() if v}
    if hours:
        print("\n按小时（收+发）：")
        peak = max(hours.values())
        for h in sorted(hours):
            print(f"  {h}:00  {human(hours[h]):>10}  {'#' * max(1, int(hours[h] / peak * 25))}")

    tops = top_apps(state, mode, 10)
    if tops:
        print("\n今日应用排行（nettop，仅供参考，VPN 进程可能与其承载的流量重复；"
              "未归属 = 网卡总量减去各应用合计）：")
        for name, b in tops:
            print(f"  {human(b):>10}  {name}")

    rows = read_history(7)
    if rows:
        print("\n近 7 天：")
        for r in rows:
            t = pick(int(r["rx_bytes"]), int(r["tx_bytes"]), mode)
            flag = "  超限" if limit and t >= limit else ""
            print(f"  {r['date']}  {human(t):>10}{flag}")
    if not is_installed():
        print("\n提示：后台采样未安装，只有手动运行时才会计数。运行 `nettally install` 安装。")


def cmd_set(key, value):
    if key == "interface_regex":
        key = "interface_include"
    if key not in DEFAULT_CONFIG:
        sys.exit(f"未知配置项 {key}，可选：{', '.join(DEFAULT_CONFIG)}")
    default = DEFAULT_CONFIG[key]
    if isinstance(default, bool):
        v = value.lower() in ("1", "true", "yes", "on")
    elif isinstance(default, (int, float)):
        v = float(value)
        v = int(v) if v.is_integer() else v
    elif isinstance(default, list):
        v = [float(x) for x in value.split(",")]
    else:
        v = value
    saved = load_json(CONFIG_PATH, {})
    saved[key] = v
    save_json(CONFIG_PATH, saved)
    print(f"{key} = {v!r}")
    # 改了上限后，按新上限重新判断今天该提醒到哪一级
    state = load_json(STATE_PATH, None)
    if state and key in ("daily_limit_gb", "warn_at", "count"):
        state["alerts_sent"] = []
        state["over_reminded_gb"] = 0
        state["limit_cmd_done"] = False
        save_json(STATE_PATH, state)


# --- 安装 / 自启：macOS ---

def _launchctl_load(label, plist_path):
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout", f"gui/{uid}/{label}"], capture_output=True)
    r = None
    for _ in range(10):  # bootout 是异步的，旧实例没退干净时 bootstrap 会报 I/O error，稍等重试
        r = subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", plist_path], capture_output=True, text=True)
        if r.returncode == 0:
            break
        time.sleep(1)
    if r.returncode != 0:
        sys.exit(f"加载 {label} 失败：{r.stderr.strip()}")
    # 部分机器上 launchd 不会立刻执行 RunAtLoad，手动踢一下
    subprocess.run(["launchctl", "kickstart", f"gui/{uid}/{label}"], capture_output=True)


def _mac_program():
    """launchd 调用的命令。源码运行时把脚本复制到数据目录：后台进程读 ~/Documents 等目录会被隐私保护拦下。"""
    if FROZEN:
        return [sys.executable]
    dst = os.path.join(DATA_DIR, "nettally.py")
    if os.path.abspath(__file__) != dst:
        shutil.copy2(os.path.abspath(__file__), dst)
    return [sys.executable, dst]


def _mac_widget_bin():
    bundled = os.path.join(app_dir(), MAC_WIDGET_NAME)
    if os.path.exists(bundled):
        return bundled
    built = os.path.join(DATA_DIR, MAC_WIDGET_NAME)
    src = os.path.join(app_dir(), "macos", "NetTallyWidget.swift")
    if not os.path.exists(src):
        return built if os.path.exists(built) else None
    if not shutil.which("swiftc"):
        print("没有 swiftc（需 Xcode 命令行工具：xcode-select --install），跳过桌面卡片。")
        return None
    print("正在编译桌面卡片…")
    r = subprocess.run(["swiftc", "-O", "-o", built, src], capture_output=True, text=True)
    if r.returncode != 0:
        print(f"桌面卡片编译失败：\n{r.stderr.strip()[-2000:]}")
        return None
    return built


def _mac_install(interval):
    plist = {
        "Label": LABEL,
        # 常驻循环而不是 StartInterval：部分机器上 launchd 的定时触发会被一直挂起
        "ProgramArguments": _mac_program() + ["daemon", str(interval)],
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 30,
        "StandardOutPath": LOG_PATH,
        "StandardErrorPath": LOG_PATH,
    }
    os.makedirs(os.path.dirname(PLIST_PATH), exist_ok=True)
    with open(PLIST_PATH, "wb") as f:
        plistlib.dump(plist, f)
    _launchctl_load(LABEL, PLIST_PATH)

    wbin = _mac_widget_bin()
    if not wbin:
        return False
    with open(WIDGET_PLIST, "wb") as f:
        plistlib.dump({
            "Label": WIDGET_LABEL,
            "ProgramArguments": [wbin],
            "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False},  # 崩溃自动重启；右键"退出卡片"则不再拉起
            "LimitLoadToSessionType": "Aqua",
            "StandardErrorPath": LOG_PATH,
        }, f)
    _launchctl_load(WIDGET_LABEL, WIDGET_PLIST)
    return True


def _mac_uninstall():
    for label, path in ((LABEL, PLIST_PATH), (WIDGET_LABEL, WIDGET_PLIST)):
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{label}"], capture_output=True)
        if os.path.exists(path):
            os.remove(path)


# --- 安装 / 自启：Windows（注册表 Run 项）---

WIN_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _win_cmdline(args):
    return subprocess.list2cmdline(args)


def _win_install(interval):
    import winreg
    base = self_cmd(windowed=True)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, APP, 0, winreg.REG_SZ, _win_cmdline(base + ["daemon", str(interval)]))
        winreg.SetValueEx(k, APP + "Widget", 0, winreg.REG_SZ, _win_cmdline(base + ["widget-run"]))
    _stop_processes()
    spawn_detached(base + ["daemon", str(interval)])
    spawn_detached(base + ["widget-run"])
    return True


def _win_uninstall():
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            for name in (APP, APP + "Widget"):
                try:
                    winreg.DeleteValue(k, name)
                except OSError:
                    pass
    except OSError:
        pass
    _stop_processes()


# --- 安装 / 自启：Linux（systemd --user 跑采样，XDG autostart 跑卡片）---

SYSTEMD_UNIT = os.path.expanduser("~/.config/systemd/user/nettally.service")
AUTOSTART_DIR = os.path.expanduser("~/.config/autostart")


def _has_systemd_user():
    return bool(shutil.which("systemctl")) and subprocess.run(
        ["systemctl", "--user", "show-environment"], capture_output=True).returncode == 0


def _has_display():
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _desktop_entry(path, name, args):
    os.makedirs(AUTOSTART_DIR, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("[Desktop Entry]\nType=Application\n"
                f"Name={name}\nExec={' '.join(_sh_quote(a) for a in args)}\n"
                "X-GNOME-Autostart-enabled=true\nNoDisplay=true\n")


def _sh_quote(a):
    import shlex
    return shlex.quote(a)


def _linux_install(interval):
    base = self_cmd()
    _stop_processes()
    if _has_systemd_user():
        os.makedirs(os.path.dirname(SYSTEMD_UNIT), exist_ok=True)
        with open(SYSTEMD_UNIT, "w", encoding="utf-8") as f:
            f.write("[Unit]\nDescription=NetTally daily traffic sampler\n\n"
                    f"[Service]\nExecStart={' '.join(_sh_quote(a) for a in base + ['daemon', str(interval)])}\n"
                    "Restart=on-failure\nRestartSec=30\n\n[Install]\nWantedBy=default.target\n")
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)
        subprocess.run(["systemctl", "--user", "enable", "--now", "nettally.service"], capture_output=True)
        subprocess.run(["systemctl", "--user", "restart", "nettally.service"], capture_output=True)
    else:
        _desktop_entry(os.path.join(AUTOSTART_DIR, "nettally.desktop"), "NetTally sampler",
                       base + ["daemon", str(interval)])
        spawn_detached(base + ["daemon", str(interval)])
    if not _has_display():
        print("没有检测到图形界面，跳过桌面卡片。")
        return False
    try:
        import tkinter  # noqa: F401
    except ImportError:
        print("当前 Python 没有 tkinter（可 apt install python3-tk），跳过桌面卡片。")
        return False
    _desktop_entry(os.path.join(AUTOSTART_DIR, "nettally-widget.desktop"), "NetTally widget",
                   base + ["widget-run"])
    spawn_detached(base + ["widget-run"])
    return True


def _linux_uninstall():
    if os.path.exists(SYSTEMD_UNIT):
        subprocess.run(["systemctl", "--user", "disable", "--now", "nettally.service"], capture_output=True)
        os.remove(SYSTEMD_UNIT)
        subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)
    for n in ("nettally.desktop", "nettally-widget.desktop"):
        p = os.path.join(AUTOSTART_DIR, n)
        if os.path.exists(p):
            os.remove(p)
    _stop_processes()


def _stop_processes():
    if IS_MAC:
        for label in (LABEL, WIDGET_LABEL):
            subprocess.run(["launchctl", "kill", "SIGTERM", f"gui/{os.getuid()}/{label}"], capture_output=True)
        return
    if IS_LINUX and os.path.exists(SYSTEMD_UNIT):
        subprocess.run(["systemctl", "--user", "stop", "nettally.service"], capture_output=True)
    kill_pid("daemon")
    kill_pid("widget")


def is_installed():
    if IS_MAC:
        return os.path.exists(PLIST_PATH)
    if IS_WIN:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WIN_RUN_KEY) as k:
                winreg.QueryValueEx(k, APP)
            return True
        except OSError:
            return False
    return os.path.exists(SYSTEMD_UNIT) or os.path.exists(os.path.join(AUTOSTART_DIR, "nettally.desktop"))


def cmd_install(interval):
    os.makedirs(DATA_DIR, exist_ok=True)
    if not os.path.exists(CONFIG_PATH):
        save_json(CONFIG_PATH, {"daily_limit_gb": DEFAULT_CONFIG["daily_limit_gb"]})
    if IS_MAC:
        widget = _mac_install(interval)
    elif IS_WIN:
        widget = _win_install(interval)
    else:
        widget = _linux_install(interval)
    print(f"已安装：每 {interval} 秒采样一次，登录后自动运行。")
    print(f"  配置 {CONFIG_PATH}\n  数据 {DATA_DIR}")
    if widget:
        print("桌面卡片已显示在屏幕右下角（单击看明细，拖左上角缩放，右键更多选项）。")


def cmd_uninstall():
    if IS_MAC:
        _mac_uninstall()
    elif IS_WIN:
        _win_uninstall()
    else:
        _linux_uninstall()
    print(f"已卸载后台采样和桌面卡片。历史数据仍在 {DATA_DIR}，不需要可手动删除。")


def cmd_widget():
    if IS_MAC:
        if not os.path.exists(WIDGET_PLIST):
            sys.exit("桌面卡片未安装，先运行 nettally install。")
        subprocess.run(["launchctl", "kickstart", f"gui/{os.getuid()}/{WIDGET_LABEL}"], capture_output=True)
    else:
        spawn_detached(self_cmd(windowed=True) + ["widget-run"])
    print("桌面卡片已显示。")


def cmd_detail():
    if IS_MAC:
        wbin = _mac_widget_bin() if not os.path.exists(WIDGET_PLIST) else \
            plistlib.load(open(WIDGET_PLIST, "rb"))["ProgramArguments"][0]
        if not wbin:
            sys.exit("桌面卡片未安装，先运行 nettally install。")
        subprocess.run(["launchctl", "kickstart", f"gui/{os.getuid()}/{WIDGET_LABEL}"], capture_output=True)
        time.sleep(0.5)
        subprocess.run([wbin, "--show-detail"])
        return
    open(DETAIL_FLAG, "w").close()  # 正在运行的卡片会在 1 秒内打开明细
    if not _pid_alive("widget"):
        spawn_detached(self_cmd(windowed=True) + ["widget-run"])


def _pid_alive(name):
    try:
        pid = int(open(pid_path(name)).read().strip())
    except (OSError, ValueError):
        return False
    try:
        import psutil
        return psutil.pid_exists(pid)
    except ImportError:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False


def main():
    # 无控制台（Windows 后台）运行时 stdout 为空；控制台编码不支持的字符用 ? 代替
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass

    args = sys.argv[1:]
    cmd = args[0] if args else "status"
    if cmd in ("-V", "--version", "version"):
        print(f"{APP} {__version__}")
        return
    if cmd in ("-h", "--help", "help"):
        print(__doc__)
        return
    os.makedirs(DATA_DIR, exist_ok=True)
    cfg = load_config()
    if cmd == "sample":
        sample(cfg)
    elif cmd == "daemon":
        run_daemon(int(args[1]) if len(args) > 1 else 60)
    elif cmd == "status":
        cmd_status(cfg)
    elif cmd == "reset":
        cmd_reset(cfg)
    elif cmd == "config":
        print(json.dumps(cfg, ensure_ascii=False, indent=2))
    elif cmd == "set" and len(args) == 3:
        cmd_set(args[1], args[2])
    elif cmd == "install":
        cmd_install(int(args[1]) if len(args) > 1 else 60)
    elif cmd == "uninstall":
        cmd_uninstall()
    elif cmd == "stop":
        _stop_processes()
        print("已停止后台采样和桌面卡片。")
    elif cmd == "widget":
        cmd_widget()
    elif cmd == "widget-run":
        if IS_MAC:
            sys.exit("macOS 上的卡片是独立程序，请用 nettally widget。")
        import widget_tk
        widget_tk.run(sys.modules[__name__])
    elif cmd == "detail":
        cmd_detail()
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
