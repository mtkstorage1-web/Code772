import Foundation
import SwiftUI

/// One line in an agent's live terminal-style log.
struct AgentLogLine: Identifiable {
    enum Kind {
        case command, edit, read, tool, output, text, thinking, status, error
    }

    let id = UUID()
    let kind: Kind
    var text: String
    let time: Date
}

/// High-level status badge for an agent currently working on a stream.
enum ActivityState: Equatable {
    case waiting, thinking, writing, editing, running, reading, tool, done, failed

    var label: String {
        switch self {
        case .waiting: return "Starting..."
        case .thinking: return "Thinking..."
        case .writing: return "Writing response..."
        case .editing: return "Editing file..."
        case .running: return "Running command..."
        case .reading: return "Reading files..."
        case .tool: return "Calling tool..."
        case .done: return "Done"
        case .failed: return "Failed"
        }
    }

    var icon: String {
        switch self {
        case .waiting: return "hourglass"
        case .thinking: return "brain"
        case .writing: return "text.cursor"
        case .editing: return "pencil.line"
        case .running: return "terminal"
        case .reading: return "doc.text.magnifyingglass"
        case .tool: return "wrench.and.screwdriver"
        case .done: return "checkmark.circle.fill"
        case .failed: return "exclamationmark.triangle.fill"
        }
    }

    var color: Color {
        switch self {
        case .waiting, .thinking: return RosePine.iris
        case .writing: return RosePine.text
        case .editing: return RosePine.gold
        case .running: return RosePine.foam
        case .reading: return RosePine.subtle
        case .tool: return RosePine.rose
        case .done: return RosePine.foam
        case .failed: return RosePine.love
        }
    }
}

/// Liveness state derived from time since the last streamed event.
enum ActivityHealth: Equatable {
    case working
    case lagging(Int)
    case stuck(Int)

    var label: String {
        switch self {
        case .working: return "Working"
        case .lagging(let s): return "Lagging (\(s)s idle)"
        case .stuck(let s): return "Stuck? (\(s)s idle)"
        }
    }

    var color: Color {
        switch self {
        case .working: return RosePine.foam
        case .lagging: return RosePine.gold
        case .stuck: return RosePine.love
        }
    }
}

/// Live activity record for one agent stream (Thinker or Worker) within a turn.
struct AgentActivity: Identifiable {
    let id: String // stream id
    let agent: String
    var role: String
    var taskId: String
    let startedAt: Date
    var lastEventAt: Date = Date()
    var endedAt: Date?
    var state: ActivityState = .waiting
    var lines: [AgentLogLine] = []
    var toolCount = 0
    var error = ""

    var isLive: Bool { endedAt == nil }

    func health(at now: Date) -> ActivityHealth {
        let idle = Int(max(0, now.timeIntervalSince(lastEventAt)))
        if idle >= 30 { return .stuck(idle) }
        if idle >= 12 { return .lagging(idle) }
        return .working
    }

    private static let maxLines = 800
    private static let maxCoalescedChars = 6000

    mutating func appendStream(_ chunk: String, kind: AgentLogLine.Kind) {
        guard !chunk.isEmpty else { return }
        lastEventAt = Date()
        state = kind == .thinking ? .thinking : .writing
        if let last = lines.indices.last, lines[last].kind == kind, lines[last].text.count < Self.maxCoalescedChars {
            lines[last].text.append(chunk)
        } else {
            push(AgentLogLine(kind: kind, text: chunk, time: Date()))
        }
    }

    mutating func addTool(text: String, tool: String?, files: [String]) {
        lastEventAt = Date()
        toolCount += 1
        let (kind, newState) = Self.classify(text: text, tool: tool)
        state = newState
        var line = text
        if kind == .edit, !files.isEmpty, !text.contains(files[0]) {
            line = "\(text) \(files.joined(separator: ", "))"
        }
        push(AgentLogLine(kind: kind, text: line, time: Date()))
    }

    mutating func addResult(_ text: String) {
        guard !text.isEmpty else { return }
        lastEventAt = Date()
        push(AgentLogLine(kind: .output, text: text, time: Date()))
    }

    mutating func finish(error err: String = "") {
        if !err.isEmpty {
            error = err
            state = .failed
            push(AgentLogLine(kind: .error, text: err, time: Date()))
        } else if state != .failed {
            state = .done
        }
        if endedAt == nil { endedAt = Date() }
    }

    private mutating func push(_ line: AgentLogLine) {
        lines.append(line)
        if lines.count > Self.maxLines {
            lines.removeFirst(lines.count - Self.maxLines)
        }
    }

    static func classify(text: String, tool: String?) -> (AgentLogLine.Kind, ActivityState) {
        let name = (tool ?? text.split(separator: " ").first.map(String.init) ?? "").lowercased()
        let lowered = text.lowercased()
        if text.hasPrefix("$ ") || ["shell", "bash", "command", "exec", "run_shell", "terminal"].contains(where: { name.contains($0) }) {
            return (.command, .running)
        }
        if ["edit", "write", "file_change", "apply_patch", "patch", "multiedit", "create", "replace"].contains(where: { name.contains($0) })
            || lowered.hasPrefix("edit ") {
            return (.edit, .editing)
        }
        if ["read", "view", "cat", "grep", "glob", "search", "ls", "list", "find", "open"].contains(where: { name.contains($0) }) {
            return (.read, .reading)
        }
        return (.tool, .tool)
    }
}

extension TimeInterval {
    /// `4s`, `1m 12s`, `1h 03m`
    var elapsedLabel: String {
        let total = Int(max(self, 0))
        let h = total / 3600, m = (total % 3600) / 60, s = total % 60
        if h > 0 { return String(format: "%dh %02dm", h, m) }
        if m > 0 { return "\(m)m \(String(format: "%02d", s))s" }
        return "\(s)s"
    }
}
