import AppKit
import UserNotifications
import WebKit

struct RunActivity: Decodable {
    let alias: String
    let experiment_id: String
    let source_commit: String
    let run_id: String
    let state: String

    var label: String {
        [alias, experiment_id, run_id].filter { !$0.isEmpty }.joined(separator: " · ")
    }

    @MainActor var url: URL {
        var url = ExplorerPage.origin
        if !alias.isEmpty {
            url.appendPathComponent("repos")
            url.appendPathComponent(alias)
        }
        url.appendPathComponent("experiments")
        url.appendPathComponent(experiment_id)
        url.append(queryItems: [URLQueryItem(name: "commit", value: source_commit)])
        return url
    }
}

struct ActivitySnapshot: Decodable {
    let count: Int
    let active: [RunActivity]
    let finished: [RunActivity]
    let completed: Int
    let failed: Int
    let partial: Bool
    let unavailable: Bool

    var alert: (String, String)? {
        guard let first = finished.first else { return nil }
        if completed + failed == 1 {
            return (failed == 1 ? "Run failed" : "Run completed", first.label)
        }
        return ("Research Explorer", "\(completed) completed, \(failed) failed")
    }
}

@MainActor
final class ActivityMenu: NSObject, NSMenuDelegate, UNUserNotificationCenterDelegate {
    private let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    private weak var app: AppDelegate?
    private var expiry: Timer?
    private var checked: Date?
    private var notificationsBlocked = false
    private let notify: Bool
    private(set) var snapshot: ActivitySnapshot?

    init(app: AppDelegate, notify: Bool) {
        self.app = app
        self.notify = notify
        super.init()
        item.button?.image = NSImage(systemSymbolName: "flask", accessibilityDescription: "Research Explorer")
        item.button?.imagePosition = .imageLeading
        item.button?.toolTip = "Research Explorer · Active runs"
        item.button?.title = " …"
        let menu = NSMenu()
        menu.delegate = self
        item.menu = menu
        if notify {
            let center = UNUserNotificationCenter.current()
            center.delegate = self
            center.requestAuthorization(options: [.alert]) { [weak self] allowed, _ in
                DispatchQueue.main.async { self?.notificationsBlocked = !allowed }
            }
        }
    }

    func remove() {
        expiry?.invalidate()
        NSStatusBar.system.removeStatusItem(item)
        if notify { UNUserNotificationCenter.current().delegate = nil }
    }

    func update(_ value: ActivitySnapshot) {
        checked = Date()
        snapshot = value
        item.button?.title = value.unavailable ? " ?" : " \(value.count)" + (value.partial ? "+" : "")
        expiry?.invalidate()
        expiry = Timer.scheduledTimer(withTimeInterval: 90, repeats: false) { [weak self] _ in
            DispatchQueue.main.async {
                self?.snapshot = nil
                self?.item.button?.title = " ?"
            }
        }
        guard notify, let (title, body) = value.alert else { return }
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        let request = UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil)
        UNUserNotificationCenter.current().add(request) { [weak self] error in
            let blocked = error != nil
            DispatchQueue.main.async { self?.notificationsBlocked = blocked }
        }
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .list])
    }

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        func info(_ text: String) {
            menu.addItem(withTitle: text, action: nil, keyEquivalent: "").isEnabled = false
        }
        if let snapshot, !snapshot.unavailable {
            info("\(snapshot.count) active run" + (snapshot.count == 1 ? "" : "s"))
            for run in snapshot.active {
                let row = menu.addItem(withTitle: "\(run.label)  ·  \(run.state)",
                                       action: #selector(openRun(_:)), keyEquivalent: "")
                row.target = self
                row.representedObject = run.url
            }
            if snapshot.count > snapshot.active.count {
                info("And \(snapshot.count - snapshot.active.count) more")
            }
            if snapshot.partial { info("Partial count · Some runs could not be checked") }
        } else {
            info(checked == nil ? "Checking runs…" : "Run status unavailable")
        }
        if let checked { info("Last check " + checked.formatted(date: .omitted, time: .standard)) }
        if notificationsBlocked { info("Check System Settings → Notifications") }
        menu.addItem(.separator())
        menu.addItem(withTitle: "Show Explorer", action: #selector(AppDelegate.showWindow), keyEquivalent: "").target = app
        menu.addItem(withTitle: "Preferences…", action: #selector(AppDelegate.openPreferences), keyEquivalent: "").target = app
        menu.addItem(.separator())
        menu.addItem(withTitle: "Quit Research Explorer", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "").target = NSApp
    }

    @objc private func openRun(_ sender: NSMenuItem) {
        guard let app, app.activity === self, let url = sender.representedObject as? URL else { return }
        app.showWindow()
        app.page.view.load(URLRequest(url: url))
    }
}
