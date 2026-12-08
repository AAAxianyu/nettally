// NetTally 桌面卡片（macOS）：在屏幕右下角常驻显示今日流量。
// 数据来自 nettally 后台写的 ~/.nettally/state.json 和 config.json，每 5 秒刷新。
//   单击卡片：打开 / 关闭"今日流量明细"面板（各应用今日用量 + 正在用流量的应用实时速率）
//   拖动卡片：移动位置（位置会记住）
//   拖动左上角手柄：放大缩小（右下角固定不动）
//   右键卡片：明细 / 置顶切换 / 放回右下角 / 恢复默认大小 / 退出
import AppKit
import Darwin
import SwiftUI

let dataDir = (NSString(string: "~/.nettally").expandingTildeInPath as String)
let defaults = UserDefaults(suiteName: "io.github.aaaxianyu.nettally.widget")!
let baseWidth: CGFloat = 230

// MARK: - 工具

func human(_ n: Double) -> String {
    var v = n
    for unit in ["B", "KB", "MB", "GB", "TB"] {
        if abs(v) < 1000 || unit == "TB" {
            return unit == "B" ? String(format: "%.0f B", v) : String(format: "%.1f %@", v, unit)
        }
        v /= 1000
    }
    return "-"
}

func readJSON(_ name: String) -> [String: Any]? {
    let url = URL(fileURLWithPath: dataDir).appendingPathComponent(name)
    guard let data = try? Data(contentsOf: url) else { return nil }
    return (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
}

func num(_ v: Any?) -> Double { (v as? NSNumber)?.doubleValue ?? 0 }

/// 与 nettally 的 path_to_app 保持一致：取最外层 .app 名，否则取可执行文件名
func appName(pid: Int32, fallback: String) -> String {
    var buf = [CChar](repeating: 0, count: 4096)
    guard proc_pidpath(pid, &buf, UInt32(buf.count)) > 0 else { return fallback }
    let path = String(cString: buf)
    if path.contains("WebKit.framework") && path.contains("Networking") { return "Safari / WebKit 网络服务" }
    for comp in path.split(separator: "/") where comp.hasSuffix(".app") {
        return String(comp.dropLast(4))
    }
    return (path as NSString).lastPathComponent
}

func roundedMask(radius: CGFloat) -> NSImage {
    let edge = radius * 2 + 1
    let img = NSImage(size: NSSize(width: edge, height: edge), flipped: false) { rect in
        NSColor.black.setFill()
        NSBezierPath(roundedRect: rect, xRadius: radius, yRadius: radius).fill()
        return true
    }
    img.capInsets = NSEdgeInsets(top: radius, left: radius, bottom: radius, right: radius)
    img.resizingMode = .stretch
    return img
}

// MARK: - 数据

struct AppUsage: Identifiable {
    let name: String
    var rx: Double
    var tx: Double
    var id: String { name }
    var total: Double { rx + tx }
}

final class Model: ObservableObject {
    @Published var used: Double = 0
    @Published var limit: Double = 30e9
    @Published var rx: Double = 0
    @Published var tx: Double = 0
    @Published var rate: Double = 0
    @Published var stale = true
    @Published var apps: [AppUsage] = []          // 今日各应用（后台每分钟更新）
    @Published var live: [AppUsage] = []          // 当前每秒速率（明细面板打开时才采集）
    @Published var liveUpdated: Date? = nil
    @Published var scale: CGFloat = 1
    var mode = "both"

    var top: AppUsage? { apps.first }

    func reload() {
        let cfg = readJSON("config.json") ?? [:]
        limit = num(cfg["daily_limit_gb"] ?? 30) * 1e9
        mode = cfg["count"] as? String ?? "both"
        guard let st = readJSON("state.json") else { stale = true; return }

        let fmt = DateFormatter()
        fmt.dateFormat = "yyyy-MM-dd"
        let sameDay = (st["date"] as? String) == fmt.string(from: Date())
        let today = st["today"] as? [String: Any] ?? [:]
        rx = sameDay ? num(today["rx"]) : 0
        tx = sameDay ? num(today["tx"]) : 0
        used = pick(rx, tx)

        let lr = st["last_rate"] as? [String: Any] ?? [:]
        let secs = num(lr["secs"])
        rate = secs > 0 ? num(lr["bytes"]) / secs : 0
        stale = Date().timeIntervalSince1970 - num(st["last_ts"]) > 180

        let raw = (sameDay ? (st["apps_today"] ?? st["procs_today"]) as? [String: [NSNumber]] : nil) ?? [:]
        var list = raw.map { name, v in
            AppUsage(name: name, rx: v.count > 0 ? v[0].doubleValue : 0, tx: v.count > 1 ? v[1].doubleValue : 0)
        }
        // 网卡总量减去各应用合计（名字与 nettally.py 的 UNATTRIBUTED 一致）
        if sameDay, let un = st["unattributed"] as? [NSNumber], un.count == 2 {
            list.append(AppUsage(name: "未归属（系统/已退出进程等）", rx: un[0].doubleValue, tx: un[1].doubleValue))
        }
        apps = list.filter { pick($0.rx, $0.tx) > 0 }.sorted { pick($0.rx, $0.tx) > pick($1.rx, $1.tx) }
    }

    func pick(_ r: Double, _ t: Double) -> Double { mode == "rx" ? r : mode == "tx" ? t : r + t }
}

/// 打开明细面板时循环采样：nettop 取两次，第二段就是 1 秒内各进程的增量
final class LiveSampler {
    private var running = false
    private let model: Model

    init(model: Model) { self.model = model }

    func start() {
        guard !running else { return }
        running = true
        DispatchQueue.global(qos: .utility).async { [weak self] in
            while let self, self.running {
                let rows = Self.sampleOnce()
                DispatchQueue.main.async {
                    self.model.live = rows
                    self.model.liveUpdated = Date()
                }
                Thread.sleep(forTimeInterval: 1)
            }
        }
    }

    func stop() { running = false }

    static func sampleOnce() -> [AppUsage] {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/nettop")
        p.arguments = ["-P", "-L", "2", "-d", "-s", "1", "-n", "-x", "-t", "external", "-J", "bytes_in,bytes_out"]
        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = FileHandle.nullDevice
        do { try p.run() } catch { return [] }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        guard let text = String(data: data, encoding: .utf8) else { return [] }

        var block = 0
        var byApp: [String: AppUsage] = [:]
        for line in text.split(separator: "\n") {
            if line.hasPrefix(",") { block += 1; continue }   // 表头，分隔两次采样
            guard block == 2 else { continue }
            let f = line.split(separator: ",", omittingEmptySubsequences: false)
            guard f.count >= 3, let i = Double(f[1]), let o = Double(f[2]), i + o > 0 else { continue }
            let key = String(f[0])
            guard let dot = key.lastIndex(of: "."), let pid = Int32(key[key.index(after: dot)...]) else { continue }
            let name = appName(pid: pid, fallback: String(key[..<dot]))
            var u = byApp[name] ?? AppUsage(name: name, rx: 0, tx: 0)
            u.rx += i
            u.tx += o
            byApp[name] = u
        }
        return byApp.values.sorted { $0.total > $1.total }
    }
}

// MARK: - 卡片

struct CardView: View {
    @ObservedObject var m: Model

    var s: CGFloat { m.scale }
    var ratio: Double { m.limit > 0 ? m.used / m.limit : 0 }
    var color: Color { ratio >= 1 ? .red : ratio >= 0.8 ? .orange : .green }

    var body: some View {
        VStack(alignment: .leading, spacing: 5 * s) {
            HStack(alignment: .firstTextBaseline) {
                Text("今日流量").font(.system(size: 11 * s, weight: .medium)).foregroundStyle(.secondary)
                Spacer()
                if m.stale {
                    Text("后台未运行").font(.system(size: 10 * s, weight: .medium)).foregroundStyle(.orange)
                } else {
                    Text(String(format: "%.1f%%", ratio * 100))
                        .font(.system(size: 11 * s, weight: .semibold).monospacedDigit()).foregroundStyle(color)
                }
            }
            HStack(alignment: .firstTextBaseline, spacing: 4 * s) {
                Text(human(m.used)).font(.system(size: 20 * s, weight: .semibold).monospacedDigit())
                Text("/ \(human(m.limit))").font(.system(size: 11 * s).monospacedDigit()).foregroundStyle(.secondary)
            }
            GeometryReader { g in
                ZStack(alignment: .leading) {
                    Capsule().fill(Color.primary.opacity(0.12))
                    Capsule().fill(color).frame(width: max(4 * s, g.size.width * min(ratio, 1)))
                }
            }.frame(height: 5 * s)
            HStack(spacing: 8 * s) {
                Text("↓ \(human(m.rx))")
                Text("↑ \(human(m.tx))")
                Spacer()
                Text("\(human(m.rate))/s")
            }.font(.system(size: 10 * s).monospacedDigit()).foregroundStyle(.secondary)
            if let t = m.top {
                Text("最多：\(t.name) \(human(m.pick(t.rx, t.tx)))")
                    .font(.system(size: 10 * s)).foregroundStyle(.tertiary).lineLimit(1)
            }
        }
        .padding(.leading, 14 * s).padding(.trailing, 12 * s).padding(.vertical, 10 * s)
        .frame(width: baseWidth * s, alignment: .leading)
    }
}

/// 覆盖在卡片上的透明层：拖动 = 移动窗口，单击 = 打开明细
final class DragClickView: NSView {
    var onClick: (() -> Void)?
    private var startMouse = NSPoint.zero
    private var startOrigin = NSPoint.zero
    private var moved = false

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override var mouseDownCanMoveWindow: Bool { false }

    override func mouseDown(with e: NSEvent) {
        startMouse = NSEvent.mouseLocation
        startOrigin = window?.frame.origin ?? .zero
        moved = false
    }

    override func mouseDragged(with e: NSEvent) {
        let p = NSEvent.mouseLocation
        let dx = p.x - startMouse.x, dy = p.y - startMouse.y
        if !moved && hypot(dx, dy) < 3 { return }
        moved = true
        window?.setFrameOrigin(NSPoint(x: startOrigin.x + dx, y: startOrigin.y + dy))
    }

    override func mouseUp(with e: NSEvent) {
        if !moved { onClick?() }
    }
}

/// 左上角缩放手柄
final class ResizeHandle: NSView {
    var onResize: ((CGFloat) -> Void)?   // 传入相对按下时的位移（向左上为正）
    var onBegin: (() -> Void)?
    private var startMouse = NSPoint.zero
    private var hovering = false { didSet { needsDisplay = true } }

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override var mouseDownCanMoveWindow: Bool { false }

    override func updateTrackingAreas() {
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds, options: [.activeAlways, .mouseEnteredAndExited, .cursorUpdate],
                                       owner: self))
    }

    private var cursor: NSCursor {
        if #available(macOS 15.0, *) { return NSCursor.frameResize(position: .topLeft, directions: .all) }
        return NSCursor.crosshair
    }

    override func cursorUpdate(with event: NSEvent) { cursor.set() }
    override func mouseEntered(with e: NSEvent) { hovering = true; cursor.set() }
    override func mouseExited(with e: NSEvent) { hovering = false; NSCursor.arrow.set() }

    override func draw(_ dirtyRect: NSRect) {
        // 左上角三道斜纹
        NSColor.labelColor.withAlphaComponent(hovering ? 0.7 : 0.25).setStroke()
        let path = NSBezierPath()
        path.lineWidth = 1.2
        path.lineCapStyle = .round
        let h = bounds.height, w = bounds.width
        for k in [0.35, 0.6, 0.85] {
            let d = CGFloat(k) * min(w, h)
            path.move(to: NSPoint(x: 3, y: h - 3 - d + 2))
            path.line(to: NSPoint(x: 3 + d - 2, y: h - 3))
        }
        path.stroke()
    }

    override func mouseDown(with e: NSEvent) {
        startMouse = NSEvent.mouseLocation
        onBegin?()
    }

    override func mouseDragged(with e: NSEvent) {
        let p = NSEvent.mouseLocation
        let dx = startMouse.x - p.x   // 往左拖为正
        let dy = p.y - startMouse.y   // 往上拖为正
        onResize?(abs(dx) > abs(dy) ? dx : dy)
    }
}

// MARK: - 明细面板

struct DetailView: View {
    @ObservedObject var m: Model

    var liveNames: Set<String> { Set(m.live.map(\.name)) }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .firstTextBaseline) {
                Text(human(m.used)).font(.system(size: 22, weight: .semibold).monospacedDigit())
                Text("/ \(human(m.limit))").foregroundStyle(.secondary)
                Spacer()
                Text("↓ \(human(m.rx))  ↑ \(human(m.tx))").font(.system(size: 11).monospacedDigit())
                    .foregroundStyle(.secondary)
            }
            .padding(.horizontal, 16).padding(.top, 12).padding(.bottom, 10)

            Divider()

            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    section("正在用流量", note: m.liveUpdated == nil ? "采集中…" : "每秒刷新")
                    if m.liveUpdated != nil && m.live.isEmpty {
                        Text("现在没有应用在收发数据").font(.system(size: 12)).foregroundStyle(.secondary)
                    }
                    ForEach(m.live) { u in
                        HStack {
                            Circle().fill(.green).frame(width: 6, height: 6)
                            Text(u.name).lineLimit(1)
                            Spacer()
                            Text("↓ \(human(u.rx))/s").frame(width: 92, alignment: .trailing)
                            Text("↑ \(human(u.tx))/s").frame(width: 92, alignment: .trailing)
                        }
                        .font(.system(size: 12).monospacedDigit())
                    }

                    section("今日各应用", note: "后台每分钟统计一次")
                    let peak = max(m.apps.first.map { m.pick($0.rx, $0.tx) } ?? 1, 1)
                    if m.apps.isEmpty {
                        Text("今天还没有统计到应用流量").font(.system(size: 12)).foregroundStyle(.secondary)
                    }
                    ForEach(m.apps) { u in
                        let v = m.pick(u.rx, u.tx)
                        VStack(alignment: .leading, spacing: 3) {
                            HStack {
                                Circle().fill(liveNames.contains(u.name) ? Color.green : Color.clear)
                                    .frame(width: 6, height: 6)
                                Text(u.name).lineLimit(1)
                                Spacer()
                                Text(human(v)).fontWeight(.medium)
                            }
                            .font(.system(size: 12).monospacedDigit())
                            HStack(spacing: 8) {
                                GeometryReader { g in
                                    Capsule().fill(Color.accentColor.opacity(0.7))
                                        .frame(width: max(2, g.size.width * v / peak))
                                }.frame(height: 4)
                                Text("↓ \(human(u.rx))  ↑ \(human(u.tx))")
                                    .font(.system(size: 10).monospacedDigit()).foregroundStyle(.secondary)
                                    .fixedSize()
                            }
                            .padding(.leading, 14)
                        }
                    }
                    Text("应用流量来自 nettop，按 .app 归并；VPN 客户端可能与其承载的流量重复计算，各应用之和与网卡总量会有出入。")
                        .font(.system(size: 10)).foregroundStyle(.tertiary).padding(.top, 4)
                }
                .padding(16)
            }
        }
        .frame(minWidth: 360, minHeight: 300)
    }

    func section(_ title: String, note: String) -> some View {
        HStack(alignment: .firstTextBaseline) {
            Text(title).font(.system(size: 13, weight: .semibold))
            Spacer()
            Text(note).font(.system(size: 10)).foregroundStyle(.tertiary)
        }
    }
}

// MARK: - 窗口

final class Panel: NSPanel {
    override var canBecomeKey: Bool { false }
}

final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    let model = Model()
    lazy var sampler = LiveSampler(model: model)
    var panel: Panel!
    var host: NSHostingView<CardView>!
    var blur: NSVisualEffectView!
    var detail: NSPanel?
    var timer: Timer?
    var placing = false
    var resizeStartScale: CGFloat = 1
    var menuPin: NSMenuItem!

    var pinned: Bool {
        get { defaults.object(forKey: "pinned") as? Bool ?? true }
        set { defaults.set(newValue, forKey: "pinned") }
    }

    func applicationDidFinishLaunching(_ n: Notification) {
        model.scale = CGFloat(defaults.object(forKey: "scale") as? Double ?? 1)
        model.reload()
        host = NSHostingView(rootView: CardView(m: model))
        host.frame.size = host.fittingSize

        blur = NSVisualEffectView(frame: NSRect(origin: .zero, size: host.frame.size))
        blur.material = .hudWindow
        blur.blendingMode = .behindWindow
        blur.state = .active
        blur.maskImage = roundedMask(radius: 14 * model.scale)  // 用遮罩做圆角，角落不露方形底
        blur.autoresizingMask = [.width, .height]
        host.autoresizingMask = [.width, .height]
        blur.addSubview(host)

        let overlay = DragClickView(frame: blur.bounds)
        overlay.autoresizingMask = [.width, .height]
        overlay.onClick = { [weak self] in self?.toggleDetail() }
        blur.addSubview(overlay)

        let handle = ResizeHandle(frame: handleFrame())
        handle.autoresizingMask = [.maxXMargin, .minYMargin]
        handle.onBegin = { [weak self] in self.map { $0.resizeStartScale = $0.model.scale } }
        handle.onResize = { [weak self] delta in self?.resize(delta: delta) }
        blur.addSubview(handle)

        panel = Panel(contentRect: blur.frame, styleMask: [.borderless, .nonactivatingPanel],
                      backing: .buffered, defer: false)
        panel.contentView = blur
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.hidesOnDeactivate = false
        panel.collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle, .fullScreenAuxiliary]
        panel.delegate = self
        let menu = buildMenu()
        overlay.menu = menu
        handle.menu = menu
        applyLevel()
        place()
        panel.orderFrontRegardless()

        timer = Timer.scheduledTimer(withTimeInterval: 5, repeats: true) { [weak self] _ in
            guard let self else { return }
            self.model.reload()
            DispatchQueue.main.async { self.fit() }
        }
        NotificationCenter.default.addObserver(forName: NSApplication.didChangeScreenParametersNotification,
                                               object: nil, queue: .main) { [weak self] _ in self?.place() }
        // nettally detail 通过它打开明细面板
        DistributedNotificationCenter.default().addObserver(
            forName: Notification.Name("io.github.aaaxianyu.nettally.showDetail"), object: nil, queue: .main
        ) { [weak self] _ in self?.showDetail() }
    }

    func handleFrame() -> NSRect {
        let size = 18 * model.scale
        return NSRect(x: 0, y: blur.bounds.height - size, width: size, height: size)
    }

    // 右下角固定，按内容调整窗口大小
    func fit() {
        host.layoutSubtreeIfNeeded()
        let size = host.fittingSize
        guard size != panel.frame.size else { return }
        let anchor = NSPoint(x: panel.frame.maxX, y: panel.frame.minY)
        placing = true
        panel.setFrame(NSRect(x: anchor.x - size.width, y: anchor.y, width: size.width, height: size.height),
                       display: true)
        placing = false
        if let handle = blur.subviews.last as? ResizeHandle { handle.frame = handleFrame() }
        panel.invalidateShadow()
    }

    func resize(delta: CGFloat) {
        let startW = baseWidth * resizeStartScale
        let s = min(2.5, max(0.7, resizeStartScale * (startW + delta) / startW))
        guard abs(s - model.scale) > 0.005 else { return }
        model.scale = s
        blur.maskImage = roundedMask(radius: 14 * s)
        defaults.set(Double(s), forKey: "scale")
        fit()
    }

    func applyLevel() {
        // 置顶：浮在所有窗口上；不置顶：贴在桌面图标层，像桌面小组件
        panel.level = pinned ? .floating
            : NSWindow.Level(rawValue: Int(CGWindowLevelForKey(.desktopIconWindow)) + 1)
    }

    // 记住的是卡片右下角的位置，缩放后仍以右下角为准
    func place() {
        let screen = NSScreen.main ?? NSScreen.screens[0]
        let vf = screen.visibleFrame
        var anchor = NSPoint(x: vf.maxX - 16, y: vf.minY + 16)
        if let x = defaults.object(forKey: "right") as? Double, let y = defaults.object(forKey: "bottom") as? Double {
            let p = NSPoint(x: x, y: y)
            if NSScreen.screens.contains(where: { $0.visibleFrame.insetBy(dx: -50, dy: -50).contains(p) }) {
                anchor = p
            }
        }
        placing = true
        panel.setFrameOrigin(NSPoint(x: anchor.x - panel.frame.width, y: anchor.y))
        placing = false
    }

    func windowDidMove(_ n: Notification) {
        guard !placing, (n.object as? NSWindow) === panel else { return }
        defaults.set(Double(panel.frame.maxX), forKey: "right")
        defaults.set(Double(panel.frame.minY), forKey: "bottom")
    }

    // MARK: 明细面板

    func toggleDetail() {
        if let d = detail, d.isVisible { d.close(); return }
        showDetail()
    }

    @objc func showDetail() {
        model.reload()
        if detail == nil {
            let d = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 420, height: 560),
                            // 不激活应用也能显示和操作：后台辅助程序抢焦点会被系统拒绝
                            styleMask: [.titled, .closable, .resizable, .utilityWindow, .nonactivatingPanel],
                            backing: .buffered, defer: false)
            d.title = "今日流量明细"
            d.isReleasedWhenClosed = false
            d.hidesOnDeactivate = false
            d.level = .floating
            d.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
            d.contentView = NSHostingView(rootView: DetailView(m: model))
            d.delegate = self
            detail = d
        }
        guard let d = detail else { return }
        // 放在卡片上方，右边对齐；上方放不下就放左边
        let vf = (panel.screen ?? NSScreen.main!).visibleFrame
        let c = panel.frame
        var f = d.frame
        f.origin.x = min(c.maxX - f.width, vf.maxX - f.width)
        f.origin.y = c.maxY + 8
        if f.maxY > vf.maxY {
            f.origin.x = c.minX - f.width - 8
            f.origin.y = max(vf.minY, c.maxY - f.height)
        }
        f.origin.x = max(vf.minX, f.origin.x)
        d.setFrame(f, display: true)
        model.liveUpdated = nil
        model.live = []
        sampler.start()
        d.orderFrontRegardless()
        d.makeKey()
    }

    func windowWillClose(_ n: Notification) {
        if (n.object as? NSWindow) === detail { sampler.stop() }
    }

    // MARK: 菜单

    func buildMenu() -> NSMenu {
        let menu = NSMenu()
        menu.addItem(NSMenuItem(title: "查看明细", action: #selector(showDetail), keyEquivalent: ""))
        menu.addItem(.separator())
        menuPin = NSMenuItem(title: "置顶显示", action: #selector(togglePin(_:)), keyEquivalent: "")
        menuPin.state = pinned ? .on : .off
        menu.addItem(menuPin)
        menu.addItem(NSMenuItem(title: "放回右下角", action: #selector(resetPosition), keyEquivalent: ""))
        menu.addItem(NSMenuItem(title: "恢复默认大小", action: #selector(resetScale), keyEquivalent: ""))
        menu.addItem(NSMenuItem(title: "立即刷新", action: #selector(refresh), keyEquivalent: ""))
        menu.addItem(.separator())
        menu.addItem(NSMenuItem(title: "退出卡片", action: #selector(quit), keyEquivalent: ""))
        menu.items.forEach { $0.target = self }
        return menu
    }

    @objc func togglePin(_ item: NSMenuItem) {
        pinned.toggle()
        item.state = pinned ? .on : .off
        applyLevel()
    }

    @objc func resetPosition() {
        defaults.removeObject(forKey: "right")
        defaults.removeObject(forKey: "bottom")
        place()
    }

    @objc func resetScale() {
        resizeStartScale = model.scale
        model.scale = 1
        blur.maskImage = roundedMask(radius: 14)
        defaults.removeObject(forKey: "scale")
        fit()
    }

    @objc func refresh() { model.reload() }

    @objc func quit() { NSApp.terminate(nil) }  // 正常退出，launchd 不会再拉起；重新登录后会再出现
}

if CommandLine.arguments.contains("--show-detail") {  // 给正在运行的卡片发信号，自己立即退出
    DistributedNotificationCenter.default().postNotificationName(
        Notification.Name("io.github.aaaxianyu.nettally.showDetail"), object: nil, userInfo: nil, deliverImmediately: true)
    exit(0)
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.accessory)  // 不在 Dock 显示
app.run()
