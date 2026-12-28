import AppKit
import SwiftUI

@MainActor
struct AgentIntegration: View {
    @ObservedObject var model: Preferences
    let close: () -> Void
    @State private var confirmInstall = false
    @State private var copied = false

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Local agent tools").font(.headline)
            Text("Links apply immediately for this Mac user. Keep the app in place and restart your agent after installation.")
                .foregroundStyle(.secondary).font(.callout).fixedSize(horizontal: false, vertical: true)
            if let status = model.agents {
                VStack(spacing: 10) {
                    link("cli", "Scientist CLI", "terminal", "~/.local/bin/scientist", status)
                    Divider()
                    link("codex", "Codex skill", "book", "~/.agents/skills/research-explorer", status)
                    Divider()
                    link("claude", "Claude Code skill", "book", "~/.claude/skills/research-explorer", status)
                }
                .padding(12).background(Color(nsColor: .controlBackgroundColor))
                .clipShape(RoundedRectangle(cornerRadius: 8))
                if status.links.values.contains("conflict") {
                    Text("Existing paths are protected. Resolve conflicts in Finder before installing.")
                        .font(.caption).foregroundStyle(.orange)
                }
                Text("If scientist isn’t on your agent’s PATH, use ~/.local/bin/scientist directly.")
                    .font(.caption).textSelection(.enabled)
                if !model.server.usesConfig, let path = model.server.standalone {
                    Text("Standalone folder · " + path).font(.caption).textSelection(.enabled)
                        .lineLimit(1).truncationMode(.middle).help(path)
                }
                Divider()
                HStack {
                    Text("Remote Experiment Runner").font(.headline)
                    Spacer()
                    if status.canInstall {
                        Button(copied ? "Copied" : "Copy Command") {
                            NSPasteboard.general.clearContents()
                            NSPasteboard.general.setString(status.command, forType: .string)
                            copied = true
                        }
                        Button("Install rex…") { confirmInstall = true }
                            .disabled(!status.uv)
                    }
                }
                Text(status.rex ?? (status.canInstall
                    ? (status.uv ? "Optional for running experiments. Requires Git and private GitHub access."
                                 : "Install uv and Git first. Existing repositories can be explored without rex.")
                    : "Check SCIENTIST_REX or the existing ~/.local/bin/rex entry."))
                    .font(.callout).foregroundStyle(.secondary).lineLimit(2).textSelection(.enabled)
                if !status.checks.isEmpty {
                    Text(status.checks.joined(separator: " ")).font(.callout)
                        .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
                }
            }
            if let message = model.agentError {
                Text(message).font(.callout).foregroundStyle(.red)
                    .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
            }
            Spacer(minLength: 0)
            Divider()
            HStack {
                Button("Verify Installation") { model.agentAction("verify") }
                    .help("Check links, the installed CLI, saved Git repositories and rex version locally")
                if model.busy { ProgressView().controlSize(.small) }
                Spacer()
                if model.edited || model.settings != model.server.settings {
                    Button("Back to Unsaved Changes") { model.showingAgents = false }
                } else {
                    Button("Done", action: close).keyboardShortcut(.defaultAction)
                }
            }
        }
        .frame(minHeight: 460, alignment: .topLeading)
        .alert("Install rex for this user?", isPresented: $confirmInstall) {
            Button("Cancel", role: .cancel) {}
            Button("Install") { model.agentAction("install-rex") }
        } message: {
            Text("uv will download the pinned rex 0.2.0 from novastar53/remote-experiment-runner using your GitHub access. It may download Python and will create ~/.local/bin/rex. No jobs will start.")
        }
    }

    private func link(_ key: String, _ title: String, _ icon: String,
                      _ path: String, _ status: AgentStatus) -> some View {
        let state = status.links[key]
        return HStack(spacing: 12) {
            Image(systemName: icon).foregroundStyle(Color.accentColor).frame(width: 22)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).fontWeight(.medium)
                Text(path).font(.caption.monospaced()).foregroundStyle(.secondary).textSelection(.enabled)
            }
            Spacer()
            if state == "linked" {
                Label("Linked", systemImage: "checkmark.circle.fill").foregroundStyle(.green)
                Button("Remove Link") { model.agentAction("remove", target: key) }
            } else if state == "missing" {
                Button("Install") { model.agentAction("install", target: key) }
                    .accessibilityLabel("Install \(title)")
            } else {
                Button("Show Conflict") {
                    let url = URL(fileURLWithPath: (path as NSString).expandingTildeInPath)
                    NSWorkspace.shared.activateFileViewerSelecting([url])
                }
            }
        }
    }
}
