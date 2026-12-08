"""NetTally 桌面卡片（Windows / Linux，tkinter 实现；macOS 用 macos/NetTallyWidget.swift）

  单击卡片：打开 / 关闭"今日流量明细"面板
  拖动卡片：移动位置（位置会记住）
  拖动左上角三道斜纹：放大缩小（右下角固定）
  右键卡片：明细 / 置顶 / 放回右下角 / 恢复默认大小 / 退出
"""
import os
import sys
import time
import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime

BG = "#1f2023"
BORDER = "#3a3c41"
FG = "#f2f2f4"
FG2 = "#a3a7ae"
FG3 = "#72767e"
TRACK = "#3a3c41"
GREEN, ORANGE, RED, BLUE = "#34c759", "#ff9f0a", "#ff453a", "#4c8dff"
BASE_W, BASE_H = 230, 108


def _enable_dpi_awareness():
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass


def _work_area(root):
    """可用屏幕区域（扣掉任务栏），返回 (left, top, right, bottom) 像素。"""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            r = wintypes.RECT()
            ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0)  # SPI_GETWORKAREA
            return r.left, r.top, r.right, r.bottom
        except Exception:
            pass
    w, h = root.winfo_screenwidth(), root.winfo_screenheight()
    return 0, 0, w, h - int(48 * root.winfo_fpixels("1i") / 96)  # Linux 面板高度取个保守值


def _round_corners(win):
    """Windows 11 上给无边框窗口加系统圆角。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id())
        pref = ctypes.c_int(2)  # DWMWCP_ROUND
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref))
    except Exception:
        pass


def _font_family(root):
    fams = set(tkfont.families(root))
    for f in ("Microsoft YaHei UI", "Microsoft YaHei", "Noto Sans CJK SC", "Source Han Sans SC",
              "WenQuanYi Micro Hei", "PingFang SC", "Segoe UI", "DejaVu Sans"):
        if f in fams:
            return f
    return "TkDefaultFont"


def _make_icon():
    """程序内画一个 32×32 图标：深色底 + 三根递增的绿色柱子（替换 tk 默认的羽毛图标）。"""
    img = tk.PhotoImage(width=32, height=32)
    img.put(BG, to=(0, 0, 32, 32))
    for i, h in enumerate((10, 17, 24)):
        x = 5 + i * 8
        img.put(GREEN, to=(x, 28 - h, x + 6, 28))
    return img


class Data:
    def __init__(self, core):
        self.core = core
        self.reload()

    def reload(self):
        c = self.core
        cfg = c.load_config()
        self.mode = cfg.get("count", "both")
        self.limit = float(cfg.get("daily_limit_gb", 10)) * c.GB
        st = c.load_json(c.STATE_PATH, None)
        self.stale = True
        self.rx = self.tx = self.rate = 0.0
        self.apps, self.hours = [], {}
        if not st:
            self.used = 0
            return
        same_day = st.get("date") == datetime.now().strftime("%Y-%m-%d")
        today = st.get("today", {}) if same_day else {}
        self.rx, self.tx = float(today.get("rx", 0)), float(today.get("tx", 0))
        self.used = c.pick(self.rx, self.tx, self.mode)
        lr = st.get("last_rate", {})
        self.rate = lr.get("bytes", 0) / lr["secs"] if lr.get("secs") else 0
        self.stale = time.time() - st.get("last_ts", 0) > 180
        if same_day:
            self.hours = {h: v for h, v in st.get("hours", {}).items() if v}
            apps = [(n, v[0], v[1]) for n, v in st.get("apps_today", {}).items()]
            un = st.get("unattributed")  # 网卡总量减去各应用合计
            if un:
                apps.append((c.UNATTRIBUTED, un[0], un[1]))
            self.apps = sorted((a for a in apps if c.pick(a[1], a[2], self.mode) > 0),
                               key=lambda a: -c.pick(a[1], a[2], self.mode))


class Widget:
    def __init__(self, core):
        self.core = core
        self.prefs_path = os.path.join(core.DATA_DIR, "widget.json")
        self.prefs = core.load_json(self.prefs_path, {})
        self.scale = float(self.prefs.get("scale", 1.0))
        self.pinned = bool(self.prefs.get("pinned", True))
        self.data = Data(core)
        self.detail = None
        self.live_prev = None

        _enable_dpi_awareness()
        self.root = root = tk.Tk()
        root.withdraw()
        root.title("NetTally")
        root.overrideredirect(True)
        root.configure(bg=BG)
        root.attributes("-topmost", self.pinned)
        if sys.platform == "win32":
            root.attributes("-alpha", 0.96)
        self.icon = _make_icon()
        root.iconphoto(True, self.icon)
        self.dpi = root.winfo_fpixels("1i") / 96.0
        self.family = _font_family(root)

        self.canvas = tk.Canvas(root, bg=BG, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.menu = self._build_menu()
        self._bind()
        self.render()
        self.place()
        root.deiconify()
        root.update_idletasks()
        _round_corners(root)
        root.after(5000, self.tick)
        root.after(1000, self.poll_flag)

    # ---------- 绘制 ----------

    def u(self, v):
        return int(round(v * self.scale * self.dpi))

    def font(self, size, weight="normal"):
        return (self.family, -max(6, self.u(size)), weight)

    def size(self):
        h = BASE_H if self.data.apps else BASE_H - 16
        return self.u(BASE_W), self.u(h)

    def render(self):
        d, c, u = self.data, self.canvas, self.u
        c.delete("all")
        w, h = self.size()
        c.config(width=w, height=h)
        c.create_rectangle(0, 0, w - 1, h - 1, outline=BORDER, fill=BG)
        ratio = d.used / d.limit if d.limit > 0 else 0
        color = RED if ratio >= 1 else ORANGE if ratio >= 0.8 else GREEN
        left, right = u(14), w - u(12)

        c.create_text(left, u(10), anchor="nw", text="今日流量", fill=FG2, font=self.font(11, "bold"))
        if d.stale:
            c.create_text(right, u(10), anchor="ne", text="后台未运行", fill=ORANGE, font=self.font(10, "bold"))
        else:
            c.create_text(right, u(10), anchor="ne", text=f"{ratio * 100:.1f}%", fill=color,
                          font=self.font(11, "bold"))
        big = c.create_text(left, u(27), anchor="nw", text=self.core.human(d.used).replace(".00", ".0"),
                            fill=FG, font=self.font(20, "bold"))
        x2 = c.bbox(big)[2] + u(5)
        c.create_text(x2, u(37), anchor="nw", text=f"/ {d.limit / self.core.GB:g} GB", fill=FG2,
                      font=self.font(11))
        by = u(62)
        c.create_rectangle(left, by, right, by + u(5), fill=TRACK, outline="")
        fill_w = max(u(4), (right - left) * min(ratio, 1))
        c.create_rectangle(left, by, left + fill_w, by + u(5), fill=color, outline="")
        h_ = self.core.human
        c.create_text(left, u(74), anchor="nw", text=f"↓ {h_(d.rx)}   ↑ {h_(d.tx)}", fill=FG2,
                      font=self.font(10))
        c.create_text(right, u(74), anchor="ne", text=f"{h_(d.rate)}/s", fill=FG2, font=self.font(10))
        if d.apps:
            n, r, t = d.apps[0]
            c.create_text(left, u(90), anchor="nw", text=f"最多：{n} {h_(self.core.pick(r, t, d.mode))}",
                          fill=FG3, font=self.font(10))
        # 左上角缩放手柄
        g = u(18)
        for k in (0.35, 0.6, 0.85):
            dd = k * g
            c.create_line(u(3), u(3) + dd - u(2), u(3) + dd - u(2), u(3), fill=FG3, width=max(1, u(1.2)),
                          tags="grip")
        c.create_rectangle(0, 0, g, g, outline="", fill="", tags="grip")

    def place(self, keep_anchor=True):
        w, h = self.size()
        _, _, wr, wb = _work_area(self.root)
        right = self.prefs.get("right") if keep_anchor else None
        bottom = self.prefs.get("bottom") if keep_anchor else None
        if right is None or bottom is None or right > self.root.winfo_screenwidth() + 50 \
                or bottom > self.root.winfo_screenheight() + 50:
            right, bottom = wr - self.u(16), wb - self.u(16)
        self.root.geometry(f"{w}x{h}+{int(right - w)}+{int(bottom - h)}")

    def save_prefs(self):
        self.prefs.update({"scale": self.scale, "pinned": self.pinned})
        try:
            self.core.save_json(self.prefs_path, self.prefs)
        except OSError:
            pass

    # ---------- 交互 ----------

    def _bind(self):
        c = self.canvas
        c.bind("<ButtonPress-1>", self.on_press)
        c.bind("<B1-Motion>", self.on_drag)
        c.bind("<ButtonRelease-1>", self.on_release)
        c.bind("<Button-3>", self.on_menu)
        c.tag_bind("grip", "<Enter>", lambda e: c.config(
            cursor="size_nw_se" if sys.platform == "win32" else "top_left_corner"))
        c.tag_bind("grip", "<Leave>", lambda e: c.config(cursor=""))

    def on_press(self, e):
        self.press = (e.x_root, e.y_root)
        self.start_geo = (self.root.winfo_x(), self.root.winfo_y(), self.root.winfo_width(),
                          self.root.winfo_height())
        self.start_scale = self.scale
        self.resizing = "grip" in self.canvas.gettags("current")
        self.moved = False

    def on_drag(self, e):
        dx, dy = e.x_root - self.press[0], e.y_root - self.press[1]
        if not self.moved and abs(dx) + abs(dy) < 4:
            return
        self.moved = True
        x, y, w, h = self.start_geo
        if self.resizing:
            delta = -dx if abs(dx) > abs(dy) else -dy  # 往左上拖为正
            start_w = BASE_W * self.start_scale * self.dpi
            s = min(2.5, max(0.7, self.start_scale * (start_w + delta) / start_w))
            if abs(s - self.scale) < 0.01:
                return
            self.scale = s
            self.render()
            nw, nh = self.size()
            self.root.geometry(f"{nw}x{nh}+{x + w - nw}+{y + h - nh}")  # 右下角不动
        else:
            self.root.geometry(f"+{x + dx}+{y + dy}")

    def on_release(self, e):
        if not self.moved:
            self.toggle_detail()
            return
        self.root.update_idletasks()
        self.prefs["right"] = self.root.winfo_x() + self.root.winfo_width()
        self.prefs["bottom"] = self.root.winfo_y() + self.root.winfo_height()
        self.save_prefs()

    def _build_menu(self):
        m = tk.Menu(self.root, tearoff=0)
        m.add_command(label="查看明细", command=self.show_detail)
        m.add_separator()
        self.pin_var = tk.BooleanVar(value=self.pinned)
        m.add_checkbutton(label="置顶显示", variable=self.pin_var, command=self.toggle_pin)
        m.add_command(label="放回右下角", command=self.reset_position)
        m.add_command(label="恢复默认大小", command=self.reset_scale)
        m.add_command(label="立即刷新", command=self.refresh)
        m.add_separator()
        m.add_command(label="退出卡片", command=self.quit)
        return m

    def on_menu(self, e):
        try:
            self.menu.tk_popup(e.x_root, e.y_root)
        finally:
            self.menu.grab_release()

    def toggle_pin(self):
        self.pinned = self.pin_var.get()
        self.root.attributes("-topmost", self.pinned)
        self.save_prefs()

    def reset_position(self):
        self.prefs.pop("right", None)
        self.prefs.pop("bottom", None)
        self.save_prefs()
        self.place(keep_anchor=False)

    def reset_scale(self):
        x, y, w, h = (self.root.winfo_x(), self.root.winfo_y(), self.root.winfo_width(), self.root.winfo_height())
        self.scale = 1.0
        self.save_prefs()
        self.render()
        nw, nh = self.size()
        self.root.geometry(f"{nw}x{nh}+{x + w - nw}+{y + h - nh}")

    def refresh(self):
        self.data.reload()
        self.render()
        if self.detail:
            self.render_detail()

    def quit(self):
        self.root.destroy()

    def tick(self):
        old_size = self.size()
        self.data.reload()
        self.render()
        if self.size() != old_size:
            x, y, w, h = (self.root.winfo_x(), self.root.winfo_y(), self.root.winfo_width(),
                          self.root.winfo_height())
            nw, nh = self.size()
            self.root.geometry(f"{nw}x{nh}+{x + w - nw}+{y + h - nh}")
        if self.pinned and not sys.platform == "win32":
            self.root.lift()  # X11 上无边框窗口的置顶靠定时 lift 兜底
        if self.detail:
            self.render_detail()
        self.root.after(5000, self.tick)

    def poll_flag(self):
        flag = self.core.DETAIL_FLAG
        if os.path.exists(flag):
            try:
                os.remove(flag)
            except OSError:
                pass
            self.show_detail()
        self.root.after(1000, self.poll_flag)

    # ---------- 明细面板 ----------

    def toggle_detail(self):
        if self.detail:
            self.close_detail()
        else:
            self.show_detail()

    def show_detail(self):
        if self.detail:
            self.detail.lift()
            return
        self.data.reload()
        t = self.detail = tk.Toplevel(self.root, bg=BG)
        t.title("今日流量明细 - NetTally")
        t.attributes("-topmost", self.pinned)
        t.protocol("WM_DELETE_WINDOW", self.close_detail)
        dw, dh = int(440 * self.dpi), int(560 * self.dpi)
        _, wt, wr, _ = _work_area(self.root)
        x = min(self.root.winfo_x() + self.root.winfo_width() - dw, wr - dw)
        y = self.root.winfo_y() - dh - int(40 * self.dpi)
        if y < wt:
            x = self.root.winfo_x() - dw - int(8 * self.dpi)
            y = max(wt, self.root.winfo_y() + self.root.winfo_height() - dh)
        t.geometry(f"{dw}x{dh}+{max(0, x)}+{max(0, y)}")

        self.header = tk.Frame(t, bg=BG)
        self.header.pack(fill="x", padx=16, pady=(12, 8))
        tk.Frame(t, bg=BORDER, height=1).pack(fill="x")
        outer = tk.Frame(t, bg=BG)
        outer.pack(fill="both", expand=True)
        self.dcanvas = tk.Canvas(outer, bg=BG, highlightthickness=0)
        sb = tk.Scrollbar(outer, orient="vertical", command=self.dcanvas.yview)
        self.dcanvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.dcanvas.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.dcanvas, bg=BG)
        self.body_id = self.dcanvas.create_window((0, 0), window=self.body, anchor="nw")
        self.body.bind("<Configure>", lambda e: self.dcanvas.configure(scrollregion=self.dcanvas.bbox("all")))
        self.dcanvas.bind("<Configure>", lambda e: self.dcanvas.itemconfigure(self.body_id, width=e.width))
        t.bind("<MouseWheel>", lambda e: self.dcanvas.yview_scroll(-1 if e.delta > 0 else 1, "units"))
        t.bind("<Button-4>", lambda e: self.dcanvas.yview_scroll(-1, "units"))
        t.bind("<Button-5>", lambda e: self.dcanvas.yview_scroll(1, "units"))

        self.live_rates = None
        self.live_prev = None
        self.render_detail()
        self.sample_live()

    def close_detail(self):
        if self.detail:
            self.detail.destroy()
            self.detail = None

    def sample_live(self):
        """明细面板打开时每秒读一次网卡计数，算各网卡实时速率。"""
        if not self.detail:
            return
        try:
            now = (time.time(), self.core.read_interfaces(self.core.load_config()))
            if self.live_prev:
                dt = max(0.1, now[0] - self.live_prev[0])
                self.live_rates = sorted(
                    ((n, max(0, v[0] - self.live_prev[1].get(n, v)[0]) / dt,
                      max(0, v[1] - self.live_prev[1].get(n, v)[1]) / dt) for n, v in now[1].items()),
                    key=lambda r: -(r[1] + r[2]))
                self.render_live()
            self.live_prev = now
        except Exception:
            pass
        self.root.after(1000, self.sample_live)

    def _label(self, parent, text, size=10, fg=FG, weight="normal", **pack):
        lb = tk.Label(parent, text=text, bg=BG, fg=fg, font=(self.family, -int(size * self.dpi * 1.25), weight),
                      anchor="w", justify="left")
        lb.pack(fill="x", **pack)
        return lb

    def _section(self, parent, title, note):
        f = tk.Frame(parent, bg=BG)
        f.pack(fill="x", padx=16, pady=(14, 4))
        tk.Label(f, text=title, bg=BG, fg=FG, font=(self.family, -int(13 * self.dpi * 1.25), "bold")).pack(
            side="left")
        tk.Label(f, text=note, bg=BG, fg=FG3, font=(self.family, -int(9 * self.dpi * 1.25))).pack(side="right")

    def _bar_row(self, parent, name, value_text, sub_text, frac, color=BLUE, dot=None):
        f = tk.Frame(parent, bg=BG)
        f.pack(fill="x", padx=16, pady=3)
        top = tk.Frame(f, bg=BG)
        top.pack(fill="x")
        font = (self.family, -int(11 * self.dpi * 1.25))
        tk.Label(top, text="●" if dot else " ", fg=dot or BG, bg=BG, font=font).pack(side="left")
        tk.Label(top, text=name, fg=FG, bg=BG, font=font, anchor="w").pack(side="left")
        tk.Label(top, text=value_text, fg=FG, bg=BG, font=(self.family, -int(11 * self.dpi * 1.25), "bold")).pack(
            side="right")
        bot = tk.Frame(f, bg=BG)
        bot.pack(fill="x", padx=(int(16 * self.dpi), 0))
        bar = tk.Canvas(bot, height=max(3, int(4 * self.dpi)), bg=BG, highlightthickness=0)
        bar.pack(side="left", fill="x", expand=True, pady=2)
        bar.bind("<Configure>", lambda e, b=bar: (b.delete("all"), b.create_rectangle(
            0, 0, max(2, e.width * frac), e.height, fill=color, outline="")))
        tk.Label(bot, text=sub_text, fg=FG2, bg=BG, font=(self.family, -int(9 * self.dpi * 1.25))).pack(
            side="right", padx=(8, 0))

    def render_detail(self):
        if not self.detail:
            return
        d, h_ = self.data, self.core.human
        for w in self.header.winfo_children():
            w.destroy()
        tk.Label(self.header, text=h_(d.used), fg=FG, bg=BG,
                 font=(self.family, -int(22 * self.dpi * 1.25), "bold")).pack(side="left")
        tk.Label(self.header, text=f" / {d.limit / self.core.GB:g} GB", fg=FG2, bg=BG,
                 font=(self.family, -int(11 * self.dpi * 1.25))).pack(side="left", anchor="s", pady=(0, 4))
        tk.Label(self.header, text=f"↓ {h_(d.rx)}  ↑ {h_(d.tx)}", fg=FG2, bg=BG,
                 font=(self.family, -int(10 * self.dpi * 1.25))).pack(side="right", anchor="s", pady=(0, 4))

        for w in self.body.winfo_children():
            w.destroy()
        self._section(self.body, "实时速率（按网卡）", "每秒刷新")
        self.live_frame = tk.Frame(self.body, bg=BG)
        self.live_frame.pack(fill="x")
        self.render_live()

        if d.apps:
            self._section(self.body, "今日各应用", "后台每分钟统计一次")
            peak = max(self.core.pick(d.apps[0][1], d.apps[0][2], d.mode), 1)
            for n, r, t in d.apps:
                v = self.core.pick(r, t, d.mode)
                self._bar_row(self.body, n, h_(v), f"↓ {h_(r)}  ↑ {h_(t)}", v / peak)
        else:
            self._section(self.body, "今日各应用", "")
            self._label(self.body, "这个平台暂不支持按应用统计（目前只有 macOS 支持）。", 10, FG2, padx=16)

        if d.hours:
            self._section(self.body, "今日按小时", "收 + 发")
            peak = max(d.hours.values())
            for hh in sorted(d.hours):
                self._bar_row(self.body, f"{hh}:00", h_(d.hours[hh]), "", d.hours[hh] / peak)

        rows = self.core.read_history(7)
        if rows:
            self._section(self.body, "近 7 天", f"上限 {d.limit / self.core.GB:g} GB")
            vals = [self.core.pick(int(r["rx_bytes"]), int(r["tx_bytes"]), d.mode) for r in rows]
            peak = max(max(vals), d.limit, 1)
            for r, v in zip(rows, vals):
                self._bar_row(self.body, r["date"], h_(v), "超限" if d.limit and v >= d.limit else "",
                              v / peak, RED if d.limit and v >= d.limit else BLUE)
        self._label(self.body, "VPN 客户端的流量可能与其承载的流量重复计算；默认只统计物理网卡。", 9, FG3,
                    padx=16, pady=(14, 12))

    def render_live(self):
        if not self.detail or not hasattr(self, "live_frame") or not self.live_frame.winfo_exists():
            return
        for w in self.live_frame.winfo_children():
            w.destroy()
        h_ = self.core.human
        if self.live_rates is None:
            self._label(self.live_frame, "采集中…", 10, FG2, padx=16)
            return
        rows = [r for r in self.live_rates if r[1] + r[2] > 0]
        if not rows:
            self._label(self.live_frame, "现在没有收发数据", 10, FG2, padx=16)
        for n, rx, tx in rows:
            f = tk.Frame(self.live_frame, bg=BG)
            f.pack(fill="x", padx=16, pady=2)
            font = (self.family, -int(11 * self.dpi * 1.25))
            tk.Label(f, text="●", fg=GREEN, bg=BG, font=font).pack(side="left")
            tk.Label(f, text=n, fg=FG, bg=BG, font=font).pack(side="left")
            tk.Label(f, text=f"↑ {h_(tx)}/s", fg=FG, bg=BG, font=font, width=13, anchor="e").pack(side="right")
            tk.Label(f, text=f"↓ {h_(rx)}/s", fg=FG, bg=BG, font=font, width=13, anchor="e").pack(side="right")


def run(core):
    try:
        lock = core.FileLock(os.path.join(core.DATA_DIR, "widget.lock"), blocking=False).__enter__()
    except OSError:
        return  # 已经有卡片在运行
    core.write_pid("widget")
    try:
        Widget(core).root.mainloop()
    finally:
        lock.__exit__(None, None, None)
