import AppKit
import Combine
import Darwin

struct RunSettings: Equatable {
    var monitor: Bool {
        didSet { if !monitor { background = false } }
    }
    var background: Bool {
        didSet { if !background { alerts = false } }
    }
    var alerts: Bool

    init(defaults: UserDefaults, monitorDefault: Bool) {
        monitor = defaults.object(forKey: "MonitorRuns") as? Bool ?? monitorDefault
        background = monitor && defaults.bool(forKey: "BackgroundRuns")
        alerts = background && defaults.bool(forKey: "RunAlerts")
    }
}

/// All state changes happen on the main thread, including process callbacks.
@MainActor
final class ExplorerServer: ObservableObject {
    enum Phase: Equatable {
        case chooseRepository
        case starting
        case ready
        case failed(String)
    }

    var onActivity: ((ActivitySnapshot?) -> Void)?
    @Published private(set) var phase = Phase.starting {
        didSet { onActivity?(nil) }
    }
    private var child: Process?
    private var lifetime: Pipe?
    private var onStopped: (() -> Void)?
    private var timedOut = false
    private let checkout: URL
    let config: URL
    private let defaults: UserDefaults
    private(set) var settings: RunSettings
    var standalone: String? { defaults.string(forKey: "StandaloneRepository") }

    init(checkout: URL, config: URL, monitor: Bool, defaults: UserDefaults = .standard) {
        self.checkout = checkout
        self.config = config
        self.defaults = defaults
        settings = RunSettings(defaults: defaults, monitorDefault: monitor)
    }

    var usesConfig: Bool { FileManager.default.fileExists(atPath: config.path) }

    func chooseRepository() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.prompt = "Open Repository"
        guard panel.runModal() == .OK, let url = panel.url else { return }
        defaults.set(url.path, forKey: "StandaloneRepository")
        start()
    }

    func pythonProcess(_ arguments: [String]) -> Process {
        let process = Process()
        process.executableURL = checkout.appendingPathComponent(".venv/bin/python")
        process.currentDirectoryURL = checkout
        process.arguments = arguments
        var env = ProcessInfo.processInfo.environment
        // Finder launches do not source shell profiles. Never load a project .env.
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        env["PATH"] = [checkout.path + "/.venv/bin", home + "/.local/bin",
                       "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin",
                       "/usr/sbin", "/sbin"].joined(separator: ":")
        env.removeValue(forKey: "RUNPOD_API_KEY")
        process.environment = env

        return process
    }

    func restart(settings: RunSettings) {
        if settings.monitor != self.settings.monitor {
            defaults.set(settings.monitor, forKey: "MonitorRuns")
        }
        defaults.set(settings.background, forKey: "BackgroundRuns")
        defaults.set(settings.alerts, forKey: "RunAlerts")
        self.settings = settings
        phase = .starting
        let stopping = stop { [weak self] in self?.start() }
        if !stopping { start() }
    }

    func start() {
        guard child == nil else { return }
        let python = checkout.appendingPathComponent(".venv/bin/python")
        guard FileManager.default.isExecutableFile(atPath: python.path) else {
            phase = .failed("The Scientist installation is missing at \(checkout.path). Restore its virtual environment or rebuild this app from the new checkout.")
            return
        }
        var arguments = ["-I", "-m", "scientist.desktop", "--frontend",
                         checkout.appendingPathComponent("frontend/dist").path]
        if usesConfig {
            arguments += ["--repos", config.path]
        } else if let repo = standalone {
            arguments += ["--repo", repo]
        } else {
            phase = .chooseRepository
            return
        }
        if settings.monitor { arguments.append("--monitor-runs") }
        let watch = settings.background && settings.monitor
        if watch { arguments.append("--watch-runs") }

        let process = pythonProcess(arguments)
        let input = Pipe()
        let output = Pipe()
        process.standardInput = input
        process.standardOutput = output
        process.standardError = FileHandle.standardError
        process.terminationHandler = { [weak self] stopped in
            DispatchQueue.main.async { self?.didExit(stopped) }
        }
        phase = .starting
        timedOut = false
        do {
            try process.run()
        } catch {
            phase = .failed("Could not launch Scientist. \(error.localizedDescription)")
            return
        }
        child = process
        lifetime = input

        // A single byte from our child establishes readiness after it owns the socket.
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let signal = try? output.fileHandleForReading.read(upToCount: 1)
            guard signal == Data("R".utf8) else { return }
            DispatchQueue.main.async {
                guard let self, self.child === process, process.isRunning,
                      !self.timedOut, self.onStopped == nil else { return }
                self.phase = .ready
            }
            guard watch else { return }
            // The child writes a compact JSON line per check on its private readiness pipe.
            var buffer = Data()
            while true {
                let data = output.fileHandleForReading.availableData
                if data.isEmpty { return }
                buffer.append(data)
                guard buffer.count <= 128 * 1024 else { return }
                while let end = buffer.firstIndex(of: 10) {
                    let packet = try? JSONDecoder().decode(ActivitySnapshot.self, from: buffer[..<end])
                    buffer.removeSubrange(...end)
                    guard let packet else { continue }
                    DispatchQueue.main.async {
                        guard let self, self.child === process, self.phase == .ready,
                              self.onStopped == nil, process.isRunning else { return }
                        self.onActivity?(packet)
                    }
                }
            }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 30) { [weak self, weak process] in
            guard let self, let process, self.child === process, self.phase == .starting else { return }
            self.timedOut = true
            self.stopChild()
        }
    }

    private func didExit(_ process: Process) {
        guard child === process else { return }
        child = nil
        lifetime = nil
        if let callback = onStopped {
            onStopped = nil
            callback()
            return
        }
        if timedOut {
            phase = .failed("Startup took over 30 seconds. Check Git access and try again.")
            return
        }
        switch process.terminationStatus {
        case 20:
            phase = .failed("The web interface is missing. Run npm run build in the frontend directory.")
        case 21:
            phase = .failed(usesConfig
                ? "Check \(config.path). Each entry must point to a readable Git repository with a commit."
                : "Choose a readable Git repository with at least one commit.")
        case 22:
            phase = .failed("Port 8000 is unavailable. Stop the other server using it, then try again.")
        default:
            phase = .failed("Scientist stopped unexpectedly. Check the installation at \(checkout.path) and try again.")
        }
    }

    private func stopChild() {
        guard let process = child else { return }
        try? lifetime?.fileHandleForWriting.close()
        // Only act on the child we launched, never a process discovered by port.
        DispatchQueue.main.asyncAfter(deadline: .now() + 6) { [weak self, weak process] in
            guard let process, self?.child === process, process.isRunning else { return }
            kill(process.processIdentifier, SIGKILL)
        }
    }

    func stop(completion: @escaping () -> Void) -> Bool {
        guard child != nil else { return false }
        onStopped = completion
        stopChild()
        return true
    }
}
