// Alternate entry point compiled only for CI. Run the real window on a disposable checkout.
import AppKit
import WebKit

@main
@MainActor
struct Smoke {
    static func main() {
        let app = NSApplication.shared
        let bundle = Bundle.main
        let runtime = ExplorerRuntime(bundle: bundle)
        let defaults = UserDefaults(suiteName: "smoke-" + UUID().uuidString)!
        precondition(runtime.bundled == CommandLine.arguments.contains("--bundled"))
        if runtime.bundled {
            precondition(bundle.object(forInfoDictionaryKey: "ScientistMonitorRuns") as? Bool == false)
            precondition(runtime.installationError == nil)
            defaults.set(true, forKey: "MonitorRuns")
        }
        let initial = RunSettings(defaults: defaults, monitorDefault: true)
        precondition(initial.monitor && !initial.background && !initial.alerts)
        defaults.set(true, forKey: "BackgroundRuns")
        let server = ExplorerServer(runtime: runtime,
                                    config: URL(fileURLWithPath: CommandLine.arguments[1]),
                                    monitor: bundle.object(forInfoDictionaryKey: "ScientistMonitorRuns") as! Bool, defaults: defaults)
        verifyUpdates(defaults)
        let delegate = AppDelegate(server: server, defaults: defaults)
        app.delegate = delegate
        app.setActivationPolicy(.regular)

        precondition(ExplorerPage.isLocal(ExplorerPage.origin))
        for address in ["http://127.0.0.1:8001/", "https://example.org", "file:///tmp/test",
                        "http://name@127.0.0.1:8000/", "http://127.0.0.1.example.org:8000/"] {
            precondition(!ExplorerPage.isLocal(URL(string: address)!))
        }

        DispatchQueue.main.asyncAfter(deadline: .now() + 60) {
            fatalError("Timed out waiting for the Explorer UI or server shutdown")
        }
        check(delegate)
        app.run()
    }

    static func check(_ delegate: AppDelegate) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) {
            if case .failed(let reason) = delegate.server.phase { fatalError(reason) }
            guard delegate.server.phase == .ready else { return check(delegate) }
            let menu = NSApp.mainMenu?.items.first?.submenu
            precondition(menu?.item(withTitle: "About Research Explorer") != nil)
            precondition(menu?.item(withTitle: "Check for Updates…") != nil)
            precondition(menu?.item(withTitle: "Check for Updates at Launch")?.state == .off)
            guard let activity = delegate.activity, let snapshot = activity.snapshot else {
                return check(delegate)
            }
            precondition(snapshot.unavailable && snapshot.alert == nil)
            let page = delegate.page.view
            let script = """
                location.pathname === '/repos/lab' &&
                window.explorerNativeAttach === true &&
                window.explorerNativeWorkspace === true &&
                typeof window.startResearchSession === 'function' &&
                document.querySelector('h1')?.textContent === 'Research Explorer' &&
                document.querySelector('.repository-name')?.textContent.trim() === 'lab' &&
                [...document.querySelectorAll('button')].some(button => button.textContent.trim() === 'Runs')
                """
            page.evaluateJavaScript(script) { value, error in
                if let error { print(error) }
                guard value as? Bool == true else { return check(delegate) }
                let window = delegate.window!
                precondition(window.isVisible && page.window === window)
                Task { @MainActor in
                    let id = try! await delegate.startResearchSession(.codex, in: delegate.activeRepository!)
                    let (saved, repository) = try! await delegate.detachedSession(id)
                    precondition(saved.id == id && saved.revision == 1 && repository == delegate.activeRepository)
                    let link = ExplorerPage.origin.appendingPathComponent("attach-session/" + id)
                    precondition(ExplorerPage.attachmentID(link) == id)
                    precondition(ExplorerPage.attachmentID(URL(string: "https://example.org/attach-session/" + id)!) == nil)
                    precondition(ExplorerPage.attachmentID(link.appendingPathComponent("extra")) == nil)
                    try! verifyAgentLaunch(delegate, session: id, revision: saved.revision)
                    delegate.attachToSession()
                    checkSessions(delegate, activity, page, window, id)
                }
            }
        }
    }

    static func checkSessions(_ delegate: AppDelegate, _ activity: ActivityMenu, _ page: WKWebView,
                              _ window: NSWindow, _ id: String) {
        let script = """
            (() => {
              const panel = document.querySelector('dialog.sessions[open]')
              if (!panel?.querySelector('input[type=checkbox]')?.checked ||
                  !panel.querySelector('a[href="/attach-session/\(id)"]')) return false
              const reveal = panel.querySelector('a[href^="/session-workspace/reveal/\(id)/"]')
              const code = panel.querySelector('a[href^="/session-workspace/code/\(id)/"]')
              if (!reveal || !code || code.href !== reveal.href.replace('/reveal/', '/code/')) return false
              panel.querySelector('[aria-label="Dismiss sessions"]').click()
              return reveal.href
            })()
            """
        page.evaluateJavaScript(script) { value, error in
            precondition(error == nil)
            if let href = value as? String {
                let url = URL(string: href)!
                let link = ExplorerPage.workspaceLink(url)!
                precondition(link.id == id && link.action == .reveal)
                let code = URL(string: href.replacingOccurrences(of: "/reveal/", with: "/code/"))!
                precondition(ExplorerPage.workspaceLink(code)?.action == .code)
                precondition(ExplorerPage.workspaceLink(URL(string: "https://example.com" + url.path)!) == nil)
                precondition(ExplorerPage.workspaceLink(URL(string: href + "?path=/tmp")!) == nil)
                precondition(ExplorerPage.workspaceLink(url.appendingPathComponent("extra")) == nil)
                Task { @MainActor in
                    let folder = try! await delegate.verifiedWorkspace(link)
                    precondition(folder.path == delegate.activeRepository?.path)
                    let stale = WorkspaceLink(action: .code, id: id, token: String(repeating: "0", count: 64))
                    let rejected = try? await delegate.verifiedWorkspace(stale)
                    precondition(rejected == nil)
                    continueSmoke(delegate, activity, page, window)
                }
            } else {
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.1) {
                    checkSessions(delegate, activity, page, window, id)
                }
            }
        }
    }

    static func continueSmoke(_ delegate: AppDelegate, _ activity: ActivityMenu, _ page: WKWebView, _ window: NSWindow) {
        window.performClose(nil)
        precondition(!window.isVisible)
        verifyActivity(activity, delegate)

        _ = delegate.applicationShouldHandleReopen(NSApp, hasVisibleWindows: false)
        precondition(window.isVisible && page.window === window)
        precondition(page.url?.path == "/repos/lab")
        print("Verified WebKit, repository routing, monitoring, close and reopen")
        delegate.openPreferences()
        edit(delegate)
    }

    static func verifyActivity(_ activity: ActivityMenu, _ delegate: AppDelegate) {
        let sha = String(repeating: "a", count: 40)
        let run = RunActivity(alias: "lab", experiment_id: "trial", source_commit: sha,
                              run_id: "trial-1", state: "running")
        let done = RunActivity(alias: "", experiment_id: "trial", source_commit: sha,
                               run_id: "trial-2", state: "failed")
        precondition(done.url.path == "/experiments/trial")
        let snapshot = ActivitySnapshot(count: 1, active: [run], finished: [done],
                                        completed: 0, failed: 1, partial: true, unavailable: false)
        precondition(snapshot.alert?.0 == "Run failed" && snapshot.alert?.1 == "trial · trial-2")
        activity.update(snapshot)  // Alerts are disabled. No macOS prompt in CI.
        let menu = NSMenu()
        activity.menuNeedsUpdate(menu)
        precondition(menu.items.contains { $0.title.hasPrefix("Partial count") })
        precondition(menu.items[1].title.contains("lab · trial · trial-1"))
        precondition((menu.items[1].representedObject as? URL)?.absoluteString ==
            "http://127.0.0.1:8000/repos/lab/experiments/trial?commit=" + sha)
        precondition(delegate.activity === activity)
        print("Verified private activity pipe, partial menu, source link and alert formatting")
    }

    static func edit(_ delegate: AppDelegate) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) {
            guard let model = delegate.preferences else { fatalError("Missing preferences") }
            if model.busy { return edit(delegate) }
            if let error = model.error { fatalError(error) }
            precondition(model.rows.map { $0.alias } == ["lab"] && model.settings.monitor && !model.canSave)
            precondition(model.settings.background && !model.settings.alerts)
            model.showingAgents = true
            checkIntegration(delegate)
        }
    }

    static func checkIntegration(_ delegate: AppDelegate) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
            guard let model = delegate.preferences else { fatalError("Missing preferences") }
            if let error = model.agentError { fatalError(error) }
            guard let status = model.agents, !model.busy else { return checkIntegration(delegate) }
            precondition(Set(status.links.keys) == ["cli", "codex", "claude"])
            precondition(!model.canSave)
            model.showingAgents = false
            print("Verified Agent Integration tab and read-only status")
            model.settings.alerts = true
            precondition(model.canSave)
            model.append(URL(fileURLWithPath: CommandLine.arguments[2]))
            model.rows[1].alias = "second"
            model.makeDefault(model.rows[1].id)
            model.settings.monitor = false
            precondition(!model.settings.background && !model.settings.alerts)
            precondition(model.canSave)
            model.save()
            verifyRestart(delegate)
        }
    }

    static func verifyRestart(_ delegate: AppDelegate) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) {
            if let error = delegate.preferences?.error { fatalError(error) }
            if case .failed(let reason) = delegate.server.phase { fatalError(reason) }
            guard delegate.preferences == nil, delegate.server.phase == .ready else {
                return verifyRestart(delegate)
            }
            let script = """
                location.pathname === '/repos/second' &&
                document.querySelector('.repository-picker') !== null &&
                [...document.querySelectorAll('button')].some(button => button.textContent.trim() === 'Health') &&
                ![...document.querySelectorAll('button')].some(button => button.textContent.trim() === 'Runs')
                """
            delegate.page.view.evaluateJavaScript(script) { value, _ in
                guard value as? Bool == true else { return verifyRestart(delegate) }
                precondition(!delegate.server.settings.monitor && delegate.activity == nil)
                precondition(delegate.activeRepository?.alias == "second")
                precondition(delegate.activeRepository?.path == delegate.server.repositories["second"])
                print("Preferences saved, second repository active, run monitoring disabled")
                NSApp.terminate(nil)
            }
        }
    }
}

extension Smoke {
    static func verifyUpdates(_ defaults: UserDefaults) {
        let version = ReleaseVersion("10.0.2")!
        precondition(version > ReleaseVersion("9.99.99")!)
        precondition(ReleaseVersion("1.10.0")! > ReleaseVersion("1.9.99")!)
        precondition(ReleaseVersion("1.0.11")! > ReleaseVersion("1.0.2")!)
        for invalid in ["01.2.3", "1.0", "1.2.3-rc", "-1.2.3", "1.2.3/other", "1..3", "1.2.9999999999"] {
            precondition(ReleaseVersion(invalid) == nil)
        }
        let name = "Research-Explorer-\(ExplorerRelease.architecture).dmg"
        let asset: [String: Any] = ["name": name, "state": "uploaded", "size": 32,
                                    "browser_download_url": "https://example.org/unsafe"]
        let valid: [String: Any] = ["tag_name": "v10.0.2", "body": "Release notes", "draft": false,
                                    "prerelease": false, "assets": [asset]]
        func decode(_ changes: [String: Any]) -> ExplorerRelease? {
            let object = valid.merging(changes) { _, new in new }
            return try? ExplorerRelease.decode(JSONSerialization.data(withJSONObject: object))
        }
        let release = decode([:])!
        precondition(release.version == version && release.notes == "Release notes")
        precondition(release.download.absoluteString == "\(ExplorerRelease.releases)/download/v10.0.2/\(name)")
        precondition(release.page.absoluteString == "\(ExplorerRelease.releases)/tag/v10.0.2")
        precondition(decode(["draft": true]) == nil && decode(["prerelease": true]) == nil)
        precondition(decode(["tag_name": "10.0.2"]) == nil && decode(["tag_name": "v10.0.2-rc"]) == nil)
        for change: [String: Any] in [["name": "wrong.dmg"], ["state": "open"], ["size": 0]] {
            precondition(decode(["assets": [asset.merging(change) { _, new in new }]]) == nil)
        }

        let updates = AppUpdates(defaults: defaults)
        let item = NSMenuItem()
        let now = Date()
        precondition(!updates.scheduleLaunchCheck(now: now))
        updates.toggle(item)
        precondition(updates.scheduleLaunchCheck(now: now))
        let reopened = AppUpdates(defaults: defaults)
        precondition(!reopened.scheduleLaunchCheck(now: now.addingTimeInterval(86399)))
        precondition(reopened.scheduleLaunchCheck(now: now.addingTimeInterval(86400)))
        let installed = ReleaseVersion(Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as! String)!
        let newer = ReleaseVersion("\(installed.major + 1).0.0")!
        precondition(!updates.recordAnnouncement(installed, manual: false))
        precondition(updates.recordAnnouncement(newer, manual: false))
        precondition(!reopened.recordAnnouncement(newer, manual: false))
        precondition(reopened.recordAnnouncement(newer, manual: true))
        updates.toggle(item)
        precondition(!updates.scheduleLaunchCheck(now: now.addingTimeInterval(172800)))
        print("Verified stable release selection, architecture, download links and update preferences")
    }
}

extension Smoke {
    static func verifyAgentLaunch(_ delegate: AppDelegate, session: String, revision: Int) throws {
        let controls = AgentLaunchControls()
        precondition(controls.options.workspace == "auto" && controls.options.valid)
        controls.workspace.selectItem(at: 2)
        controls.changeWorkspace()
        precondition(controls.experiment.isEnabled && !controls.options.valid)
        controls.experiment.stringValue = "study\ninvalid"
        precondition(!controls.options.valid)
        controls.experiment.stringValue = "01-neuron-ablation"
        precondition(controls.options.valid && controls.options.experiment == "01-neuron-ablation")
        controls.workspace.selectItem(at: 1)
        controls.changeWorkspace()
        precondition(controls.options.workspace == "repository" && controls.options.experiment.isEmpty)
        controls.workspace.selectItem(at: 0)
        controls.changeWorkspace()
        precondition(controls.options.instructions && controls.options.briefing)
        controls.skill.state = .off
        precondition(!controls.options.instructions && controls.options.briefing)
        controls.skill.state = .on
        controls.briefing.state = .off
        precondition(controls.options.instructions && !controls.options.briefing)
        controls.briefing.state = .on
        let menus = NSApp.mainMenu!.items.compactMap { $0.submenu }
        let menu = menus.first { $0.title == "Agent" }!
        let launch = menu.item(withTitle: "Open in Agent…")!
        precondition(launch.action == #selector(AppDelegate.openInAgent))
        precondition(launch.keyEquivalent == "a" && launch.keyEquivalentModifierMask == [.command, .shift])
        precondition(menu.item(withTitle: "Attach to Session…")?.action == #selector(AppDelegate.attachToSession))
        precondition(menu.item(withTitle: "Manage Sessions…")?.action == #selector(AppDelegate.manageSessions))
        precondition(menus.first { $0.title == "File" }?.item(withTitle: "Open in Agent…") == nil)
        precondition(!delegate.window.titlebarAccessoryViewControllers.contains {
            ($0.view as? NSButton)?.action == #selector(AppDelegate.openInAgent)
        })
        let repo = delegate.activeRepository!
        precondition(repo.alias == "lab" && repo.available)
        let configured = ["lab": repo.path]
        func resolve(_ route: String, _ map: [String: String]) -> AgentRepository? {
            AgentRepository(url: URL(string: route, relativeTo: ExplorerPage.origin)?.absoluteURL, repositories: map)
        }
        precondition(resolve("/repos/lab/experiments/test?file=foo", configured) == repo)
        precondition(resolve("/experiments/test", ["": repo.path])?.path == repo.path)
        precondition(resolve("/", ["": repo.path])?.path == repo.path)
        for invalid in ["/", "/repos/other", "/repos/lab/api", "/repos/lab%2Fother",
                        "https://example.org/repos/lab", "http://127.0.0.1:8001/repos/lab"] {
            precondition(resolve(invalid, configured) == nil)
        }
        precondition(resolve("/repos/lab", ["lab": "relative"]) == nil)
        precondition(resolve("/repos/lab", ["lab": "/invalid\npath"]) == nil)

        let files = FileManager.default
        let tools = files.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try files.createDirectory(at: tools, withIntermediateDirectories: false)
        defer { try? files.removeItem(at: tools) }
        let resources = Bundle.main.bundleURL.appendingPathComponent("Contents/Resources")
        let config = tools.appendingPathComponent(".config/scientist")
        try files.createDirectory(at: config, withIntermediateDirectories: true)
        try files.copyItem(at: URL(fileURLWithPath: CommandLine.arguments[1]),
                           to: config.appendingPathComponent("repos.toml"))
        let state = ProcessInfo.processInfo.environment["XDG_STATE_HOME"]
            ?? files.homeDirectoryForCurrentUser.appendingPathComponent(".local/state").path
        for agent in LocalAgent.allCases {
            let stub = tools.appendingPathComponent(agent.rawValue)
            let script = """
            #!/bin/sh
            set -eu
            [ "$#" = 3 ]
            case "$3" in *"scientist context"*) ;; *) exit 1 ;; esac
            [ "$SCIENTIST_SESSION" = "$SESSION" ]
            [ "$SCIENTIST_OWNER_SESSION" = "$SESSION" ]
            [ "$SCIENTIST_WORKSPACE_MODE" = repository ]
            [ "$PWD" = "$EXPECTED" ]
            [ "$(command -v scientist)" = "$CLI" ]
            [ "$SCIENTIST_CLI" = "$CLI" ]
            "$SCIENTIST_CLI" workspace --help >/dev/null
            """
            try Data(script.utf8).write(to: stub)
            try files.setAttributes([.posixPermissions: 0o700], ofItemAtPath: stub.path)
            let command = try repo.prepare(agent, resources: resources, session: session, revision: revision, options: controls.options)
            let process = Process()
            process.executableURL = command
            process.environment = ["HOME": tools.path, "XDG_STATE_HOME": state, "SESSION": session, "PATH": tools.path, "EXPECTED": repo.path,
                                   "CLI": resources.appendingPathComponent("Agent/scientist").path]
            try process.run()
            process.waitUntilExit()
            precondition(process.terminationStatus == 0 && !files.fileExists(atPath: command.path))
        }
        print("Verified Open in Agent controls, routing and both packaged launchers with stand-in CLIs")
    }
}
