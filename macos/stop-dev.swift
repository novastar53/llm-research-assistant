// Quit only this checkout's app. Other installations share the same bundle ID.
import AppKit

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(1)
}

let target = URL(fileURLWithPath: CommandLine.arguments[1]).resolvingSymlinksInPath()
let apps = NSRunningApplication.runningApplications(withBundleIdentifier: "com.vikrampawar.ResearchExplorer")
guard apps.allSatisfy({ $0.bundleURL?.resolvingSymlinksInPath().path == target.path }) else {
    fail("Quit the other copy of Research Explorer before restarting this checkout.")
}
for app in apps where !app.isTerminated {
    guard app.terminate() else { fail("Could not request termination. Quit Research Explorer manually.") }
}
let deadline = Date().addingTimeInterval(15)
while apps.contains(where: { !$0.isTerminated }) {
    if Date() >= deadline { fail("Research Explorer is still running. Finish pending work and quit it.") }
    RunLoop.current.run(until: Date().addingTimeInterval(0.05))
}
