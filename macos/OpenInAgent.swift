import AppKit
import Darwin
import WebKit

enum LocalAgent: String, CaseIterable {
    case codex, claude

    var title: String { self == .codex ? "Codex" : "Claude Code" }

    func hasSkill(home: URL) -> Bool {
        let folder = self == .codex ? ".agents" : ".claude"
        return FileManager.default.isReadableFile(atPath: home
            .appendingPathComponent("\(folder)/skills/research-explorer/SKILL.md").path)
    }
}

struct AgentLaunchOptions {
    let instructions: Bool
    let briefing: Bool
    let workspace: String
    let experiment: String

    var valid: Bool {
        switch workspace {
        case "auto", "repository": return experiment.isEmpty
        case "experiment": return experiment.wholeMatch(of: #/[a-z0-9][a-z0-9-]{0,63}/#) != nil
        default: return false
        }
    }
}

@MainActor
final class AgentLaunchControls: NSObject {
    let workspace = NSPopUpButton(frame: .zero, pullsDown: false)
    let experiment = NSTextField()
    let skill = NSButton(checkboxWithTitle: "Load the bundled research skill", target: nil, action: nil)
    let briefing = NSButton(checkboxWithTitle: "Start with a research briefing", target: nil, action: nil)
    let view = NSStackView()

    override init() {
        super.init()
        workspace.addItems(withTitles: ["Automatic", "Research repository", "Specific experiment"])
        workspace.selectItem(at: 0)
        workspace.target = self
        workspace.action = #selector(changeWorkspace)
        let row = NSStackView(views: [NSTextField(labelWithString: "Workspace"), workspace])
        row.orientation = .horizontal
        experiment.placeholderString = "Experiment ID, e.g. 01-neuron-ablation"
        experiment.widthAnchor.constraint(equalToConstant: 295).isActive = true
        changeWorkspace()
        view.addArrangedSubview(row)
        view.addArrangedSubview(experiment)
        skill.state = .on
        briefing.state = .on
        view.addArrangedSubview(skill)
        view.addArrangedSubview(briefing)
        view.orientation = .vertical
        view.alignment = .leading
        view.spacing = 6
        view.setFrameSize(view.fittingSize)
    }

    @objc func changeWorkspace() {
        experiment.isEnabled = workspace.indexOfSelectedItem == 2
    }

    var options: AgentLaunchOptions {
        let mode = ["auto", "repository", "experiment"][workspace.indexOfSelectedItem]
        return AgentLaunchOptions(instructions: skill.state == .on, briefing: briefing.state == .on,
                                  workspace: mode, experiment: mode == "experiment"
                                    ? experiment.stringValue.trimmingCharacters(in: .whitespaces) : "")
    }
}

struct AgentRepository: Equatable {
    let alias: String
    let path: String

    // Match the Explorer's repository and permanent experiment routes. The page can
    // identify an alias, never a filesystem path, executable or shell argument.
    @MainActor
    init?(url: URL?, repositories: [String: String]) {
        guard let url, ExplorerPage.isLocal(url),
              let route = url.path(percentEncoded: true).removingPercentEncoding,
              let match = route.wholeMatch(of: #/^(?:\/repos\/([A-Za-z0-9_-]+))?(?:\/experiments\/[^\/]+)?\/?$/#)
        else { return nil }
        self.init(alias: match.1.map(String.init) ?? "", repositories: repositories)
    }

    init?(alias key: String, repositories: [String: String]) {
        guard let folder = repositories[key], folder.hasPrefix("/"),
              folder.rangeOfCharacter(from: .controlCharacters) == nil else { return nil }
        alias = key
        path = folder
    }

    var available: Bool {
        guard let resolved = realpath(path, nil) else { return false }
        defer { free(resolved) }
        return String(cString: resolved) == path && FileManager.default.isReadableFile(atPath: path + "/.git")
    }

    /// Terminal opens an unmodified script from the app. Paths travel separately as
    /// data, in a private directory for this single invocation.
    func prepare(_ agent: LocalAgent, resources: URL, session: String, revision: Int, options: AgentLaunchOptions) throws -> URL {
        let files = FileManager.default
        let tools = resources.appendingPathComponent("Agent")
        guard options.valid, revision > 0, session.wholeMatch(of: #/[0-9a-f]{32}/#) != nil,
              available, !tools.path.contains(":"), tools.path.rangeOfCharacter(from: .controlCharacters) == nil,
              files.isExecutableFile(atPath: tools.appendingPathComponent("scientist").path)
        else { throw CocoaError(.fileReadNoPermission) }
        let folder = files.temporaryDirectory.appendingPathComponent("research-explorer-" + UUID().uuidString)
        try files.createDirectory(at: folder, withIntermediateDirectories: false,
                                  attributes: [.posixPermissions: 0o700])
        do {
            let fields = [path, tools.path, session, options.instructions ? "1" : "0",
                          String(revision), options.briefing ? "1" : "0", options.workspace, options.experiment]
            let target = fields.joined(separator: "\n") + "\n"
            try Data(target.utf8).write(to: folder.appendingPathComponent("target"))
            let command = folder.appendingPathComponent(agent.rawValue + ".command")
            try files.copyItem(at: tools.appendingPathComponent("open-agent.sh"), to: command)
            return command
        } catch {
            try? files.removeItem(at: folder)
            throw error
        }
    }
}

struct SavedAgentSession: Decodable, Equatable {
    struct Ownership: Decodable, Equatable { let state: String }
    let id: String
    let name: String
    let alias: String?
    let revision: Int
    let ownership: Ownership
}

extension AppDelegate {
    // Never accept a path from the web page. Ask the running server to validate
    // the current Git registration and compare it with the displayed checkout.
    func verifiedWorkspace(_ link: WorkspaceLink) async throws -> URL {
        struct Checkout: Decodable {
            let alias: String?
            let path: String
            let token: String
        }
        guard server.phase == .ready, link.id.wholeMatch(of: #/[0-9a-f]{32}/#) != nil
        else { throw CocoaError(.fileReadUnknown) }
        let url = ExplorerPage.origin.appendingPathComponent("api/explorer/workspaces")
            .appending(queryItems: [URLQueryItem(name: "session", value: link.id)])
        let request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 10)
        let (data, response) = try await URLSession.shared.data(for: request)
        guard response.url == url, (response as? HTTPURLResponse)?.statusCode == 200,
              server.phase == .ready,
              let checkout = try JSONDecoder().decode([String: Checkout].self, from: data)[link.id],
              checkout.token == link.token,
              AgentRepository(alias: checkout.alias ?? "", repositories: server.repositories)?.available == true,
              AgentRepository(alias: "", repositories: ["": checkout.path])?.available == true
        else { throw CocoaError(.fileReadUnknown) }
        return URL(fileURLWithPath: checkout.path, isDirectory: true)
    }

    func openWorkspace(_ link: WorkspaceLink) {
        guard window.attachedSheet == nil else { return }
        let source = page
        Task {
            let folder = try? await verifiedWorkspace(link)
            guard source === page, window.attachedSheet == nil else { return }
            guard let folder else {
                return agentMessage("The workspace changed or is unavailable. Refresh status in Sessions.", title: "Workspace")
            }
            let workspace = NSWorkspace.shared
            switch link.action {
            case .reveal:
                workspace.activateFileViewerSelecting([folder])
            case .code:
                guard let app = workspace.urlForApplication(withBundleIdentifier: "com.microsoft.VSCode") else {
                    return agentMessage("Visual Studio Code is unavailable. Use Copy path or Reveal in Finder.", title: "Workspace")
                }
                do {
                    _ = try await workspace.open([folder], withApplicationAt: app, configuration: NSWorkspace.OpenConfiguration())
                } catch {
                    agentMessage("Couldn’t open the workspace in Visual Studio Code.", title: "Workspace")
                }
            }
        }
    }

    // The page supplies only an ID. Fetch the current binding and status from
    // the app's server, and resolve the checkout from its startup allowlist.
    func detachedSession(_ id: String) async throws -> (SavedAgentSession, AgentRepository) {
        guard server.phase == .ready, id.wholeMatch(of: #/[0-9a-f]{32}/#) != nil
        else { throw CocoaError(.fileReadUnknown) }
        let url = ExplorerPage.origin.appendingPathComponent("api/explorer/sessions")
        let request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 5)
        let (data, response) = try await URLSession.shared.data(for: request)
        guard response.url == url, (response as? HTTPURLResponse)?.statusCode == 200,
              server.phase == .ready,
              let saved = try JSONDecoder().decode([SavedAgentSession].self, from: data)
                .first(where: { $0.id == id }), saved.ownership.state == "detached",
              let repo = AgentRepository(alias: saved.alias ?? "", repositories: server.repositories),
              repo.available else { throw CocoaError(.fileReadUnknown) }
        return (saved, repo)
    }

    func attachSession(_ id: String) {
        guard window.attachedSheet == nil else { return }
        let source = page
        Task {
            do {
                let (session, repo) = try await detachedSession(id)
                guard source === page, window.attachedSheet == nil else { return }
                presentAgentChooser(repo, saved: session)
            } catch {
                if window.attachedSheet == nil {
                    agentMessage("This session is unavailable or already attached. Refresh the Sessions panel.")
                }
            }
        }
    }

    var activeRepository: AgentRepository? {
        guard server.phase == .ready, !page.view.isLoading else { return nil }
        return AgentRepository(url: page.view.url, repositories: server.repositories)
    }

    @objc func attachToSession() { showSessions(detachedOnly: true) }
    @objc func manageSessions() { showSessions(detachedOnly: false) }

    private func showSessions(detachedOnly: Bool) {
        showWindow()
        guard window.attachedSheet == nil else { return }
        let source = page
        guard server.phase == .ready, !source.view.isLoading,
              let url = source.view.url, ExplorerPage.isLocal(url) else {
            return agentMessage("Wait for Explorer to finish loading.", title: "Sessions")
        }
        // The menu only opens the dashboard. Launching still requires a local
        // link click, a fresh ownership check and the native confirmation sheet.
        source.view.callAsyncJavaScript(
            "return window.showResearchSessions?.(detachedOnly) === true",
            arguments: ["detachedOnly": detachedOnly], in: nil, in: .page
        ) { [weak self] result in
            guard let self, source === self.page, self.window.attachedSheet == nil else { return }
            if case .success(let opened) = result, opened as? Bool == true { return }
            self.agentMessage("Close any open panel and wait for the graph to load, then try again.", title: "Sessions")
        }
    }

    @objc func openInAgent() {
        showWindow()
        guard window.attachedSheet == nil else { return }
        guard let repo = activeRepository else {
            return agentMessage("Choose a repository in Explorer and wait for it to finish loading.")
        }
        guard repo.available else {
            return agentMessage("Choose a local Git working folder in Preferences. Bare, moved or unreadable repositories can’t open in an agent.")
        }
        presentAgentChooser(repo, saved: nil)
    }

    private func presentAgentChooser(_ repo: AgentRepository, saved: SavedAgentSession?) {
        let alert = NSAlert()
        alert.messageText = "Open \(repo.alias.isEmpty ? URL(fileURLWithPath: repo.path).lastPathComponent : repo.alias) in Agent"
        let missing = LocalAgent.allCases.filter { !$0.hasSkill(home: FileManager.default.homeDirectoryForCurrentUser) }
        alert.informativeText = "\(repo.path)\n\nStart a separate session with a snapshot of your selection and Scientist on PATH. Browsing leaves the snapshot unchanged. Use Update session to share changes."
        if let saved {
            alert.messageText = "Attach agent to saved session"
            alert.informativeText = "\(saved.name) · \(saved.id.prefix(8)) · Revision \(saved.revision)\n\(repo.path)\n\nStart a new agent with the saved experiments and evidence. Unsaved selections and conversation history are excluded."
        }
        if !missing.isEmpty {
            alert.informativeText += "\n\nTo also make the skill available outside Explorer for " +
                missing.map(\.title).joined(separator: " and ") + ", choose Agent Integration."
        }
        let controls = AgentLaunchControls()
        alert.accessoryView = controls.view
        alert.informativeText += "\n\nAutomatic resumes this session’s workspace or opens one selected experiment in its own checkout. Earlier commits open as detached snapshots. With zero or multiple selections it starts in a non-experiment repository checkout. If a branch is reserved, attach to its saved session instead of creating another agent."
        alert.informativeText += "\n\nThe briefing sends an opening prompt and may use model credits and share research with your provider. Loading the skill replaces custom Codex developer_instructions for this launch."
        alert.addButton(withTitle: LocalAgent.codex.title)
        alert.addButton(withTitle: LocalAgent.claude.title)
        if !missing.isEmpty { alert.addButton(withTitle: "Agent Integration…") }
        alert.addButton(withTitle: "Cancel").keyEquivalent = "\u{1b}"
        alert.beginSheetModal(for: window) { [weak self] response in
            guard let self else { return }
            switch response {
            case .alertFirstButtonReturn: self.launch(.codex, in: repo, options: controls.options, saved: saved)
            case .alertSecondButtonReturn: self.launch(.claude, in: repo, options: controls.options, saved: saved)
            case .alertThirdButtonReturn where !missing.isEmpty:
                self.openPreferences()
                self.preferences?.showingAgents = true
            default: break
            }
        }
    }

    func startResearchSession(_ agent: LocalAgent, in repo: AgentRepository) async throws -> String {
        guard repo == activeRepository else { throw CocoaError(.fileReadUnknown) }
        // The completion-handler overload has a default nil callback. Supply it
        // explicitly so Swift cannot silently discard the JavaScript result.
        let id: String = try await withCheckedThrowingContinuation { continuation in
            page.view.callAsyncJavaScript(
                "return await window.startResearchSession(name, alias)",
                arguments: ["name": agent.title, "alias": repo.alias], in: nil, in: .page
            ) { result in
                switch result {
                case .success(let value):
                    guard let key = value as? String, key.wholeMatch(of: #/[0-9a-f]{32}/#) != nil else {
                        continuation.resume(throwing: CocoaError(.fileReadUnknown))
                        return
                    }
                    continuation.resume(returning: key)
                case .failure(let error):
                    continuation.resume(throwing: error)
                }
            }
        }
        guard repo == activeRepository else { throw CocoaError(.fileReadUnknown) }
        return id
    }

    private func launch(_ agent: LocalAgent, in repo: AgentRepository, options: AgentLaunchOptions,
                        saved: SavedAgentSession?) {
        guard options.valid else {
            return agentMessage("Enter a valid experiment ID, such as 01-neuron-ablation. No session was started.")
        }
        Task {
            if let saved {
                guard let (current, folder) = try? await detachedSession(saved.id),
                      current == saved, folder == repo else {
                    return agentMessage("Session changed or is already attached. Refresh Sessions and try again.")
                }
                // The Terminal launcher performs the final atomic claim.
                openTerminal(agent, in: repo, session: saved.id, revision: saved.revision, options: options)
                return
            }
            do {
                let id = try await startResearchSession(agent, in: repo)
                openTerminal(agent, in: repo, session: id, revision: 1, options: options)
            } catch {
                agentMessage("Couldn’t capture your research selection. Refresh the graph and check your selected commits.")
            }
        }
    }

    private func openTerminal(_ agent: LocalAgent, in repo: AgentRepository, session: String, revision: Int, options: AgentLaunchOptions) {
        guard server.phase == .ready, server.repositories[repo.alias] == repo.path else {
            return agentMessage("The repository changed. Refresh Explorer and try again.")
        }
        do {
            let resources = Bundle.main.bundleURL.appendingPathComponent("Contents/Resources")
            let command = try repo.prepare(agent, resources: resources, session: session, revision: revision, options: options)
            let terminal = URL(fileURLWithPath: "/System/Applications/Utilities/Terminal.app")
            NSWorkspace.shared.open([command], withApplicationAt: terminal,
                                    configuration: NSWorkspace.OpenConfiguration()) { _, error in
                guard error != nil else { return }
                try? FileManager.default.removeItem(at: command.deletingLastPathComponent())
                DispatchQueue.main.async { self.agentMessage("Couldn’t open Terminal. Check that Terminal is available on this Mac.") }
            }
        } catch {
            agentMessage("Couldn’t prepare the session. Check the folder, app installation and file permissions.")
        }
    }

    private func agentMessage(_ message: String, title: String = "Open in Agent") {
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = message
        alert.beginSheetModal(for: window, completionHandler: nil)
    }
}
