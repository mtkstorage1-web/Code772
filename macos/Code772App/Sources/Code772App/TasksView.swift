import SwiftUI

struct TasksView: View {
    var store: CockpitStore

    private var backgroundRunTab: SessionTab? {
        guard let rt = store.runningTabIds.first(where: { $0 != store.activeTabId }) else { return nil }
        return store.tabs.first(where: { $0.id == rt })
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                header

                if let tab = backgroundRunTab {
                    backgroundBanner(tab)
                }

                if !store.activeTasks.isEmpty {
                    taskChips
                }

                if store.activities.isEmpty {
                    emptyState
                } else {
                    LazyVGrid(
                        columns: [GridItem(.adaptive(minimum: 440), spacing: 16, alignment: .top)],
                        alignment: .leading,
                        spacing: 16
                    ) {
                        ForEach(store.activities) { activity in
                            AgentTerminalCard(activity: activity, label: store.agentLabel(activity.agent))
                        }
                    }
                }
            }
            .padding(.leading, 28)
            .padding(.top, 36)
            .padding(.bottom, 40)
            .padding(.trailing, 84)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private var header: some View {
        HStack(alignment: .center) {
            VStack(alignment: .leading, spacing: 4) {
                Text("Working AI Tasks")
                    .font(.title2.weight(.semibold))
                    .foregroundStyle(RosePine.text)
                HStack(spacing: 8) {
                    if store.isRunning {
                        PulsingDot(color: RosePine.gold, size: 7)
                    } else {
                        Circle().fill(RosePine.foam).frame(width: 8, height: 8)
                    }
                    Text(store.isRunning ? "Phase: \(store.phase)" : "Idle · \(store.thinker.uppercased()) (\(store.mode))")
                        .font(.callout.monospaced())
                        .foregroundStyle(RosePine.subtle)
                    if !store.activities.isEmpty {
                        let live = store.activities.filter(\.isLive).count
                        Text("· \(live) live / \(store.activities.count) agents")
                            .font(.callout.monospaced())
                            .foregroundStyle(RosePine.muted)
                    }
                }
            }

            Spacer()

            if store.isActiveTabRunning {
                Button {
                    store.cancelTurn()
                } label: {
                    Label("Stop All", systemImage: "stop.fill")
                        .font(.callout.weight(.semibold))
                        .foregroundStyle(RosePine.base)
                        .padding(.horizontal, 14)
                        .padding(.vertical, 8)
                        .background(RosePine.love, in: Capsule())
                }
                .buttonStyle(.plain)
            } else if !store.activities.isEmpty {
                Button {
                    withAnimation(.easeOut(duration: 0.2)) { store.dismissWorkerStreams() }
                } label: {
                    Label("Clear finished", systemImage: "trash")
                        .font(.callout.weight(.medium))
                        .foregroundStyle(RosePine.text)
                        .padding(.horizontal, 14)
                        .padding(.vertical, 8)
                        .glassCard(cornerRadius: 18, tint: RosePine.surface.opacity(0.4))
                }
                .buttonStyle(.plain)
            }
        }
    }

    private func backgroundBanner(_ tab: SessionTab) -> some View {
        HStack(spacing: 10) {
            PulsingDot(color: RosePine.gold, size: 7)
            Text("Agents are running in another tab: ")
                .foregroundStyle(RosePine.subtle)
            + Text(tab.title).foregroundStyle(RosePine.text).bold()
            Spacer()
            Button("Switch to tab") { store.switchToTab(tab.id); store.activeView = .tasks }
                .buttonStyle(.borderedProminent)
                .tint(RosePine.pine)
                .controlSize(.small)
        }
        .font(.callout)
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .glassCard(cornerRadius: 14, tint: RosePine.gold.opacity(0.1))
    }

    private var taskChips: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(store.activeTasks) { task in
                    HStack(spacing: 6) {
                        AgentLogo(agentId: task.agent, size: 14)
                        Text(task.id)
                            .font(.caption.monospaced().weight(.bold))
                            .foregroundStyle(RosePine.text)
                        Text(task.role)
                            .font(.caption)
                            .foregroundStyle(RosePine.subtle)
                        Text(task.status.uppercased())
                            .font(.system(size: 9, weight: .bold, design: .monospaced))
                            .foregroundStyle(statusColor(task.status))
                            .padding(.horizontal, 7)
                            .padding(.vertical, 2)
                            .background(statusColor(task.status).opacity(0.16), in: Capsule())
                    }
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                    .glassCard(cornerRadius: 12, tint: RosePine.surface.opacity(0.35))
                    .help(task.error.isEmpty ? "\(task.id) · \(task.status)" : task.error)
                }
            }
            .padding(.vertical, 4)
        }
    }

    private var emptyState: some View {
        VStack(spacing: 12) {
            Image(systemName: store.isActiveTabRunning ? "sparkles" : "checkmark.circle")
                .font(.system(size: 32))
                .foregroundStyle(store.isActiveTabRunning ? RosePine.gold : RosePine.muted)
            Text(store.isActiveTabRunning ? "Thinker is actively working..." : "No active agents")
                .font(.headline)
                .foregroundStyle(RosePine.text)
            Text(store.isActiveTabRunning
                 ? "Agent terminals will stream here live as soon as they start."
                 : "Send a prompt in Chat or run a workflow from Nodes to watch every agent's live terminal here.")
                .font(.callout)
                .foregroundStyle(RosePine.subtle)
                .multilineTextAlignment(.center)
        }
        .frame(maxWidth: .infinity)
        .padding(44)
        .glassCard(cornerRadius: 20)
    }

    private func statusColor(_ status: String) -> Color {
        switch status.lowercased() {
        case "done", "completed": return RosePine.foam
        case "running", "in_progress": return RosePine.gold
        case "failed", "error": return RosePine.love
        default: return RosePine.muted
        }
    }
}

// MARK: - Per-agent live terminal card

private struct AgentTerminalCard: View {
    let activity: AgentActivity
    let label: String

    @State private var collapsed = false
    @State private var follow = true
    @State private var tracker = ScrollFollowTracker()

    private var roleColor: Color { RoleAccent.color(activity.role) }
    private var spaceName: String { "agent-log-\(activity.id)" }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            header
            if !collapsed {
                logView
                    .frame(height: 340)
                    .transition(.opacity)
            }
        }
        .padding(12)
        .glassCard(cornerRadius: 16, tint: roleColor.opacity(0.06))
        .overlay(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .stroke(roleColor.opacity(activity.isLive ? 0.55 : 0.25), lineWidth: 1)
        )
        .shadow(color: roleColor.opacity(activity.isLive ? 0.18 : 0), radius: 14)
    }

    private var header: some View {
        HStack(spacing: 8) {
            AgentLogo(agentId: activity.agent, size: 18)
            Text(label)
                .font(.callout.weight(.semibold))
                .foregroundStyle(RosePine.text)
            Text(activity.role.uppercased())
                .font(.system(size: 9, weight: .bold, design: .monospaced))
                .foregroundStyle(roleColor)
                .padding(.horizontal, 6)
                .padding(.vertical, 2)
                .background(roleColor.opacity(0.16), in: Capsule())
            if !activity.taskId.isEmpty {
                Text(activity.taskId)
                    .font(.caption.monospaced())
                    .foregroundStyle(RosePine.muted)
            }

            Spacer(minLength: 6)

            HStack(spacing: 5) {
                if activity.isLive {
                    ProgressView().controlSize(.mini)
                } else {
                    Image(systemName: activity.state.icon)
                        .font(.caption2)
                }
                Text(activity.state.label)
                    .font(.caption.weight(.semibold))
                    .lineLimit(1)
            }
            .foregroundStyle(activity.state.color)
            .padding(.horizontal, 8)
            .padding(.vertical, 3)
            .background(activity.state.color.opacity(0.14), in: Capsule())

            elapsed
                .font(.caption.monospaced())
                .foregroundStyle(RosePine.subtle)
                .frame(minWidth: 44, alignment: .trailing)

            Button {
                follow.toggle()
            } label: {
                Image(systemName: follow ? "pause.fill" : "arrow.down.to.line")
                    .font(.system(size: 10, weight: .bold))
                    .foregroundStyle(follow ? RosePine.subtle : RosePine.gold)
                    .frame(width: 24, height: 24)
                    .background(Color.white.opacity(0.07), in: Circle())
            }
            .buttonStyle(.plain)
            .help(follow ? "Pause auto-scroll" : "Resume auto-scroll")
            .opacity(collapsed ? 0 : 1)

            Button {
                withAnimation(.easeInOut(duration: 0.18)) { collapsed.toggle() }
            } label: {
                Image(systemName: collapsed ? "chevron.down" : "chevron.up")
                    .font(.system(size: 10, weight: .bold))
                    .foregroundStyle(RosePine.subtle)
                    .frame(width: 24, height: 24)
                    .background(Color.white.opacity(0.07), in: Circle())
            }
            .buttonStyle(.plain)
            .help(collapsed ? "Expand log" : "Collapse log")
        }
    }

    @ViewBuilder
    private var elapsed: some View {
        if activity.isLive {
            TimelineView(.periodic(from: .now, by: 1)) { ctx in
                Text(ctx.date.timeIntervalSince(activity.startedAt).elapsedLabel)
            }
        } else {
            Text((activity.endedAt ?? Date()).timeIntervalSince(activity.startedAt).elapsedLabel)
        }
    }

    private var logView: some View {
        GeometryReader { geo in
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(alignment: .leading, spacing: 0) {
                        LazyVStack(alignment: .leading, spacing: 4) {
                            if activity.lines.isEmpty {
                                Text("waiting for output…")
                                    .foregroundStyle(RosePine.muted)
                            }
                            ForEach(activity.lines) { line in
                                LogLineView(line: line)
                            }
                        }
                        Color.clear.frame(height: 1).id("log-end")
                    }
                    .font(.system(size: 12, design: .monospaced))
                    .padding(10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .reportScrollContentFrame(in: spaceName)
                }
                .coordinateSpace(name: spaceName)
                .onPreferenceChange(ScrollContentFrameKey.self) { frame in
                    if let near = tracker.update(frame: frame, viewportHeight: geo.size.height, threshold: 40),
                       near != follow {
                        follow = near
                    }
                }
                .onAppear { proxy.scrollTo("log-end", anchor: .bottom) }
                .onChange(of: activity.lines.count) { _, _ in
                    if follow { tracker.scheduleScroll { proxy.scrollTo("log-end", anchor: .bottom) } }
                }
                .onChange(of: activity.lines.last?.text.count) { _, _ in
                    if follow { tracker.scheduleScroll(after: 0.12) { proxy.scrollTo("log-end", anchor: .bottom) } }
                }
                .onChange(of: follow) { _, now in
                    if now { proxy.scrollTo("log-end", anchor: .bottom) }
                }
            }
        }
        .background(Color.black.opacity(0.34), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .stroke(Color.white.opacity(0.08), lineWidth: 1)
        )
    }
}

private struct LogLineView: View {
    let line: AgentLogLine

    private static let timeFormatter: DateFormatter = {
        let f = DateFormatter()
        f.dateFormat = "HH:mm:ss"
        return f
    }()

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(Self.timeFormatter.string(from: line.time))
                .foregroundStyle(RosePine.muted.opacity(0.7))
                .font(.system(size: 10, design: .monospaced))
            Text(glyph)
                .foregroundStyle(color)
                .frame(width: 12, alignment: .center)
            content
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    @ViewBuilder
    private var content: some View {
        switch line.kind {
        case .output:
            Self.diffText(line.text)
                .padding(.horizontal, 8)
                .padding(.vertical, 6)
                .background(Color.white.opacity(0.04), in: RoundedRectangle(cornerRadius: 6))
        case .thinking:
            Text(line.text).italic().foregroundStyle(RosePine.muted)
        case .text:
            Text(line.text).foregroundStyle(RosePine.text.opacity(0.86))
        default:
            Text(line.text)
                .foregroundStyle(color)
                .fontWeight(line.kind == .command || line.kind == .edit ? .semibold : .regular)
        }
    }

    private var glyph: String {
        switch line.kind {
        case .command: return "$"
        case .edit: return "✎"
        case .read: return "›"
        case .tool: return "⚙"
        case .output: return "│"
        case .text: return "▸"
        case .thinking: return "∴"
        case .status: return "•"
        case .error: return "✗"
        }
    }

    private var color: Color {
        switch line.kind {
        case .command: return RosePine.foam
        case .edit: return RosePine.gold
        case .read: return RosePine.subtle
        case .tool: return RosePine.rose
        case .output: return RosePine.muted
        case .text: return RosePine.text
        case .thinking: return RosePine.muted
        case .status: return RosePine.iris
        case .error: return RosePine.love
        }
    }

    /// Colors unified-diff style output (+ added, - removed, @@ hunks).
    private static func diffText(_ raw: String) -> Text {
        let lines = raw.split(separator: "\n", omittingEmptySubsequences: false)
        var result = Text("")
        for (i, sub) in lines.enumerated() {
            let s = String(sub)
            let color: Color
            if s.hasPrefix("+") && !s.hasPrefix("+++") {
                color = Color(hex: "#95d5a0")
            } else if s.hasPrefix("-") && !s.hasPrefix("---") {
                color = RosePine.love
            } else if s.hasPrefix("@@") {
                color = RosePine.iris
            } else {
                color = RosePine.text.opacity(0.7)
            }
            result = result + Text(i == lines.count - 1 ? s : s + "\n").foregroundColor(color)
        }
        return result
    }
}
