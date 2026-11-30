import Foundation
import Observation
import SwiftUI

struct ModelOption: Identifiable, Hashable {
    let id: String
    let label: String
    let short: String
    let efforts: [String]
}

struct AgentConfig: Identifiable {
    let id: String
    let name: String
    var display: String
    var model: String
    let colorHex: String
    var effort: String
    var worker: Bool
    var write: Bool
    let specialization: String
    let models: [ModelOption]
}

struct SessionItem: Identifiable, Hashable {
    let id: String
    let title: String
    let thinker: String
    let turns: Int
    let updated: Double
    var preview: String = ""
}

struct ChatEntry: Identifiable {
    let id: String
    let role: String // "user" | "assistant" | "system" | "shell_*"
    let agent: String
    var text: String
    var thinking: String = ""
    var tools: [String] = []
    var attachments: [AttachmentItem] = []
    var isStreaming: Bool = false
}

struct ActiveTaskItem: Identifiable {
    let id: String
    let agent: String
    var status: String
    var role: String
    var error: String
}

struct NodeNote: Identifiable {
    let id: String = UUID().uuidString
    var text: String
}

enum BoardRank {
    static let count = 5
    static let lineY: [CGFloat] = [140, 270, 400, 530, 660]
    static let labels = ["LINE 1 · MAIN", "LINE 2", "LINE 3", "LINE 4", "LINE 5"]

    static func y(for rank: Int) -> CGFloat {
        let clamped = max(1, min(count, rank))
        return lineY[clamped - 1]
    }

    static func nearestRank(for y: CGFloat) -> Int {
        var bestRank = 1
        var bestDist = CGFloat.greatestFiniteMagnitude
        for (idx, ly) in lineY.enumerated() {
            let d = abs(y - ly)
            if d < bestDist {
                bestDist = d
                bestRank = idx + 1
            }
        }
        return bestRank
    }
}

struct BoardNode: Identifiable {
    let id: String
    var agent: String
    var model: String
    var role: String
    var thinking: String
    var write: Bool
    var prompt: String
    var notes: [NodeNote] = []
    var isMinimized: Bool = false
    var position: CGPoint
    var dependsOn: [String]
    var rank: Int = 1
}

struct AgentPresetNode: Codable, Equatable {
    var id: String
    var agent: String
    var model: String
    var role: String
    var thinking: String
    var write: Bool
    var prompt: String
    var x: Double
    var y: Double
    var dependsOn: [String]
    var rank: Int?
}

struct AgentPreset: Identifiable, Codable, Equatable {
    var id: String
    var name: String
    var mode: String
    var nodes: [AgentPresetNode]
}

enum AgentPresetStorage {
    private static let key = "code772.agentPresets"

    static func load() -> [AgentPreset] {
        guard let data = UserDefaults.standard.data(forKey: key),
              let decoded = try? JSONDecoder().decode([AgentPreset].self, from: data) else {
            return []
        }
        return decoded
    }

    static func save(_ presets: [AgentPreset]) {
        if let data = try? JSONEncoder().encode(presets) {
            UserDefaults.standard.set(data, forKey: key)
        }
    }
}

enum AppViewMode: String, CaseIterable {
    case chat = "Chat"
    case terminal = "Terminal"
    case orchestration = "Orchestration"
    case tasks = "Tasks"
    case sessions = "Sessions"
    case meter = "Meter"
    case plugins = "Plugins"
}

enum InputTarget: String {
    case agent
    case terminal
}

/// Per-tab conversation state. The visible tab lives in `CockpitStore.live`; hidden tabs are parked
/// in a snapshot dictionary so switching tabs is instant and background turns keep streaming.
struct TabSnapshot {
    var messages: [ChatEntry] = []
    var workerStreams: [ChatEntry] = []
    var activities: [AgentActivity] = []
    var activeTasks: [ActiveTaskItem] = []
    var boardNodes: [BoardNode] = []
}

/// A browser-style open session tab (vertical tabs bar).
struct SessionTab: Identifiable, Equatable {
    let id: String
    var sessionId: String
    var title: String
    var thinker: String
    var draft: String = ""
    var attachments: [AttachmentItem] = []
    var scrollAnchor: String?
    var wasAtBottom = true

    static let untitled = "New Session"
}

@MainActor
@Observable
final class CockpitStore {
    var connected = false
    var phase = "idle"
    var statusText = ""
    var lastError: String?

    var cwd = NSHomeDirectory()
    var thinker = "gemini"
    var thinkerWrite = false
    var mode = "auto"
    var sessionId = ""

    var agents: [AgentConfig] = []
    var sessions: [SessionItem] = []
    var activeView: AppViewMode = .chat

    // MARK: Tabs & per-tab state

    /// State of the visible tab. Hidden tabs are kept in `parkedSnapshots`.
    var live = TabSnapshot()
    var tabs: [SessionTab]
    var activeTabId: String
    /// Tabs whose turns are currently in flight (multiple tabs can run concurrently).
    var runningTabIds: Set<String> = []
    var draft = ""
    var pendingAttachments: [AttachmentItem] = []
    var pinnedSessionIds: Set<String> = Set(UserDefaults.standard.stringArray(forKey: "code772.pinnedSessions") ?? [])
    var pluginLinks: [PluginLinkItem] = PluginLinkStorage.load()
    var agentPresets: [AgentPreset] = AgentPresetStorage.load()

    func saveCurrentSetupAsPreset(name: String) {
        let clean = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty, !boardNodes.isEmpty else { return }
        let presetNodes = boardNodes.map { n in
            AgentPresetNode(
                id: n.id,
                agent: n.agent,
                model: n.model,
                role: n.role,
                thinking: n.thinking,
                write: n.write,
                prompt: n.prompt,
                x: Double(n.position.x),
                y: Double(n.position.y),
                dependsOn: n.dependsOn,
                rank: n.rank
            )
        }
        let preset = AgentPreset(id: UUID().uuidString, name: clean, mode: mode, nodes: presetNodes)
        agentPresets.removeAll { $0.name.lowercased() == clean.lowercased() }
        agentPresets.insert(preset, at: 0)
        AgentPresetStorage.save(agentPresets)
    }

    func applyPreset(_ preset: AgentPreset) {
        boardNodes = preset.nodes.map { n in
            let r = n.rank ?? BoardRank.nearestRank(for: CGFloat(n.y))
            return BoardNode(
                id: n.id,
                agent: n.agent,
                model: n.model,
                role: n.role,
                thinking: n.thinking,
                write: n.write,
                prompt: n.prompt,
                notes: [],
                isMinimized: true,
                position: CGPoint(x: CGFloat(n.x), y: BoardRank.y(for: r)),
                dependsOn: n.dependsOn,
                rank: r
            )
        }
        if !preset.mode.isEmpty {
            mode = preset.mode
            setMode(preset.mode)
        }
        syncNodesToBridge()
    }

    func deletePreset(_ id: String) {
        agentPresets.removeAll { $0.id == id }
        AgentPresetStorage.save(agentPresets)
    }

    func openInWezTerm() {
        if let err = WezTermLauncher.launch(cwd: cwd, nodes: boardNodes) {
            lastError = err
        }
    }

    func openPresetInWezTerm(_ preset: AgentPreset) {
        applyPreset(preset)
        openInWezTerm()
    }

    func upsertPluginLink(_ item: PluginLinkItem) {
        if let idx = pluginLinks.firstIndex(where: { $0.id == item.id }) {
            pluginLinks[idx] = item
        } else {
            pluginLinks.insert(item, at: 0)
        }
        PluginLinkStorage.save(pluginLinks)
    }

    func deletePluginLink(_ id: String) {
        if let item = pluginLinks.first(where: { $0.id == id }), !item.localPath.isEmpty {
            try? FileManager.default.removeItem(atPath: item.localPath)
        }
        pluginLinks.removeAll { $0.id == id }
        PluginLinkStorage.save(pluginLinks)
    }

    func reloadPlugins() {
        pluginLinks = PluginLinkStorage.load()
    }

    func installRepoPlugin(url: String) {
        let cleaned = url.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !cleaned.isEmpty else { return }
        let lastSeg = cleaned
            .trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            .split(separator: "/")
            .last
            .map(String.init) ?? "plugin"
        let repoName = lastSeg.hasSuffix(".git") ? String(lastSeg.dropLast(4)) : lastSeg
        let item = PluginLinkItem(
            id: UUID().uuidString,
            name: repoName,
            value: cleaned,
            enabled: true,
            installStatus: "installing",
            localPath: ""
        )
        upsertPluginLink(item)
        client?.send(["cmd": "install_plugin", "id": item.id, "url": cleaned, "name": repoName])
    }

    /// Detects GitHub repo URLs mentioned in a chat install prompt and registers them in Plugins.
    private func registerGitHubRepoFromChatIfNeeded(_ text: String) {
        let lower = text.lowercased()
        guard lower.contains("github.com/"),
              lower.contains("install") || lower.contains("plugin") || lower.contains("skill") || lower.contains("clone") else {
            return
        }
        let pattern = #"https?://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"#
        guard let regex = try? NSRegularExpression(pattern: pattern),
              let match = regex.firstMatch(in: text, range: NSRange(location: 0, length: (text as NSString).length)) else {
            return
        }
        let url = (text as NSString).substring(with: match.range)
        if !pluginLinks.contains(where: { $0.value.lowercased() == url.lowercased() }) {
            let repoName = url.split(separator: "/").last.map(String.init) ?? "plugin"
            upsertPluginLink(PluginLinkItem(
                id: UUID().uuidString,
                name: repoName.hasSuffix(".git") ? String(repoName.dropLast(4)) : repoName,
                value: url,
                enabled: true,
                installStatus: "installed",
                localPath: ""
            ))
        }
    }

    @ObservationIgnored private var parkedSnapshots: [String: TabSnapshot] = [:]
    @ObservationIgnored private var pendingNewTabId: String?

    var messages: [ChatEntry] {
        get { live.messages }
        set { live.messages = newValue }
    }
    var workerStreams: [ChatEntry] {
        get { live.workerStreams }
        set { live.workerStreams = newValue }
    }
    var activities: [AgentActivity] {
        get { live.activities }
        set { live.activities = newValue }
    }
    var activeTasks: [ActiveTaskItem] {
        get { live.activeTasks }
        set { live.activeTasks = newValue }
    }
    var boardNodes: [BoardNode] {
        get { live.boardNodes }
        set { live.boardNodes = newValue }
    }
    var showNodeSetup = false
    var inputTarget: InputTarget = .agent

    var activeTab: SessionTab? { tabs.first(where: { $0.id == activeTabId }) }

    var isRunning: Bool { !runningTabIds.isEmpty }

    var isActiveTabRunning: Bool { runningTabIds.contains(activeTabId) }

    func isTabRunning(_ tabId: String) -> Bool { runningTabIds.contains(tabId) }

    var thinkerNodes: [BoardNode] {
        boardNodes.filter { $0.role == "Thinker" }
    }

    var thinkerNode: BoardNode? {
        thinkerNodes.first
    }

    var hasConfiguredThinker: Bool {
        !thinkerNodes.isEmpty
    }

    func setNodeRole(_ nodeId: String, role: String) {
        if let idx = boardNodes.firstIndex(where: { $0.id == nodeId }) {
            boardNodes[idx].role = role
        }
        syncNodesToBridge()
    }

    /// Pushes the board to the bridge.
    ///
    /// The authoritative payload is the full per-node list (`save_board_nodes`): EVERY node is
    /// sent with its own id, agent, model, thinking/effort, role, write, rank and depends_on —
    /// nothing is deduplicated by agent, so e.g. three Gemini nodes stay three distinct nodes.
    /// The legacy per-agent toggles (thinker / worker enable) are also refreshed so agent-level
    /// state stays consistent; they're derived from the node list, not a replacement for it.
    func syncNodesToBridge() {
        let snapshot = boardNodes
        let agentsSnapshot = agents

        if let t = snapshot.first(where: { $0.role == "Thinker" }) {
            thinker = t.agent
            setThinker(t.agent, write: t.write)
            if !t.model.isEmpty { setModel(t.agent, model: t.model) }
            if !t.thinking.isEmpty { setEffort(t.agent, effort: t.thinking) }
        }
        let workers = snapshot.filter { $0.role == "Worker" }
        for ag in agentsSnapshot {
            let agentWorkers = workers.filter { $0.agent == ag.id }
            if let wn = agentWorkers.first {
                // Agent-level write flag is on if any instance of that agent may write.
                setWorker(ag.id, enabled: true, write: agentWorkers.contains(where: \.write))
                if !wn.model.isEmpty { setModel(ag.id, model: wn.model) }
                if !wn.thinking.isEmpty { setEffort(ag.id, effort: wn.thinking) }
            } else {
                setWorker(ag.id, enabled: false)
            }
        }
        saveBoardNodesToBridge(snapshot)
    }

    /// Serializes every board node individually (no per-agent dedup).
    func serializedBoardNodes(_ nodes: [BoardNode]? = nil) -> [[String: Any]] {
        (nodes ?? boardNodes).map { n in
            [
                "id": n.id,
                "agent": n.agent,
                "model": n.model,
                "role": n.role,
                "thinking": n.thinking,
                "effort": n.thinking,
                "write": n.write,
                "prompt": n.prompt,
                "notes": n.notes.map(\.text).filter { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty },
                "x": Double(n.position.x),
                "y": Double(n.position.y),
                "depends_on": n.dependsOn,
                "rank": n.rank,
            ]
        }
    }

    func saveBoardNodesToBridge(_ nodes: [BoardNode]? = nil) {
        guard !sessionId.isEmpty else { return }
        client?.send(["cmd": "save_board_nodes", "session_id": sessionId, "nodes": serializedBoardNodes(nodes)])
    }

    private var client: BridgeClient?

    init() {
        let first = SessionTab(id: UUID().uuidString, sessionId: "", title: SessionTab.untitled, thinker: "gemini")
        self.tabs = [first]
        self.activeTabId = first.id
        self.pendingNewTabId = first.id
        let client = BridgeClient(
            onEvent: { [weak self] payload in
                Task { @MainActor in
                    self?.handleEvent(payload)
                }
            },
            onExit: { [weak self] reason in
                Task { @MainActor in
                    self?.connected = false
                    self?.runningTabIds.removeAll()
                    self?.lastError = reason
                }
            }
        )
        self.client = client
        client.start()
    }

    func restartBridge() {
        lastError = nil
        client?.start()
    }

    func modelsForAgent(_ agentId: String) -> [ModelOption] {
        agents.first(where: { $0.id == agentId })?.models ?? []
    }

    func effortsFor(agentId: String, modelId: String) -> [String] {
        if let m = modelsForAgent(agentId).first(where: { $0.id == modelId }), !m.efforts.isEmpty {
            return m.efforts
        }
        return ["low", "medium", "high"]
    }

    /// Short model label (e.g. `Opus 4.6`) for a node's selected model.
    func modelShortLabel(agentId: String, modelId: String) -> String {
        if let m = modelsForAgent(agentId).first(where: { $0.id == modelId }) {
            return m.short
        }
        return modelId.isEmpty ? agentLabel(agentId) : modelId
    }

    func agentLabel(_ agentId: String) -> String {
        switch agentId {
        case "gemini": return "Gemini"
        case "claude": return "Claude"
        case "codex": return "Codex 1"
        case "codex2": return "Codex 2"
        case "codex3": return "Codex 3"
        default: return agentId.capitalized
        }
    }

    private static let shellCommands: Set<String> = [
        "cd", "ls", "ll", "la", "pwd", "mkdir", "rmdir", "rm", "cp", "mv", "touch",
        "cat", "head", "tail", "less", "more", "grep", "egrep", "rg", "find", "fd",
        "git", "gh", "python", "python3", "pip", "pip3", "uv", "pytest",
        "node", "npm", "npx", "pnpm", "yarn", "bun", "deno",
        "cargo", "rustc", "swift", "swiftc", "xcodebuild", "go", "java", "javac",
        "brew", "open", "code", "clear", "echo", "printf", "export", "env", "printenv",
        "which", "where", "whoami", "uname", "hostname", "date", "cal", "uptime",
        "ps", "top", "kill", "killall", "lsof", "curl", "wget", "ping", "dig", "ssh", "scp",
        "tar", "zip", "unzip", "gzip", "chmod", "chown", "ln", "df", "du", "wc", "sort", "uniq",
        "sed", "awk", "xargs", "make", "cmake", "docker", "kubectl", "man", "tree", "jq"
    ]

    func isTerminalCommand(_ input: String) -> Bool {
        let trimmed = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }
        if inputTarget == .terminal { return true }
        if !hasConfiguredThinker { return true }
        return trimmed.hasPrefix("!")
    }

    // MARK: Attachments

    func addAttachment(url: URL) {
        let item = AttachmentItem.from(url: url)
        if !pendingAttachments.contains(where: { $0.url == item.url }) {
            pendingAttachments.append(item)
        }
    }

    func addAttachments(_ urls: [URL]) {
        urls.forEach { addAttachment(url: $0) }
    }

    func removeAttachment(_ id: String) {
        pendingAttachments.removeAll { $0.id == id }
    }

    func dismissWorkerStreams() {
        workerStreams.removeAll()
        activities.removeAll { !$0.isLive }
    }

    private func isWorkerStream(streamId: String, agent: String, state: TabSnapshot) -> Bool {
        if streamId.hasPrefix("thinker-") { return false }
        if streamId.hasPrefix("worker-") { return true }
        if streamId.hasPrefix("board-") {
            let nodeId = String(streamId.dropFirst("board-".count))
            if let node = state.boardNodes.first(where: { $0.id == nodeId }) {
                return node.role != "Thinker"
            }
        }
        if state.boardNodes.contains(where: { $0.role == "Thinker" && $0.agent == agent }) { return false }
        return agent != thinker && !state.activeTasks.isEmpty
    }

    // MARK: Turns

    func sendPrompt(_ text: String) {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let attached = pendingAttachments
        guard !trimmed.isEmpty || !attached.isEmpty else { return }
        lastError = nil

        if attached.isEmpty && isTerminalCommand(trimmed) {
            let cmd = trimmed.hasPrefix("!") ? String(trimmed.dropFirst()).trimmingCharacters(in: .whitespaces) : trimmed
            if cmd == "clear" {
                messages.removeAll()
                return
            }
            messages.append(ChatEntry(id: UUID().uuidString, role: "shell_cmd", agent: "terminal", text: "$ \(cmd)"))
            client?.send(["cmd": "run_shell", "command": cmd])
            return
        }

        guard !isActiveTabRunning else { return }
        registerGitHubRepoFromChatIfNeeded(trimmed)
        pendingAttachments.removeAll()
        messages.append(ChatEntry(
            id: UUID().uuidString,
            role: "user",
            agent: "user",
            text: trimmed,
            attachments: attached
        ))
        beginTurn(titleHint: trimmed.isEmpty ? (attached.first?.name ?? "") : trimmed)
        phase = "thinking"

        var payload: [String: Any] = ["cmd": "send", "text": trimmed, "session_id": sessionId]
        if thinkerNodes.count > 1 {
            let sorted = thinkerNodes.sorted {
                $0.rank != $1.rank ? $0.rank < $1.rank : $0.position.x < $1.position.x
            }
            payload["thinkers"] = sorted.map { n in
                [
                    "id": n.id,
                    "agent": n.agent,
                    "model": n.model,
                    "thinking": n.thinking,
                    "write": n.write,
                    "rank": n.rank,
                    "depends_on": n.dependsOn,
                ]
            }
        }
        if !attached.isEmpty {
            payload["attachments"] = attached.map(\.bridgePayload)
        }
        client?.send(payload)
    }

    private func beginTurn(titleHint: String) {
        activeTasks.removeAll()
        activities.removeAll()
        workerStreams.removeAll()
        runningTabIds.insert(activeTabId)
        if let idx = tabs.firstIndex(where: { $0.id == activeTabId }), tabs[idx].title == SessionTab.untitled {
            let hint = titleHint.split(whereSeparator: \.isNewline).first.map(String.init) ?? titleHint
            if !hint.isEmpty { tabs[idx].title = String(hint.prefix(48)) }
        }
    }

    func runBoard() {
        guard !isActiveTabRunning, !boardNodes.isEmpty else { return }
        lastError = nil

        // Sync Thinker/Worker config from nodes before running
        if let thinkerNode = boardNodes.first(where: { $0.role.lowercased() == "thinker" }) {
            setThinker(thinkerNode.agent, write: thinkerNode.write)
            setModel(thinkerNode.agent, model: thinkerNode.model)
            setEffort(thinkerNode.agent, effort: thinkerNode.thinking)
        }

        let lastUserPrompt = messages.last(where: { $0.role == "user" && !$0.text.hasPrefix("▶") })?.text ?? ""
        let tasksPayload: [[String: Any]] = boardNodes.map { n in
            let combinedNotes = n.notes
                .map { $0.text.trimmingCharacters(in: .whitespacesAndNewlines) }
                .filter { !$0.isEmpty }
                .joined(separator: " | ")
            var finalPrompt = [n.prompt, combinedNotes]
                .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
                .filter { !$0.isEmpty }
                .joined(separator: "\n")
            if finalPrompt.isEmpty && n.role == "Thinker" && !lastUserPrompt.isEmpty {
                finalPrompt = lastUserPrompt
            }
            return [
                "id": n.id,
                "agent": n.agent,
                "model": n.model,
                "role": n.role,
                "thinking": n.thinking,
                "write": n.write,
                "depends_on": n.dependsOn,
                "rank": n.rank,
                "prompt": finalPrompt.isEmpty ? "Execute as \(n.role)" : finalPrompt
            ]
        }
        messages.append(ChatEntry(
            id: UUID().uuidString,
            role: "user",
            agent: "user",
            text: "▶ Run Orchestration (\(boardNodes.count) nodes)"
        ))
        beginTurn(titleHint: "Orchestration run")
        phase = "running workflow"
        client?.send(["cmd": "run_board", "session_id": sessionId, "tasks": tasksPayload])
    }

    func cancelTurn() {
        client?.send(["cmd": "cancel", "session_id": sessionId])
    }

    // MARK: Sessions & tabs

    /// "+ New Tab" / New Session: opens a fresh session in a new tab.
    func newSession() {
        // The visible tab is already an untouched, unsaved new session: just focus it.
        if let tab = activeTab, isPristine(tab), !isTabRunning(tab.id),
           !sessions.contains(where: { $0.id == tab.sessionId }) {
            activeView = .chat
            return
        }
        parkActiveTab()
        let tab = SessionTab(id: UUID().uuidString, sessionId: "", title: SessionTab.untitled, thinker: thinker)
        let insertAt = (tabs.firstIndex(where: { $0.id == activeTabId }) ?? (tabs.count - 1)) + 1
        tabs.insert(tab, at: min(insertAt, tabs.count))
        activate(tab)
    }

    /// Opens a saved session as a tab (or focuses it if already open).
    func openSession(_ id: String) {
        if let existing = tabs.first(where: { $0.sessionId == id }) {
            switchToTab(existing.id)
            return
        }
        let meta = sessions.first(where: { $0.id == id })
        let tab = SessionTab(
            id: UUID().uuidString,
            sessionId: id,
            title: meta?.title ?? "Session",
            thinker: meta?.thinker ?? thinker
        )
        if let current = activeTab, isPristine(current), !isTabRunning(current.id),
           let idx = tabs.firstIndex(where: { $0.id == current.id }) {
            // Reuse an untouched "New Session" tab instead of piling up empty tabs.
            tabs[idx] = tab
            activate(tab)
        } else {
            parkActiveTab()
            let insertAt = (tabs.firstIndex(where: { $0.id == activeTabId }) ?? (tabs.count - 1)) + 1
            tabs.insert(tab, at: min(insertAt, tabs.count))
            activate(tab)
        }
    }

    /// Back-compat alias used by older call sites.
    func loadSession(_ id: String) {
        openSession(id)
    }

    func switchToTab(_ id: String) {
        guard id != activeTabId, let tab = tabs.first(where: { $0.id == id }) else { return }
        parkActiveTab()
        activate(tab)
    }

    func closeTab(_ id: String) {
        guard let idx = tabs.firstIndex(where: { $0.id == id }) else { return }
        if tabs.count == 1 {
            newSessionReplacingOnlyTab()
            return
        }
        if id == activeTabId {
            let neighbor = idx + 1 < tabs.count ? tabs[idx + 1] : tabs[idx - 1]
            switchToTab(neighbor.id)
        }
        tabs.removeAll { $0.id == id }
        parkedSnapshots.removeValue(forKey: id)
        if pendingNewTabId == id { pendingNewTabId = nil }
    }

    func saveScrollState(tabId: String, anchor: String?, atBottom: Bool) {
        guard let idx = tabs.firstIndex(where: { $0.id == tabId }) else { return }
        if tabs[idx].scrollAnchor != anchor || tabs[idx].wasAtBottom != atBottom {
            tabs[idx].scrollAnchor = anchor
            tabs[idx].wasAtBottom = atBottom
        }
    }

    func renameSession(_ id: String, title: String) {
        let clean = title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return }
        for i in tabs.indices where tabs[i].sessionId == id {
            tabs[i].title = clean
        }
        client?.send(["cmd": "rename_session", "id": id, "title": clean])
    }

    func deleteSession(_ id: String) {
        if pinnedSessionIds.contains(id) { togglePin(id) }
        for tab in tabs where tab.sessionId == id && !isTabRunning(tab.id) {
            closeTab(tab.id)
        }
        sessions.removeAll { $0.id == id }
        client?.send(["cmd": "delete_session", "id": id])
    }

    func togglePin(_ id: String) {
        if pinnedSessionIds.contains(id) {
            pinnedSessionIds.remove(id)
        } else {
            pinnedSessionIds.insert(id)
        }
        UserDefaults.standard.set(Array(pinnedSessionIds), forKey: "code772.pinnedSessions")
    }

    private func isPristine(_ tab: SessionTab) -> Bool {
        tab.id == activeTabId
            ? live.messages.isEmpty && draft.isEmpty && pendingAttachments.isEmpty
            : (parkedSnapshots[tab.id]?.messages.isEmpty ?? true) && tab.draft.isEmpty && tab.attachments.isEmpty
    }

    private func newSessionReplacingOnlyTab() {
        guard let only = tabs.first else { return }
        let tab = SessionTab(id: UUID().uuidString, sessionId: "", title: SessionTab.untitled, thinker: thinker)
        tabs = [tab]
        parkedSnapshots.removeValue(forKey: only.id)
        activate(tab)
    }

    /// Saves the visible tab's draft, attachments and conversation into the parked store.
    private func parkActiveTab() {
        guard let idx = tabs.firstIndex(where: { $0.id == activeTabId }) else { return }
        tabs[idx].draft = draft
        tabs[idx].attachments = pendingAttachments
        parkedSnapshots[activeTabId] = live
    }

    private func activate(_ tab: SessionTab) {
        activeTabId = tab.id
        live = parkedSnapshots.removeValue(forKey: tab.id) ?? TabSnapshot()
        draft = tab.draft
        pendingAttachments = tab.attachments
        activeView = .chat
        if tab.sessionId.isEmpty {
            pendingNewTabId = tab.id
            client?.send(["cmd": "new_session", "keep_running": true])
        } else {
            sessionId = tab.sessionId
            if !live.boardNodes.isEmpty {
                syncNodesToBridge()
            }
            client?.send(["cmd": "load_session", "id": tab.sessionId, "keep_running": true])
        }
    }

    private func syncTabTitlesFromSessions() {
        var updated = tabs
        for i in updated.indices {
            guard let meta = sessions.first(where: { $0.id == updated[i].sessionId }) else { continue }
            if !meta.title.isEmpty, meta.title != "New session", meta.title != "Untitled" {
                updated[i].title = meta.title
            }
            updated[i].thinker = meta.thinker
        }
        if updated != tabs { tabs = updated }
    }

    // MARK: Bridge config commands

    func setThinker(_ agent: String, write: Bool? = nil) {
        var payload: [String: Any] = ["cmd": "set_thinker", "agent": agent]
        if let write { payload["write"] = write }
        client?.send(payload)
    }

    func setThinkerWrite(_ write: Bool) {
        client?.send(["cmd": "set_thinker", "write": write])
    }

    func setWorker(_ agent: String, enabled: Bool? = nil, write: Bool? = nil) {
        var payload: [String: Any] = ["cmd": "set_worker", "agent": agent]
        if let enabled { payload["enabled"] = enabled }
        if let write { payload["write"] = write }
        client?.send(payload)
    }

    func setModel(_ agent: String, model: String) {
        client?.send(["cmd": "set_model", "agent": agent, "model": model])
    }

    func setEffort(_ agent: String, effort: String) {
        client?.send(["cmd": "set_effort", "agent": agent, "effort": effort])
    }

    func setMode(_ mode: String) {
        client?.send(["cmd": "set_mode", "mode": mode])
    }

    func setCwd(_ path: String) {
        client?.send(["cmd": "set_cwd", "path": path])
    }

    // MARK: Board

    /// Next unique node id (`n<k>`). Every board node gets its own id, so the same agent
    /// (e.g. three Gemini nodes) can appear any number of times with independent config.
    private func nextBoardNodeId() -> String {
        let used = Set(boardNodes.map(\.id))
        var k = (boardNodes.compactMap { Int($0.id.dropFirst()) }.max() ?? 0) + 1
        while used.contains("n\(k)") { k += 1 }
        return "n\(k)"
    }

    /// Spawns a new node for `aid`. Duplicates of the same agent are always allowed.
    /// - Parameter dropPoint: canvas point where the node was dropped (y snaps to the nearest Line 1-5).
    ///   When nil, the node is auto-placed in the next free slot.
    @discardableResult
    func addBoardNode(agent aid: String = "claude", at dropPoint: CGPoint? = nil) -> String {
        let nodeId = nextBoardNodeId()
        let isFirst = boardNodes.isEmpty
        let agentCfg = agents.first(where: { $0.id == aid })
        let mid = agentCfg?.model ?? modelsForAgent(aid).first?.id ?? ""
        let eff = agentCfg?.effort ?? effortsFor(agentId: aid, modelId: mid).first ?? "low"

        let rank: Int
        let x: CGFloat
        if let p = dropPoint {
            rank = BoardRank.nearestRank(for: p.y)
            x = max(140, p.x)
        } else {
            rank = min(BoardRank.count, (boardNodes.count / 3) + 1)
            let occupiedX = boardNodes.filter { $0.rank == rank }.map(\.position.x)
            var candidate: CGFloat = 280
            while occupiedX.contains(where: { abs($0 - candidate) < 120 }) { candidate += 160 }
            x = candidate
        }

        let node = BoardNode(
            id: nodeId,
            agent: aid,
            model: mid,
            role: isFirst ? "Thinker" : "Worker",
            thinking: eff,
            write: false,
            prompt: "",
            notes: [],
            isMinimized: true,
            position: CGPoint(x: x, y: BoardRank.y(for: rank)),
            dependsOn: [],
            rank: rank
        )
        boardNodes.append(node)
        syncNodesToBridge()
        return nodeId
    }

    func removeBoardNode(_ id: String) {
        boardNodes.removeAll { $0.id == id }
        for idx in boardNodes.indices {
            boardNodes[idx].dependsOn.removeAll { $0 == id }
        }
        saveBoardNodesToBridge()
    }

    func toggleDependency(from sourceId: String, to targetId: String) {
        guard sourceId != targetId,
              let idx = boardNodes.firstIndex(where: { $0.id == targetId }) else { return }
        if boardNodes[idx].dependsOn.contains(sourceId) {
            boardNodes[idx].dependsOn.removeAll { $0 == sourceId }
        } else {
            boardNodes[idx].dependsOn.append(sourceId)
        }
        saveBoardNodesToBridge()
    }

    /// Parallel Fan-Out. When Line 1 (rank == 1) anchors and other workers exist, every
    /// worker depends directly on all Line 1 node ids (serial worker→worker chains are
    /// cleared) and is spread on Line 2 with non-overlapping X. When there are no Line 1
    /// nodes, or every node sits on the same line, all dependencies are cleared so every
    /// node runs at once.
    func connectAllParallel() {
        guard !boardNodes.isEmpty else { return }
        let anchorIds = boardNodes.filter { $0.rank == 1 }.map(\.id)
        let anchorSet = Set(anchorIds)
        let allSameRank = Set(boardNodes.map(\.rank)).count <= 1

        if anchorIds.isEmpty || allSameRank {
            for idx in boardNodes.indices { boardNodes[idx].dependsOn = [] }
        } else {
            // Workers in left-to-right order so the respread keeps their relative order.
            let workerIdx = boardNodes.indices
                .filter { !anchorSet.contains(boardNodes[$0].id) }
                .sorted { boardNodes[$0].position.x < boardNodes[$1].position.x }
            let spacing: CGFloat = 180
            let anchorXs = boardNodes.filter { anchorSet.contains($0.id) }.map(\.position.x)
            let centerX = anchorXs.reduce(0, +) / CGFloat(anchorXs.count)
            let span = spacing * CGFloat(workerIdx.count - 1)
            let startX = max(140, centerX - span / 2)

            for idx in boardNodes.indices where anchorSet.contains(boardNodes[idx].id) {
                boardNodes[idx].dependsOn = []
            }
            for (i, idx) in workerIdx.enumerated() {
                boardNodes[idx].dependsOn = anchorIds
                boardNodes[idx].rank = 2
                boardNodes[idx].position = CGPoint(
                    x: startX + spacing * CGFloat(i),
                    y: BoardRank.y(for: 2)
                )
            }
        }
        syncNodesToBridge()
    }

    // MARK: Bridge events

    private static let turnScopedEvents: Set<String> = [
        "message_start", "chunk", "thinking", "tool", "tool_result", "message_end", "plan", "task"
    ]

    private func tabIdForSession(_ sid: String?) -> String? {
        if let sid, !sid.isEmpty, let tab = tabs.first(where: { $0.sessionId == sid }) {
            return tab.id
        }
        return nil
    }

    private func handleEvent(_ msg: [String: Any]) {
        guard let type = msg["type"] as? String else { return }
        let eventSid = msg["session_id"] as? String

        // Streaming events route to the tab matching event session_id (supports concurrent tabs).
        if Self.turnScopedEvents.contains(type) {
            let targetTabId = tabIdForSession(eventSid) ?? (runningTabIds.count == 1 ? runningTabIds.first : activeTabId)
            if let rt = targetTabId, rt != activeTabId {
                guard tabs.contains(where: { $0.id == rt }) else { return } // tab was closed
                applyTurnEvent(type, msg, to: &parkedSnapshots[rt, default: TabSnapshot()])
            } else {
                applyTurnEvent(type, msg, to: &live)
            }
            return
        }

        switch type {
        case "ready", "config_updated":
            connected = true
            if let cwd = msg["cwd"] as? String { self.cwd = cwd }
            if let thinker = msg["thinker"] as? String { self.thinker = thinker }
            if let tw = msg["thinker_write"] as? Bool { self.thinkerWrite = tw }
            if let mode = msg["mode"] as? String { self.mode = mode }
            if let sid = msg["session_id"] as? String {
                self.sessionId = sid
                if type == "ready" { assignPendingSession(sid) }
            }
            if let rawAgents = msg["agents"] as? [[String: Any]] {
                self.agents = rawAgents.compactMap { parseAgent($0) }
            }
            if let rawSessions = msg["sessions"] as? [[String: Any]] {
                self.sessions = rawSessions.compactMap { parseSession($0) }
                syncTabTitlesFromSessions()
            }
        case "sessions_list":
            if let rawSessions = msg["sessions"] as? [[String: Any]] {
                self.sessions = rawSessions.compactMap { parseSession($0) }
                syncTabTitlesFromSessions()
            }
        case "session_loaded":
            let sid = msg["session_id"] as? String ?? ""
            guard sid == activeTab?.sessionId || activeTab?.sessionId.isEmpty == true else { break }
            self.sessionId = sid
            if let idx = tabs.firstIndex(where: { $0.id == activeTabId }) {
                tabs[idx].sessionId = sid
            }
            if let rawMsgs = msg["messages"] as? [[String: Any]],
               live.messages.isEmpty || rawMsgs.count >= live.messages.count {
                self.messages = rawMsgs.map { m in
                    ChatEntry(
                        id: UUID().uuidString,
                        role: m["role"] as? String ?? "assistant",
                        agent: m["agent"] as? String ?? thinker,
                        text: m["text"] as? String ?? ""
                    )
                }
            }
            // Restore this session's saved agent/node setup (or synthesize default Thinker node)
            if let rawNodes = msg["board_nodes"] as? [[String: Any]], !rawNodes.isEmpty {
                self.boardNodes = rawNodes.enumerated().map { idx, n in
                    let rawY = CGFloat((n["y"] as? Double) ?? Double(BoardRank.y(for: min(BoardRank.count, (idx / 3) + 1))))
                    let r = (n["rank"] as? Int) ?? BoardRank.nearestRank(for: rawY)
                    return BoardNode(
                        id: n["id"] as? String ?? "n\(idx + 1)",
                        agent: n["agent"] as? String ?? thinker,
                        model: n["model"] as? String ?? "",
                        role: n["role"] as? String ?? (idx == 0 ? "Thinker" : "Worker"),
                        thinking: n["thinking"] as? String ?? "low",
                        write: n["write"] as? Bool ?? false,
                        prompt: n["prompt"] as? String ?? "",
                        notes: ((n["notes"] as? [String]) ?? []).map { NodeNote(text: $0) },
                        isMinimized: true,
                        position: CGPoint(
                            x: CGFloat((n["x"] as? Double) ?? Double(280 + (idx % 3) * 160)),
                            y: BoardRank.y(for: r)
                        ),
                        dependsOn: n["depends_on"] as? [String] ?? [],
                        rank: r
                    )
                }
                syncNodesToBridge()
            } else if self.boardNodes.isEmpty, let loadedThinker = msg["thinker"] as? String, !loadedThinker.isEmpty {
                let agentCfg = agents.first(where: { $0.id == loadedThinker })
                let mid = agentCfg?.model ?? modelsForAgent(loadedThinker).first?.id ?? ""
                let eff = agentCfg?.effort ?? effortsFor(agentId: loadedThinker, modelId: mid).first ?? "low"
                self.boardNodes = [
                    BoardNode(
                        id: "n1",
                        agent: loadedThinker,
                        model: mid,
                        role: "Thinker",
                        thinking: eff,
                        write: thinkerWrite,
                        prompt: "",
                        notes: [],
                        isMinimized: true,
                        position: CGPoint(x: 320, y: 280),
                        dependsOn: []
                    )
                ]
                syncNodesToBridge()
            }
        case "cleared":
            let sid = msg["session_id"] as? String ?? ""
            let targetTab = pendingNewTabId
            assignPendingSession(sid)
            if targetTab == nil || targetTab == activeTabId {
                if !sid.isEmpty { self.sessionId = sid }
                if !isActiveTabRunning {
                    let existingNodes = live.boardNodes
                    live = TabSnapshot()
                    live.boardNodes = existingNodes
                    if !existingNodes.isEmpty {
                        saveBoardNodesToBridge()
                    }
                }
            }
            if !isRunning { phase = "idle" }
        case "phase":
            phase = msg["text"] as? String ?? ""
        case "status":
            statusText = msg["text"] as? String ?? ""
        case "plugin_installed":
            let pid = msg["id"] as? String ?? ""
            let status = msg["status"] as? String ?? "installed"
            let localPath = msg["local_path"] as? String ?? ""
            if let idx = pluginLinks.firstIndex(where: { $0.id == pid }) {
                pluginLinks[idx].installStatus = status
                if !localPath.isEmpty { pluginLinks[idx].localPath = localPath }
                PluginLinkStorage.save(pluginLinks)
            }
        case "error":
            lastError = msg["text"] as? String ?? "Unknown error"
        case "shell_output":
            let out = msg["output"] as? String ?? ""
            let code = msg["exit_code"] as? Int ?? 0
            let cwdStr = msg["cwd"] as? String ?? cwd
            if !out.isEmpty || code != 0 {
                messages.append(ChatEntry(
                    id: UUID().uuidString,
                    role: code == 0 ? "shell_out" : "shell_err",
                    agent: URL(fileURLWithPath: cwdStr).lastPathComponent,
                    text: out.isEmpty ? "(exit \(code))" : out
                ))
            }
        case "turn_done":
            let finishedTabId = tabIdForSession(eventSid) ?? (runningTabIds.count == 1 ? runningTabIds.first : activeTabId)
            if let rt = finishedTabId, rt != activeTabId {
                if tabs.contains(where: { $0.id == rt }) {
                    finishAllActivities(in: &parkedSnapshots[rt, default: TabSnapshot()])
                }
            } else {
                finishAllActivities(in: &live)
            }
            if let rt = finishedTabId {
                runningTabIds.remove(rt)
            } else {
                runningTabIds.removeAll()
            }
            if !isRunning && phase != "error" && phase != "cancelled" {
                phase = "idle"
            }
        default:
            break
        }
    }

    private func assignPendingSession(_ sid: String) {
        guard !sid.isEmpty, let pid = pendingNewTabId,
              let idx = tabs.firstIndex(where: { $0.id == pid }) else { return }
        tabs[idx].sessionId = sid
        pendingNewTabId = nil
    }

    private func finishAllActivities(in state: inout TabSnapshot) {
        for i in state.activities.indices where state.activities[i].isLive {
            state.activities[i].finish()
        }
        for i in state.messages.indices where state.messages[i].isStreaming {
            state.messages[i].isStreaming = false
        }
    }

    /// Applies one streaming event to a tab's conversation + live agent activity log.
    private func applyTurnEvent(_ type: String, _ msg: [String: Any], to state: inout TabSnapshot) {
        let sid = msg["stream_id"] as? String ?? ""
        switch type {
        case "message_start":
            let streamId = sid.isEmpty ? UUID().uuidString : sid
            let ag = msg["agent"] as? String ?? thinker
            let entry = ChatEntry(id: streamId, role: "assistant", agent: ag, text: "", isStreaming: true)
            let isWorker = isWorkerStream(streamId: streamId, agent: ag, state: state)
            if isWorker {
                if let idx = state.workerStreams.firstIndex(where: { $0.id == streamId }) {
                    state.workerStreams[idx] = entry
                } else {
                    state.workerStreams.append(entry)
                }
            } else {
                state.messages.append(entry)
            }
            let taskId: String = {
                for prefix in ["board-", "worker-"] where streamId.hasPrefix(prefix) {
                    return String(streamId.dropFirst(prefix.count))
                }
                return ""
            }()
            let role: String = {
                if streamId.hasPrefix("board-"),
                   let node = state.boardNodes.first(where: { $0.id == taskId }) {
                    return node.role
                }
                return isWorker ? "Worker" : "Thinker"
            }()
            let activity = AgentActivity(id: streamId, agent: ag, role: role, taskId: taskId, startedAt: Date())
            if let idx = state.activities.firstIndex(where: { $0.id == streamId }) {
                state.activities[idx] = activity
            } else {
                state.activities.append(activity)
            }
        case "chunk":
            let text = msg["text"] as? String ?? ""
            if let idx = state.workerStreams.lastIndex(where: { $0.id == sid }) {
                state.workerStreams[idx].text.append(text)
            } else if let idx = state.messages.lastIndex(where: { $0.id == sid }) {
                state.messages[idx].text.append(text)
            } else {
                state.messages.append(ChatEntry(id: sid.isEmpty ? UUID().uuidString : sid, role: "assistant", agent: thinker, text: text, isStreaming: true))
            }
            if let idx = state.activities.lastIndex(where: { $0.id == sid }) {
                state.activities[idx].appendStream(text, kind: .text)
            }
        case "thinking":
            let text = msg["text"] as? String ?? ""
            if let idx = state.workerStreams.lastIndex(where: { $0.id == sid }) {
                state.workerStreams[idx].thinking.append(text)
            } else if let idx = state.messages.lastIndex(where: { $0.id == sid }) {
                state.messages[idx].thinking.append(text)
            }
            if let idx = state.activities.lastIndex(where: { $0.id == sid }) {
                state.activities[idx].appendStream(text, kind: .thinking)
            }
        case "tool":
            let text = msg["text"] as? String ?? "tool"
            if let idx = state.workerStreams.lastIndex(where: { $0.id == sid }) {
                state.workerStreams[idx].tools.append(text)
            } else if let idx = state.messages.lastIndex(where: { $0.id == sid }) {
                state.messages[idx].tools.append(text)
            }
            if let idx = state.activities.lastIndex(where: { $0.id == sid }) {
                state.activities[idx].addTool(
                    text: text,
                    tool: msg["tool"] as? String,
                    files: msg["files"] as? [String] ?? []
                )
            }
        case "tool_result":
            if let idx = state.activities.lastIndex(where: { $0.id == sid }) {
                state.activities[idx].addResult(msg["text"] as? String ?? "")
            }
        case "message_end":
            if let idx = state.workerStreams.lastIndex(where: { $0.id == sid }) {
                state.workerStreams[idx].isStreaming = false
            } else if let idx = state.messages.lastIndex(where: { $0.id == sid }) {
                state.messages[idx].isStreaming = false
            }
            if let idx = state.activities.lastIndex(where: { $0.id == sid }) {
                let taskId = state.activities[idx].taskId
                let err = state.activeTasks.first(where: { $0.id == taskId })?.error ?? ""
                state.activities[idx].finish(error: err)
            }
        case "plan":
            if let rawTasks = msg["tasks"] as? [[String: Any]] {
                state.activeTasks = rawTasks.compactMap { parseTask($0) }
            }
        case "task":
            if let task = parseTask(msg) {
                if let idx = state.activeTasks.firstIndex(where: { $0.id == task.id }) {
                    state.activeTasks[idx] = task
                } else {
                    state.activeTasks.append(task)
                }
                if !task.error.isEmpty,
                   let aidx = state.activities.lastIndex(where: { $0.taskId == task.id }) {
                    state.activities[aidx].error = task.error
                    state.activities[aidx].state = .failed
                }
            }
        default:
            break
        }
    }

    private func parseAgent(_ d: [String: Any]) -> AgentConfig? {
        guard let id = d["id"] as? String else { return nil }
        let rawModels = d["models"] as? [[String: Any]] ?? []
        let models = rawModels.compactMap { m -> ModelOption? in
            guard let mid = m["id"] as? String else { return nil }
            return ModelOption(
                id: mid,
                label: m["label"] as? String ?? mid,
                short: m["short"] as? String ?? mid,
                efforts: m["efforts"] as? [String] ?? ["low", "medium", "high"]
            )
        }
        return AgentConfig(
            id: id,
            name: d["name"] as? String ?? id,
            display: d["display"] as? String ?? id,
            model: d["model"] as? String ?? "",
            colorHex: d["color"] as? String ?? "#e0def4",
            effort: d["effort"] as? String ?? "low",
            worker: d["worker"] as? Bool ?? false,
            write: d["write"] as? Bool ?? false,
            specialization: d["specialization"] as? String ?? "",
            models: models
        )
    }

    private func parseSession(_ d: [String: Any]) -> SessionItem? {
        guard let id = d["id"] as? String else { return nil }
        return SessionItem(
            id: id,
            title: d["title"] as? String ?? "Untitled",
            thinker: d["thinker"] as? String ?? "gemini",
            turns: d["turns"] as? Int ?? 0,
            updated: d["updated"] as? Double ?? 0,
            preview: d["preview"] as? String ?? ""
        )
    }

    private func parseTask(_ d: [String: Any]) -> ActiveTaskItem? {
        guard let id = d["id"] as? String else { return nil }
        return ActiveTaskItem(
            id: id,
            agent: d["agent"] as? String ?? "codex",
            status: d["status"] as? String ?? "pending",
            role: d["role"] as? String ?? "worker",
            error: d["error"] as? String ?? ""
        )
    }
}
