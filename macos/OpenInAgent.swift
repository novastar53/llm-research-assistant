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
        let key = match.1.map(String.init) ?? ""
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
    func prepare(_ agent: LocalAgent, resources: URL, session: String, instructions: Bool) throws -> URL {
        let files = FileManager.default
        let tools = resources.appendingPathComponent("Agent")
        guard session.wholeMatch(of: #/[0-9a-f]{32}/#) != nil,
              available, !tools.path.contains(":"), tools.path.rangeOfCharacter(from: .controlCharacters) == nil,
              files.isExecutableFile(atPath: tools.appendingPathComponent("scientist").path)
        else { throw CocoaError(.fileReadNoPermission) }
        let folder = files.temporaryDirectory.appendingPathComponent("research-explorer-" + UUID().uuidString)
        try files.createDirectory(at: folder, withIntermediateDirectories: false,
                                  attributes: [.posixPermissions: 0o700])
        do {
            try Data("\(path)\n\(tools.path)\n\(session)\n\(instructions ? 1 : 0)\n".utf8).write(to: folder.appendingPathComponent("target"))
            let command = folder.appendingPathComponent(agent.rawValue + ".command")
            try files.copyItem(at: tools.appendingPathComponent("open-agent.sh"), to: command)
            return command
        } catch {
            try? files.removeItem(at: folder)
            throw error
        }
    }
}

extension AppDelegate {
    var activeRepository: AgentRepository? {
        guard server.phase == .ready, !page.view.isLoading else { return nil }
        return AgentRepository(url: page.view.url, repositories: server.repositories)
    }

    func installAgentButton() {
        let accessory = NSTitlebarAccessoryViewController()
        let button = NSButton(title: "Open in Agent…", target: self, action: #selector(openInAgent))
        button.controlSize = .small
        button.bezelStyle = .rounded
        button.toolTip = "Start Codex or Claude Code in the active research repository"
        button.sizeToFit()
        accessory.view = button
        accessory.layoutAttribute = .right
        window.addTitlebarAccessoryViewController(accessory)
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
        let alert = NSAlert()
        alert.messageText = "Open \(repo.alias.isEmpty ? URL(fileURLWithPath: repo.path).lastPathComponent : repo.alias) in Agent"
        let missing = LocalAgent.allCases.filter { !$0.hasSkill(home: FileManager.default.homeDirectoryForCurrentUser) }
        alert.informativeText = "\(repo.path)\n\nStart a separate session with a snapshot of your selection and Scientist on PATH. Browsing leaves the snapshot unchanged. Use Update session to share changes. No question is submitted."
        if !missing.isEmpty {
            alert.informativeText += "\n\nTo also make the skill available outside Explorer for " +
                missing.map(\.title).joined(separator: " and ") + ", choose Agent Integration."
        }
        let instructions = NSButton(checkboxWithTitle: "Load the bundled research skill", target: nil, action: nil)
        instructions.state = .on
        instructions.sizeToFit()
        alert.accessoryView = instructions
        alert.informativeText += "\n\nIn Codex this replaces any custom developer_instructions for this launch."
        alert.addButton(withTitle: LocalAgent.codex.title)
        alert.addButton(withTitle: LocalAgent.claude.title)
        if !missing.isEmpty { alert.addButton(withTitle: "Agent Integration…") }
        alert.addButton(withTitle: "Cancel").keyEquivalent = "\u{1b}"
        alert.beginSheetModal(for: window) { [weak self] response in
            guard let self else { return }
            switch response {
            case .alertFirstButtonReturn: self.launch(.codex, in: repo, instructions: instructions.state == .on)
            case .alertSecondButtonReturn: self.launch(.claude, in: repo, instructions: instructions.state == .on)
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

    private func launch(_ agent: LocalAgent, in repo: AgentRepository, instructions: Bool) {
        Task {
            do {
                let id = try await startResearchSession(agent, in: repo)
                openTerminal(agent, in: repo, session: id, instructions: instructions)
            } catch {
                agentMessage("Couldn’t capture your research selection. Refresh the graph and check your selected commits.")
            }
        }
    }

    private func openTerminal(_ agent: LocalAgent, in repo: AgentRepository, session: String, instructions: Bool) {
        guard repo == activeRepository else {
            return agentMessage("The active repository changed. Choose Open in Agent again.")
        }
        do {
            let resources = Bundle.main.bundleURL.appendingPathComponent("Contents/Resources")
            let command = try repo.prepare(agent, resources: resources, session: session, instructions: instructions)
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

    private func agentMessage(_ message: String) {
        let alert = NSAlert()
        alert.messageText = "Open in Agent"
        alert.informativeText = message
        alert.beginSheetModal(for: window, completionHandler: nil)
    }
}
