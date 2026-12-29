import AppKit
import SwiftUI

struct RepositorySetting: Identifiable, Codable, Equatable {
    let id = UUID()
    var alias: String
    var path: String

    enum CodingKeys: String, CodingKey { case alias, path }
}

private struct SettingsRequest: Encodable {
    let action: String
    var target: String?
    var revision: String?
    var repositories: [RepositorySetting]?
}

struct AgentStatus: Decodable {
    let links: [String: String]
    let rex: String?
    let uv: Bool
    let canInstall: Bool
    let command: String
    let checks: [String]
}

private struct SettingsResponse: Decodable {
    var agents: AgentStatus?
    var revision: String?
    var repositories: [RepositorySetting]?
    var error: String?
}

@MainActor
final class Preferences: ObservableObject {
    let server: ExplorerServer
    @Published var rows: [RepositorySetting] = []
    @Published var settings: RunSettings
    @Published var showingAgents = false
    @Published private(set) var agents: AgentStatus?
    @Published private(set) var agentError: String?
    @Published private(set) var busy = false
    @Published private(set) var error: String?
    @Published private(set) var revision: String?
    private var original: [RepositorySetting] = []
    private let apply: (RunSettings) -> Void

    init(server: ExplorerServer, apply: @escaping (RunSettings) -> Void) {
        self.server = server
        self.settings = server.settings
        self.apply = apply
    }

    var edited: Bool { rows != original }
    var canSave: Bool {
        !busy && revision != nil && (edited || settings != server.settings)
            && (!rows.isEmpty || !edited)
    }

    // The native app invokes a local helper. The WebKit page never receives write access.
    private func request(_ request: SettingsRequest, agent: Bool = false, then success: @escaping (SettingsResponse) -> Void) {
        guard !busy else { return }
        busy = true
        if agent { agentError = nil } else { error = nil }
        let resources = Bundle.main.bundleURL.appendingPathComponent("Contents/Resources")
        let process = server.pythonProcess(agent
            ? ["scientist.desktop_agents", resources.path, server.config.path, server.standalone ?? ""]
            : ["scientist.desktop_preferences", server.config.path])
        let task = Task.detached(priority: .userInitiated) { () throws -> SettingsResponse in
            let data = try JSONEncoder().encode(request)
            let input = Pipe()
            let output = Pipe()
            process.standardInput = input
            process.standardOutput = output
            try process.run()
            try input.fileHandleForWriting.write(contentsOf: data)
            try input.fileHandleForWriting.close()
            let result = output.fileHandleForReading.readDataToEndOfFile()
            process.waitUntilExit()
            return try JSONDecoder().decode(SettingsResponse.self, from: result)
        }
        Task {
            do {
                let response = try await task.value
                busy = false
                if let message = response.error {
                    if agent { agentError = message } else { error = message }
                } else {
                    success(response)
                }
            } catch {
                busy = false
                let message = "Check the Scientist installation and file permissions."
                if agent { agentError = message } else { self.error = message }
            }
        }
    }

    func agentAction(_ action: String, target: String? = nil) {
        request(SettingsRequest(action: action, target: target), agent: true) {
            self.agents = $0.agents
        }
    }

    func reload(add: Bool = false) {
        guard !busy else { return }
        revision = nil
        rows = []
        settings = server.settings
        request(SettingsRequest(action: "load")) { response in
            self.revision = response.revision
            self.rows = response.repositories ?? []
            if response.revision == "missing", let folder = self.server.standalone {
                self.append(URL(fileURLWithPath: folder))
            }
            self.original = self.rows
            if self.showingAgents { self.agentAction("status") }
            if add { self.chooseFolders() }
        }
    }

    func append(_ url: URL) {
        let safe = url.lastPathComponent.replacingOccurrences(
            of: "[^A-Za-z0-9_-]+", with: "-", options: .regularExpression
        ).trimmingCharacters(in: CharacterSet(charactersIn: "-_"))
        let base = safe.isEmpty ? "research" : String(safe.prefix(56))
        var alias = base
        var index = 2
        while rows.contains(where: { $0.alias == alias }) {
            alias = "\(base)-\(index)"
            index += 1
        }
        rows.append(RepositorySetting(alias: alias, path: url.path))
    }

    func chooseFolders(replacing id: UUID? = nil) {
        guard !busy, revision != nil else { return }
        showingAgents = false
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = id == nil
        panel.prompt = id == nil ? "Add to Explorer" : "Choose Folder"
        guard panel.runModal() == .OK else { return }
        if let id, let index = rows.firstIndex(where: { $0.id == id }), let url = panel.url {
            rows[index].path = url.path
        } else {
            for url in panel.urls { append(url) }
        }
    }

    func makeDefault(_ id: UUID) {
        guard let index = rows.firstIndex(where: { $0.id == id }) else { return }
        let row = rows.remove(at: index)
        rows.insert(row, at: 0)
    }

    func save() {
        guard canSave else { return }
        if !edited {
            apply(settings)
            return
        }
        request(SettingsRequest(action: "save", revision: revision, repositories: rows)) { _ in
            self.apply(self.settings)
        }
    }
}

@MainActor
struct PreferencesView: View {
    @ObservedObject var model: Preferences
    let cancel: () -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Picker("Preferences", selection: $model.showingAgents) {
                Text("Repositories & Runs").tag(false)
                Text("Agent Integration").tag(true)
            }
            .labelsHidden().pickerStyle(.segmented)
            .onChange(of: model.showingAgents) { active in
                if active { model.agentAction("status") }
            }
            if model.showingAgents {
                AgentIntegration(model: model, close: cancel)
            } else {
                repositories
            }
        }
        .padding(20).frame(width: 660).disabled(model.busy)
    }

    private var repositories: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text("Research repositories").font(.headline)
                Spacer()
                Button { model.chooseFolders() } label: {
                    Label("Add…", systemImage: "plus")
                }.disabled(model.revision == nil)
            }
            Text("Aliases are used in links and CLI commands. Removing an entry leaves its folder untouched.")
                .foregroundStyle(.secondary).font(.callout)
            ScrollView {
                VStack(spacing: 0) {
                    if model.rows.isEmpty {
                        Text(model.busy ? "Loading…" : "Add a Git repository to get started.")
                            .foregroundStyle(.secondary).padding(.top, 68)
                    }
                    ForEach($model.rows) { $row in
                        repositoryRow($row)
                        Divider()
                    }
                }.frame(maxWidth: .infinity)
            }
            .frame(height: 176).background(Color(nsColor: .controlBackgroundColor))
            .clipShape(RoundedRectangle(cornerRadius: 8))
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(.secondary.opacity(0.25)))
            HStack {
                Button("Reload from Disk") { model.reload() }
                    .help("Discard unsaved changes and read the current configuration")
                if model.server.usesConfig {
                    Button("Show in Finder") {
                        NSWorkspace.shared.activateFileViewerSelecting([model.server.config])
                    }
                }
                Spacer()
                if model.busy { ProgressView().controlSize(.small) }
            }
            Divider()
            VStack(alignment: .leading, spacing: 7) {
                Toggle("Enable read-only run monitoring", isOn: $model.settings.monitor)
                Toggle("Show active runs in the menu bar", isOn: $model.settings.background)
                    .disabled(!model.settings.monitor).padding(.leading, 20)
                Toggle("Notify me when runs complete or fail", isOn: $model.settings.alerts)
                    .disabled(!model.settings.background).padding(.leading, 40)
                Text(model.settings.background
                    ? "Checks all repositories over SSH about every 30 seconds, even with the window closed."
                    : "Opening Runs can contact registered rex workers over SSH.")
                    .foregroundStyle(.secondary).font(.callout)
            }
            if let message = model.error {
                Text(message).foregroundStyle(.red).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
            } else if model.edited && model.rows.isEmpty {
                Text("Keep at least one repository in the list.").foregroundStyle(.secondary)
            } else if model.edited && model.revision == "missing" {
                Text("Saving creates ~/.config/scientist/repos.toml for the app and CLI.")
                    .foregroundStyle(.secondary)
            }
            Divider()
            HStack {
                Text("Restarting Explorer clears the current selection. Jobs keep running.")
                    .font(.caption).foregroundStyle(.secondary)
                Spacer()
                Button("Cancel", action: cancel).keyboardShortcut(.cancelAction)
                Button("Save & Restart") { model.save() }
                    .keyboardShortcut(.defaultAction).disabled(!model.canSave)
            }
        }

    }

    private func repositoryRow(_ row: Binding<RepositorySetting>) -> some View {
        let entry = row.wrappedValue
        return HStack(spacing: 12) {
            Image(systemName: "folder").foregroundStyle(Color.accentColor)
            VStack(alignment: .leading, spacing: 3) {
                TextField("Alias", text: row.alias).textFieldStyle(.roundedBorder)
                    .accessibilityLabel("Repository alias")
                Text(entry.path).foregroundStyle(.secondary).font(.caption)
                    .lineLimit(1).truncationMode(.middle).help(entry.path)
            }
            if entry.id == model.rows.first?.id {
                Label("Default", systemImage: "house.fill")
                    .font(.caption).foregroundStyle(Color.accentColor)
            } else {
                Button("Make Default") { model.makeDefault(entry.id) }
            }
            Button("Change…") { model.chooseFolders(replacing: entry.id) }
            Button { model.rows.removeAll { $0.id == entry.id } } label: {
                Image(systemName: "minus.circle")
            }.buttonStyle(.borderless).help("Remove from Explorer")
                .accessibilityLabel("Remove \(entry.alias) from Explorer")
        }.padding(10)
    }
}
