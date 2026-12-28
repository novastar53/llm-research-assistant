import AppKit

@main
@MainActor
struct ResearchExplorer {
    static func main() {
        let app = NSApplication.shared
        let bundle = Bundle.main
        let runtime = ExplorerRuntime(bundle: bundle)
        let config = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".config/scientist/repos.toml")
        let monitor = bundle.object(forInfoDictionaryKey: "ScientistMonitorRuns") as? Bool ?? false
        let server = ExplorerServer(runtime: runtime, config: config,
                                    monitor: monitor)
        let delegate = AppDelegate(server: server)
        app.delegate = delegate
        app.setActivationPolicy(.regular)
        withExtendedLifetime(delegate) { app.run() }
    }
}
