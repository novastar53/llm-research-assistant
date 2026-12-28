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
        let delegate = AppDelegate(server: server)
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
            guard let activity = delegate.activity, let snapshot = activity.snapshot else {
                return check(delegate)
            }
            precondition(snapshot.unavailable && snapshot.alert == nil)
            let page = delegate.page.view
            let script = """
                location.pathname === '/repos/lab' &&
                document.querySelector('h1')?.textContent === 'Research Explorer' &&
                document.querySelector('.repository-name')?.textContent.trim() === 'lab' &&
                [...document.querySelectorAll('button')].some(button => button.textContent.trim() === 'Runs')
                """
            page.evaluateJavaScript(script) { value, error in
                if let error { print(error) }
                guard value as? Bool == true else { return check(delegate) }
                let window = delegate.window!
                precondition(window.isVisible && page.window === window)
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
        }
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
                print("Preferences saved, second repository active, run monitoring disabled")
                NSApp.terminate(nil)
            }
        }
    }
}
