import AppKit
import Foundation

struct WezTermPane: Identifiable, Hashable {
    let paneId: Int
    let tabId: Int
    let windowId: Int
    let title: String
    let cwd: String
    let isActive: Bool

    var id: Int { paneId }
}

enum WezTermLauncher {
    /// Locate the `wezterm` binary on macOS.
    static func findWezTerm() -> String? {
        let fm = FileManager.default
        let home = NSHomeDirectory()
        if let appURL = NSWorkspace.shared.urlForApplication(withBundleIdentifier: "com.github.wez.wezterm") {
            let p = appURL.appendingPathComponent("Contents/MacOS/wezterm").path
            if fm.isExecutableFile(atPath: p) {
                return p
            }
        }
        let candidates = [
            "/Applications/WezTerm.app/Contents/MacOS/wezterm",
            "\(home)/Desktop/WezTerm.app/Contents/MacOS/wezterm",
            "\(home)/Applications/WezTerm.app/Contents/MacOS/wezterm",
            "/opt/homebrew/bin/wezterm",
            "/usr/local/bin/wezterm",
        ]
        for path in candidates where fm.isExecutableFile(atPath: path) {
            return path
        }
        if let items = try? fm.contentsOfDirectory(atPath: home) {
            for item in items.sorted().reversed() where item.hasPrefix("WezTerm") {
                let p = "\(home)/\(item)/WezTerm.app/Contents/MacOS/wezterm"
                if fm.isExecutableFile(atPath: p) {
                    return p
                }
            }
        }
        return nil
    }

    /// Open a previous saved session in WezTerm using its thinker CLI (or code772 TUI).
    static func launchSession(cwd: String, session: SessionItem) -> String? {
        let cli: String
        switch session.thinker.lowercased() {
        case "gemini", "neon": cli = "agy"
        case "claude", "opus": cli = "claude --continue || claude"
        case "codex": cli = "codex"
        case "codex2": cli = "CODEX_HOME=\"$HOME/.codex-account2\" codex"
        case "codex3": cli = "CODEX_HOME=\"$HOME/.codex-account3\" codex"
        default: cli = "agy"
        }
        let cmd = "echo \"[code772 session: \(session.title.replacingOccurrences(of: "\"", with: "'"))]\" && \(cli); exec zsh -l"
        return launchCommands(cwd: cwd, commands: [cmd])
    }

    /// Build the interactive shell command for a given BoardNode.
    static func cliCommand(for node: BoardNode) -> String {
        switch node.agent.lowercased() {
        case "gemini", "neon":
            return "agy"
        case "claude", "opus":
            return "claude"
        case "codex":
            return "codex"
        case "codex2":
            return "CODEX_HOME=\"$HOME/.codex-account2\" codex"
        case "codex3":
            return "CODEX_HOME=\"$HOME/.codex-account3\" codex"
        default:
            return "zsh"
        }
    }

    /// Query live WezTerm panes via `wezterm cli list --format json`.
    static func listPanes() -> [WezTermPane] {
        guard let wezterm = findWezTerm(),
              let raw = runCapture(wezterm, args: ["cli", "list", "--format", "json"]),
              let data = raw.data(using: .utf8),
              let arr = try? JSONSerialization.jsonObject(with: data) as? [[String: Any]] else {
            return []
        }
        return arr.compactMap { item in
            guard let paneId = item["pane_id"] as? Int else { return nil }
            let tabId = item["tab_id"] as? Int ?? 0
            let windowId = item["window_id"] as? Int ?? 0
            let title = (item["title"] as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            var cwd = item["cwd"] as? String ?? ""
            if cwd.hasPrefix("file://") {
                cwd = URL(string: cwd)?.path ?? cwd
            }
            let isActive = item["is_active"] as? Bool ?? false
            return WezTermPane(
                paneId: paneId,
                tabId: tabId,
                windowId: windowId,
                title: title.isEmpty ? "Pane \(paneId)" : title,
                cwd: cwd,
                isActive: isActive
            )
        }
    }

    /// Focus a specific WezTerm pane and bring WezTerm to the front.
    static func focusPane(_ paneId: Int) {
        guard let wezterm = findWezTerm() else { return }
        _ = runCapture(wezterm, args: ["cli", "activate-pane", "--pane-id", "\(paneId)"])
        activateWezTerm()
    }

    /// Send text + Enter directly into a WezTerm pane.
    static func sendText(_ text: String, paneId: Int? = nil) -> String? {
        guard let wezterm = findWezTerm() else {
            return "WezTerm executable not found."
        }
        var args = ["cli", "send-text", "--no-paste"]
        if let paneId {
            args += ["--pane-id", "\(paneId)"]
        }
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: wezterm)
        proc.arguments = args
        let inPipe = Pipe()
        proc.standardInput = inPipe
        proc.standardOutput = Pipe()
        proc.standardError = Pipe()
        do {
            try proc.run()
            if let data = (text + "\r").data(using: .utf8) {
                inPipe.fileHandleForWriting.write(data)
            }
            inPipe.fileHandleForWriting.closeFile()
            proc.waitUntilExit()
            activateWezTerm()
            return proc.terminationStatus == 0 ? nil : "Failed to send text to WezTerm."
        } catch {
            return "Failed to send text to WezTerm: \(error.localizedDescription)"
        }
    }

    /// Launch the full default cockpit (agy main + claude + codex1/2/3) in WezTerm.
    static func launchDefaultCockpit(cwd: String) -> String? {
        let commands = [
            "agy; exec zsh -l",
            "claude; exec zsh -l",
            "codex; exec zsh -l",
            "CODEX_HOME=\"$HOME/.codex-account2\" codex; exec zsh -l",
            "CODEX_HOME=\"$HOME/.codex-account3\" codex; exec zsh -l",
        ]
        return launchCommands(cwd: cwd, commands: commands)
    }

    /// Launch the current workspace + agent nodes in WezTerm.
    static func launch(cwd: String, nodes: [BoardNode]) -> String? {
        let sorted = nodes.sorted {
            $0.rank != $1.rank ? $0.rank < $1.rank : $0.position.x < $1.position.x
        }
        let commands: [String] = sorted.isEmpty
            ? ["agy; exec zsh -l"]
            : sorted.map { "\(cliCommand(for: $0)); exec zsh -l" }
        return launchCommands(cwd: cwd, commands: commands)
    }

    private static func launchCommands(cwd: String, commands: [String]) -> String? {
        guard let wezterm = findWezTerm() else {
            return "WezTerm executable not found. Install WezTerm.app in /Applications or ~/WezTerm-macos-*."
        }
        guard let firstCmd = commands.first else { return nil }

        if let firstPaneId = runCapture(wezterm, args: [
            "cli", "spawn", "--cwd", cwd, "--", "/bin/zsh", "-lc", firstCmd
        ]) {
            var lastPane = firstPaneId.trimmingCharacters(in: .whitespacesAndNewlines)
            for cmd in commands.dropFirst() {
                var splitArgs = ["cli", "split-pane", "--right", "--cwd", cwd]
                if !lastPane.isEmpty {
                    splitArgs += ["--pane-id", lastPane]
                }
                splitArgs += ["--", "/bin/zsh", "-lc", cmd]
                if let nextPane = runCapture(wezterm, args: splitArgs) {
                    let cleaned = nextPane.trimmingCharacters(in: .whitespacesAndNewlines)
                    if !cleaned.isEmpty { lastPane = cleaned }
                }
            }
            activateWezTerm()
            return nil
        }

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: wezterm)
        proc.arguments = ["start", "--cwd", cwd, "--", "/bin/zsh", "-lc", firstCmd]
        do {
            try proc.run()
            if commands.count > 1 {
                let extra = Array(commands.dropFirst())
                DispatchQueue.global(qos: .userInitiated).asyncAfter(deadline: .now() + 1.2) {
                    for cmd in extra {
                        _ = runCapture(wezterm, args: [
                            "cli", "split-pane", "--right", "--cwd", cwd, "--", "/bin/zsh", "-lc", cmd
                        ])
                    }
                }
            }
            activateWezTerm()
            return nil
        } catch {
            return "Failed to launch WezTerm: \(error.localizedDescription)"
        }
    }

    private static func runCapture(_ exe: String, args: [String]) -> String? {
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: exe)
        proc.arguments = args
        let pipe = Pipe()
        proc.standardOutput = pipe
        proc.standardError = Pipe()
        do {
            try proc.run()
            proc.waitUntilExit()
            guard proc.terminationStatus == 0 else { return nil }
            let data = pipe.fileHandleForReading.readDataToEndOfFile()
            return String(data: data, encoding: .utf8)
        } catch {
            return nil
        }
    }

    private static func activateWezTerm() {
        DispatchQueue.main.async {
            if let app = NSRunningApplication.runningApplications(withBundleIdentifier: "com.github.wez.wezterm").first {
                app.activate()
            }
        }
    }
}
