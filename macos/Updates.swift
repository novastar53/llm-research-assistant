import AppKit
import Foundation

/// Only stable, canonical X.Y.Z versions are eligible for desktop updates.
struct ReleaseVersion: Comparable, CustomStringConvertible {
    let major: Int
    let minor: Int
    let patch: Int
    var description: String { "\(major).\(minor).\(patch)" }

    init?(_ text: String) {
        let parts = text.split(separator: ".", omittingEmptySubsequences: false)
        guard parts.count == 3, parts.allSatisfy({ $0.count <= 9 }),
              let a = Int(parts[0]), let b = Int(parts[1]), let c = Int(parts[2]),
              min(a, b, c) >= 0 else { return nil }
        (major, minor, patch) = (a, b, c)
        guard description == text else { return nil }
    }

    static func < (lhs: Self, rhs: Self) -> Bool {
        (lhs.major, lhs.minor, lhs.patch) < (rhs.major, rhs.minor, rhs.patch)
    }
}

struct ExplorerRelease {
    static let releases = "https://github.com/novastar53/llm-research-assistant/releases"
    #if arch(arm64)
    static let architecture = "arm64"
    #else
    static let architecture = "x86_64"
    #endif

    let version: ReleaseVersion
    let notes: String
    let download: URL
    var page: URL { URL(string: "\(Self.releases)/tag/v\(version)")! }

    private struct Response: Decodable {
        struct Asset: Decodable {
            let name, state: String
            let size: Int
        }
        let tag_name: String
        let draft, prerelease: Bool
        let body: String?
        let assets: [Asset]
    }

    static func decode(_ data: Data) throws -> Self {
        let info = try JSONDecoder().decode(Response.self, from: data)
        guard !info.draft, !info.prerelease, info.tag_name.hasPrefix("v"),
              let version = ReleaseVersion(String(info.tag_name.dropFirst())) else {
            throw UpdateError.invalidRelease
        }
        let name = "Research-Explorer-\(architecture).dmg"
        guard info.assets.contains(where: { $0.name == name && $0.state == "uploaded" && $0.size > 0 }) else {
            throw UpdateError.missingImage
        }
        // Never follow a download link supplied in release metadata or notes.
        let url = URL(string: "\(releases)/download/v\(version)/\(name)")!
        return Self(version: version, notes: info.body ?? "", download: url)
    }
}

enum UpdateError: LocalizedError {
    case noRelease, invalidRelease, missingImage, rateLimited

    var errorDescription: String? {
        switch self {
        case .noRelease: return "No stable release is available on GitHub yet."
        case .invalidRelease: return "GitHub did not return a valid stable release."
        case .missingImage: return "The release has no disk image for this build."
        case .rateLimited: return "GitHub’s request limit was reached. Try again later."
        }
    }
}

private final class ReleaseFeed: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }

    static func latest() async throws -> ExplorerRelease {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.httpCookieStorage = nil
        configuration.urlCredentialStorage = nil
        configuration.timeoutIntervalForResource = 15
        let session = URLSession(configuration: configuration)
        defer { session.invalidateAndCancel() }
        let endpoint = "https://api.github.com/repos/novastar53/llm-research-assistant/releases/latest"
        var request = URLRequest(url: URL(string: endpoint)!)
        request.setValue("Research-Explorer", forHTTPHeaderField: "User-Agent")
        request.setValue("application/vnd.github+json", forHTTPHeaderField: "Accept")
        let (bytes, response) = try await session.bytes(for: request, delegate: ReleaseFeed())
        switch (response as? HTTPURLResponse)?.statusCode {
        case 200: break
        case 404: throw UpdateError.noRelease
        case 403, 429: throw UpdateError.rateLimited
        default: throw UpdateError.invalidRelease
        }
        var data = Data()
        for try await byte in bytes {
            guard data.count < 1_048_576 else { throw UpdateError.invalidRelease }
            data.append(byte)
        }
        return try ExplorerRelease.decode(data)
    }
}

@MainActor
final class AppUpdates: NSObject {
    private let defaults: UserDefaults
    private let current: ReleaseVersion
    private var checking = false
    private var manual = false
    private let automaticKey = "CheckUpdatesAtLaunch"
    private let lastCheckKey = "LastLaunchUpdateCheck"
    private let announcedKey = "AnnouncedRelease"

    init(defaults: UserDefaults) {
        self.defaults = defaults
        current = ReleaseVersion(Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as! String)!
        super.init()
    }

    func install(in menu: NSMenu) {
        menu.addItem(withTitle: "About Research Explorer", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)),
                     keyEquivalent: "").target = NSApp
        menu.addItem(withTitle: "Check for Updates…", action: #selector(checkNow), keyEquivalent: "").target = self
        let launch = menu.addItem(withTitle: "Check for Updates at Launch", action: #selector(toggle(_:)), keyEquivalent: "")
        launch.target = self
        launch.state = defaults.bool(forKey: automaticKey) ? .on : .off
        menu.addItem(.separator())
    }

    @objc func toggle(_ item: NSMenuItem) {
        item.state = item.state == .on ? .off : .on
        defaults.set(item.state == .on, forKey: automaticKey)
    }

    private func launchCheckDue(now: Date) -> Bool {
        guard defaults.bool(forKey: automaticKey) else { return false }
        if let previous = defaults.object(forKey: lastCheckKey) as? Date,
           (0..<86400).contains(now.timeIntervalSince(previous)) { return false }
        return true
    }

    func scheduleLaunchCheck(now: Date) -> Bool {
        guard launchCheckDue(now: now) else { return false }
        defaults.set(now, forKey: lastCheckKey)
        return true
    }

    func checkAtLaunch() {
        if scheduleLaunchCheck(now: Date()) { check() }
    }

    @objc private func checkNow() {
        manual = true
        check()
    }

    private func check() {
        guard !checking else { return }
        checking = true
        Task {
            defer { checking = false; manual = false }
            do {
                let release = try await ReleaseFeed.latest()
                if release.version > current {
                    announce(release)
                } else if manual {
                    message("Research Explorer is up to date", "Installed version \(current).")
                }
            } catch {
                if manual {
                    message("Couldn’t check for updates", error.localizedDescription)
                }
            }
        }
    }

    private func message(_ title: String, _ detail: String) {
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = detail
        alert.runModal()
    }

    func recordAnnouncement(_ version: ReleaseVersion, manual: Bool) -> Bool {
        guard version > current else { return false }
        if !manual {
            guard defaults.bool(forKey: automaticKey),
                  defaults.string(forKey: announcedKey) != version.description else { return false }
        }
        defaults.set(version.description, forKey: announcedKey)
        return true
    }

    private func announce(_ release: ExplorerRelease) {
        guard manual || (NSApp.isActive && NSApp.mainWindow?.isVisible == true),
              recordAnnouncement(release.version, manual: manual) else { return }
        let alert = NSAlert()
        alert.messageText = "Research Explorer \(release.version) is available"
        alert.informativeText = "You have \(current) (\(ExplorerRelease.architecture)). Download the disk image, quit Explorer and replace the app in the same location."
        if !release.notes.isEmpty {
            let notes = String(release.notes.prefix(800)) + (release.notes.count > 800 ? "…" : "")
            alert.informativeText += "\n\n" + notes
        }
        alert.addButton(withTitle: "Download DMG")
        alert.addButton(withTitle: "Later").keyEquivalent = "\u{1b}"
        alert.addButton(withTitle: "Release Notes")
        switch alert.runModal() {
        case .alertFirstButtonReturn: NSWorkspace.shared.open(release.download)
        case .alertThirdButtonReturn: NSWorkspace.shared.open(release.page)
        default: break
        }
    }
}
