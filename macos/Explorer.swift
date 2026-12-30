import AppKit
import SwiftUI
import WebKit

struct WorkspaceLink {
    enum Action: String { case reveal, code }
    let action: Action
    let id: String
    let token: String
}

@MainActor
final class ExplorerPage: NSObject, WKNavigationDelegate {
    static let origin = URL(string: "http://127.0.0.1:8000/")!
    let view = WKWebView()
    var onAttach: ((String) -> Void)?
    var onWorkspace: ((WorkspaceLink) -> Void)?

    static func workspaceLink(_ url: URL) -> WorkspaceLink? {
        guard isLocal(url), url.query == nil, url.fragment == nil,
              let match = url.path(percentEncoded: true).wholeMatch(of: #/^\/session-workspace\/(reveal|code)\/([0-9a-f]{32})\/([0-9a-f]{64})$/#),
              let action = WorkspaceLink.Action(rawValue: String(match.1))
        else { return nil }
        return WorkspaceLink(action: action, id: String(match.2), token: String(match.3))
    }

    static func attachmentID(_ url: URL) -> String? {
        guard isLocal(url), url.query == nil, url.fragment == nil,
              let match = url.path(percentEncoded: true).wholeMatch(of: #/^\/attach-session\/([0-9a-f]{32})$/#)
        else { return nil }
        return String(match.1)
    }

    override init() {
        super.init()
        view.configuration.userContentController.addUserScript(WKUserScript(
            source: "window.explorerNativeAttach = true; window.explorerNativeWorkspace = true",
            injectionTime: .atDocumentStart,
            forMainFrameOnly: true))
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
        // Only a top-level local link can request a native action.
        let id = Self.attachmentID(url)
        let workspace = Self.workspaceLink(url)
        if id != nil || workspace != nil {
            decisionHandler(.cancel)
            guard action.navigationType == .linkActivated, action.sourceFrame.isMainFrame,
                  action.targetFrame?.isMainFrame == true, let current = webView.url,
                  Self.isLocal(current) else { return }
            if let id { onAttach?(id) }
            if let workspace { onWorkspace?(workspace) }
            return
        }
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
    let openPreferences: () -> Void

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
                    Button("Preferences…", action: openPreferences)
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
    private(set) var page = ExplorerPage()
    private(set) var preferences: Preferences?
    private(set) var activity: ActivityMenu?
    private var preferencesWindow: NSWindow?
    private(set) var window: NSWindow!

    private let updates: AppUpdates

    init(server: ExplorerServer, defaults: UserDefaults = .standard) {
        self.server = server
        updates = AppUpdates(defaults: defaults)
        super.init()
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        installMenu()
        server.onActivity = { [weak self] snapshot in
            guard let self else { return }
            if let snapshot {
                self.activity?.update(snapshot)
            } else {
                self.activity?.remove()
                self.activity = nil
                if self.server.phase == .ready && self.server.settings.background {
                    self.activity = ActivityMenu(app: self, notify: self.server.settings.alerts)
                }
            }
        }
        let frame = NSScreen.main?.visibleFrame.size ?? NSSize(width: 1280, height: 800)
        let size = NSSize(width: min(1440, frame.width * 0.92), height: min(960, frame.height * 0.9))
        window = NSWindow(contentRect: NSRect(origin: .zero, size: size),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "Research Explorer"
        window.delegate = self
        window.isReleasedWhenClosed = false
        window.collectionBehavior = [.fullScreenPrimary]
        installContent()
        window.contentMinSize = NSSize(width: 720, height: 480)
        window.center()
        window.setFrameAutosaveName("ResearchExplorerWindow")
        showWindow()
        server.start()
        updates.checkAtLaunch()
    }

    private func installContent() {
        page.onAttach = { [weak self] id in self?.attachSession(id) }
        page.onWorkspace = { [weak self] link in self?.openWorkspace(link) }
        let view = ExplorerView(server: server, page: page) { [weak self] in self?.openPreferences() }
        let content = NSHostingView(rootView: view)
        content.sizingOptions = []
        window.contentView = content
    }

    @objc func openPreferences() { presentPreferences(add: false) }
    @objc private func addRepository() { presentPreferences(add: true) }

    private func presentPreferences(add: Bool) {
        if let panel = preferencesWindow {
            panel.makeKeyAndOrderFront(nil)
            if add { preferences?.chooseFolders() }
            return
        }
        let model = Preferences(server: server) { [weak self] settings in
            guard let self else { return }
            self.preferencesWindow?.close()
            // Drop the old WebKit session, including history for removed or renamed aliases.
            self.page.view.stopLoading()
            self.server.restart(settings: settings)
            self.page = ExplorerPage()
            self.installContent()
            self.showWindow()
        }
        let view = PreferencesView(model: model) { [weak self] in self?.preferencesWindow?.close() }
        let panel = NSWindow(contentViewController: NSHostingController(rootView: view))
        panel.title = "Preferences"
        panel.styleMask = [.titled, .closable]
        panel.isReleasedWhenClosed = false
        panel.delegate = self
        panel.center()
        preferences = model
        preferencesWindow = panel
        panel.makeKeyAndOrderFront(nil)
        model.reload(add: add)
    }

    func windowWillClose(_ notification: Notification) {
        if let closed = notification.object as? NSWindow, closed === preferencesWindow {
            preferences = nil
            preferencesWindow = nil
        }
    }

    @objc func showWindow() {
        if window.isMiniaturized { window.deminiaturize(nil) }
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func windowShouldClose(_ sender: NSWindow) -> Bool {
        if sender === preferencesWindow { return preferences?.busy != true }
        sender.orderOut(nil)
        return false
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showWindow()
        return false
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if preferences?.busy == true { return .terminateCancel }
        server.onActivity = nil
        activity?.remove()
        activity = nil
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
        updates.install(in: app)
        app.addItem(withTitle: "Preferences…", action: #selector(openPreferences), keyEquivalent: ",").target = self
        app.addItem(.separator())
        app.addItem(withTitle: "Hide Research Explorer", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        app.addItem(withTitle: "Quit Research Explorer", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let file = submenu("File")
        file.addItem(withTitle: "Add Repository…", action: #selector(addRepository), keyEquivalent: "o").target = self
        let edit = submenu("Edit")
        for (title, action, key) in [("Cut", "cut:", "x"), ("Copy", "copy:", "c"),
                                     ("Paste", "paste:", "v"), ("Select All", "selectAll:", "a")] {
            edit.addItem(withTitle: title, action: NSSelectorFromString(action), keyEquivalent: key)
        }
        let view = submenu("View")
        view.addItem(withTitle: "Back", action: #selector(back), keyEquivalent: "[").target = self
        view.addItem(withTitle: "Forward", action: #selector(forward), keyEquivalent: "]").target = self
        view.addItem(withTitle: "Reload", action: #selector(reload), keyEquivalent: "r").target = self
        let agent = submenu("Agent")
        let launch = agent.addItem(withTitle: "Open in Agent…", action: #selector(openInAgent), keyEquivalent: "a")
        launch.keyEquivalentModifierMask = [.command, .shift]
        launch.target = self
        agent.addItem(withTitle: "Attach to Session…", action: #selector(attachToSession), keyEquivalent: "").target = self
        agent.addItem(.separator())
        agent.addItem(withTitle: "Manage Sessions…", action: #selector(manageSessions), keyEquivalent: "").target = self
        let windows = submenu("Window")
        windows.addItem(withTitle: "Show Explorer", action: #selector(showWindow), keyEquivalent: "0").target = self
        windows.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windows.addItem(withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        NSApp.mainMenu = main
        NSApp.windowsMenu = windows
    }
}
