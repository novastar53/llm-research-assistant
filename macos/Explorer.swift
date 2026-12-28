import AppKit
import SwiftUI
import WebKit

@MainActor
final class ExplorerPage: NSObject, WKNavigationDelegate {
    static let origin = URL(string: "http://127.0.0.1:8000/")!
    let view = WKWebView()

    override init() {
        super.init()
        view.navigationDelegate = self
        view.allowsBackForwardNavigationGestures = true
    }

    static func isLocal(_ url: URL) -> Bool {
        url.scheme == origin.scheme && url.host == origin.host && url.port == origin.port
            && url.user == nil && url.password == nil
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { return decisionHandler(.cancel) }
        if Self.isLocal(url), action.targetFrame?.isMainFrame == true {
            return decisionHandler(.allow)
        }
        decisionHandler(.cancel)
        guard action.navigationType == .linkActivated else { return }
        if Self.isLocal(url) {
            // Links that would open a second tab stay in the same agent session.
            webView.load(action.request)
        } else if ["https", "http"].contains(url.scheme ?? ""), url.host != nil {
            NSWorkspace.shared.open(url)
        }
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        webView.reload()
    }
}

@MainActor
struct Browser: NSViewRepresentable {
    let page: ExplorerPage

    func makeNSView(context: Context) -> WKWebView {
        page.view.load(URLRequest(url: ExplorerPage.origin))
        return page.view
    }

    func updateNSView(_ view: WKWebView, context: Context) {}
}

@MainActor
struct ExplorerView: View {
    @ObservedObject var server: ExplorerServer
    let page: ExplorerPage

    var body: some View {
        switch server.phase {
        case .ready:
            Browser(page: page)
        case .starting:
            ProgressView("Opening Research Explorer…")
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        case .chooseRepository:
            VStack(spacing: 16) {
                Image(nsImage: NSApp.applicationIconImage).resizable().frame(width: 104, height: 104)
                Text("Open your research").font(.title.bold())
                Text("Choose a local Git repository. The app will remember it next time.")
                Button("Choose Repository…") { server.chooseRepository() }
                    .keyboardShortcut(.defaultAction)
            }.frame(maxWidth: .infinity, maxHeight: .infinity)
        case .failed(let message):
            VStack(spacing: 16) {
                Image(systemName: "exclamationmark.triangle").font(.largeTitle).foregroundColor(.orange)
                Text("Explorer couldn’t start").font(.title2.bold())
                Text(message).textSelection(.enabled).multilineTextAlignment(.center).frame(maxWidth: 460)
                HStack {
                    if !server.usesConfig {
                        Button("Choose Repository…") { server.chooseRepository() }
                    }
                    Button("Try Again") { server.start() }.keyboardShortcut(.defaultAction)
                }
            }.frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    let server: ExplorerServer
    let page = ExplorerPage()
    private(set) var window: NSWindow!

    init(server: ExplorerServer) {
        self.server = server
        super.init()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        installMenu()
        let frame = NSScreen.main?.visibleFrame.size ?? NSSize(width: 1280, height: 800)
        let size = NSSize(width: min(1440, frame.width * 0.92), height: min(960, frame.height * 0.9))
        window = NSWindow(contentRect: NSRect(origin: .zero, size: size),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "Research Explorer"
        window.delegate = self
        window.isReleasedWhenClosed = false
        window.collectionBehavior = [.fullScreenPrimary]
        let content = NSHostingView(rootView: ExplorerView(server: server, page: page))
        content.sizingOptions = []
        window.contentView = content
        window.contentMinSize = NSSize(width: 720, height: 480)
        window.center()
        window.setFrameAutosaveName("ResearchExplorerWindow")
        showWindow()
        server.start()
    }

    @objc private func showWindow() {
        if window.isMiniaturized { window.deminiaturize(nil) }
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        sender.orderOut(nil)
        return false
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showWindow()
        return false
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        page.view.stopLoading()
        window.orderOut(nil)
        let stopping = server.stop { sender.reply(toApplicationShouldTerminate: true) }
        return stopping ? .terminateLater : .terminateNow
    }

    @objc private func reload() { if server.phase == .ready { page.view.reload() } }
    @objc private func back() { page.view.goBack() }
    @objc private func forward() { page.view.goForward() }

    private func installMenu() {
        let main = NSMenu()
        func submenu(_ title: String) -> NSMenu {
            let item = NSMenuItem()
            main.addItem(item)
            let menu = NSMenu(title: title)
            item.submenu = menu
            return menu
        }
        let app = submenu("Research Explorer")
        app.addItem(withTitle: "Hide Research Explorer", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        app.addItem(withTitle: "Quit Research Explorer", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let edit = submenu("Edit")
        for (title, action, key) in [("Cut", "cut:", "x"), ("Copy", "copy:", "c"),
                                     ("Paste", "paste:", "v"), ("Select All", "selectAll:", "a")] {
            edit.addItem(withTitle: title, action: NSSelectorFromString(action), keyEquivalent: key)
        }
        let view = submenu("View")
        view.addItem(withTitle: "Back", action: #selector(back), keyEquivalent: "[").target = self
        view.addItem(withTitle: "Forward", action: #selector(forward), keyEquivalent: "]").target = self
        view.addItem(withTitle: "Reload", action: #selector(reload), keyEquivalent: "r").target = self
        let windows = submenu("Window")
        windows.addItem(withTitle: "Show Explorer", action: #selector(showWindow), keyEquivalent: "0").target = self
        windows.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windows.addItem(withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        NSApp.mainMenu = main
        NSApp.windowsMenu = windows
    }
}
