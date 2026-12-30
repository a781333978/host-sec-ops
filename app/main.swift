import Cocoa
import WebKit

final class AppDelegate: NSObject, NSApplicationDelegate, WKUIDelegate, WKNavigationDelegate, WKScriptMessageHandler {
    private var window: NSWindow!
    private var web: WKWebView!
    private var server: Process?
    private let input = Pipe()   // 保持打开；本进程退出后服务随之结束
    private var origin = ""

    func applicationDidFinishLaunching(_ note: Notification) {
        buildMenu()
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.userContentController.add(self, name: "save")
        web = WKWebView(frame: .zero, configuration: config)
        web.uiDelegate = self
        web.navigationDelegate = self
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1280, height: 860),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        window.title = "主机安全纳管与CMDB"
        window.minSize = NSSize(width: 900, height: 600)
        window.contentView = web
        window.center()
        window.setFrameAutosaveName("main")
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        startServer()
    }

    private func startServer() {
        let fm = FileManager.default
        let candidates = ["/opt/homebrew/bin/python3", "/usr/local/bin/python3",
                          "/Library/Frameworks/Python.framework/Versions/Current/bin/python3", "/usr/bin/python3"]
        guard let python = candidates.first(where: { fm.isExecutableFile(atPath: $0) }), let res = Bundle.main.resourcePath else {
            return fail("没有找到 python3，请先安装 Python 3.9 或更高版本。")
        }
        let p = Process(), out = Pipe()
        p.executableURL = URL(fileURLWithPath: python)
        p.arguments = ["-B", "-m", "server.main", "--watch-stdin"]
        p.currentDirectoryURL = URL(fileURLWithPath: res)
        p.standardInput = input
        p.standardOutput = out
        let logDir = fm.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/HostSecOps")
        try? fm.createDirectory(at: logDir, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        let log = logDir.appendingPathComponent("server.log")
        fm.createFile(atPath: log.path, contents: nil, attributes: [.posixPermissions: 0o600])
        if let h = try? FileHandle(forWritingTo: log) { p.standardError = h }
        p.terminationHandler = { [weak self] _ in
            DispatchQueue.main.async { self?.fail("本机服务已停止，请重新打开 App。日志：~/Library/Logs/HostSecOps/server.log") }
        }
        var buffer = Data(), loaded = false
        out.fileHandleForReading.readabilityHandler = { [weak self] h in
            let d = h.availableData
            if d.isEmpty { h.readabilityHandler = nil; return }
            if loaded { return }
            buffer.append(d)
            guard let end = buffer.firstIndex(of: 10),
                  let obj = try? JSONSerialization.jsonObject(with: Data(buffer[..<end])) as? [String: String],
                  let s = obj["url"], let url = URL(string: s) else { return }
            loaded = true
            DispatchQueue.main.async {
                self?.origin = "\(url.scheme!)://\(url.host!):\(url.port!)"
                self?.web.load(URLRequest(url: url))
            }
        }
        do { try p.run(); server = p } catch { fail("本机服务启动失败：\(error.localizedDescription)") }
    }

    private func fail(_ text: String) {
        let a = NSAlert()
        a.messageText = "无法继续"
        a.informativeText = text
        a.runModal()
        NSApp.terminate(nil)
    }

    // 只允许访问本机服务
    func webView(_ w: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        let s = action.request.url?.absoluteString ?? ""
        decisionHandler(s == "about:blank" || (!origin.isEmpty && s.hasPrefix(origin + "/")) ? .allow : .cancel)
    }

    func webView(_ w: WKWebView, runOpenPanelWith p: WKOpenPanelParameters, initiatedByFrame f: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = p.allowsMultipleSelection
        panel.beginSheetModal(for: window) { completionHandler($0 == .OK ? panel.urls : nil) }
    }

    func userContentController(_ c: WKUserContentController, didReceive m: WKScriptMessage) {
        guard let b = m.body as? [String: String], let name = b["name"], let s = b["data"], let data = Data(base64Encoded: s) else { return }
        let panel = NSSavePanel()
        panel.nameFieldStringValue = name
        panel.beginSheetModal(for: window) { r in
            guard r == .OK, let url = panel.url else { return }
            do { try data.write(to: url, options: .atomic) } catch { NSAlert(error: error).runModal() }
        }
    }

    // 有菜单，复制粘贴等快捷键才会生效
    private func buildMenu() {
        let bar = NSMenu()
        func add(_ title: String, _ items: [(String, Selector, String)]) {
            let top = NSMenuItem(), menu = NSMenu(title: title)
            items.forEach { menu.addItem(withTitle: $0.0, action: $0.1, keyEquivalent: $0.2) }
            top.submenu = menu
            bar.addItem(top)
        }
        add("App", [("隐藏", #selector(NSApplication.hide(_:)), "h"), ("退出", #selector(NSApplication.terminate(_:)), "q")])
        add("编辑", [("撤销", Selector(("undo:")), "z"), ("剪切", #selector(NSText.cut(_:)), "x"), ("拷贝", #selector(NSText.copy(_:)), "c"),
                   ("粘贴", #selector(NSText.paste(_:)), "v"), ("全选", #selector(NSText.selectAll(_:)), "a")])
        add("窗口", [("最小化", #selector(NSWindow.performMiniaturize(_:)), "m"), ("关闭", #selector(NSWindow.performClose(_:)), "w")])
        NSApp.mainMenu = bar
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ s: NSApplication) -> Bool { true }
    func applicationWillTerminate(_ n: Notification) {
        server?.terminationHandler = nil
        server?.terminate()
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
