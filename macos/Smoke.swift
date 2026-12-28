// Alternate entry point compiled only for CI. Run the real window on a disposable checkout.
import AppKit
import WebKit

@main
@MainActor
struct Smoke {
    static func main() {
        let app = NSApplication.shared
        let bundle = Bundle.main
        let checkout = bundle.object(forInfoDictionaryKey: "ScientistCheckout") as! String
        let server = ExplorerServer(checkout: URL(fileURLWithPath: checkout),
                                    config: URL(fileURLWithPath: CommandLine.arguments[1]),
                                    monitor: bundle.object(forInfoDictionaryKey: "ScientistMonitorRuns") as! Bool)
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
                _ = delegate.applicationShouldHandleReopen(NSApp, hasVisibleWindows: false)
                precondition(window.isVisible && page.window === window)
                precondition(page.url?.path == "/repos/lab")
                print("Verified WebKit, repository routing, monitoring, close and reopen")
                NSApp.terminate(nil)
            }
        }
    }
}
