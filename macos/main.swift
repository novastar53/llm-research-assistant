import AppKit

let app = NSApplication.shared
let bundle = Bundle.main
let checkout = bundle.object(forInfoDictionaryKey: "ScientistCheckout") as! String
let config = FileManager.default.homeDirectoryForCurrentUser
    .appendingPathComponent(".config/scientist/repos.toml")
let server = ExplorerServer(checkout: URL(fileURLWithPath: checkout), config: config,
                            monitor: bundle.object(forInfoDictionaryKey: "ScientistMonitorRuns") as? Bool ?? false)
let delegate = AppDelegate(server: server)
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
