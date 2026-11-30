import AppKit
import SwiftUI

struct ChatView: View {
    var store: CockpitStore

    /// True while the viewport is pinned to (within ~80pt of) the latest message.
    @State private var followBottom = true
    @State private var hasUnseen = false
    @State private var preview: AttachmentItem?
    @State private var tabId = ""
    @State private var tracker = ScrollFollowTracker()
    /// Non-observable: which rows the LazyVStack currently has on screen → `topAnchor`.
    @State private var rows = VisibleRowTracker()

    private static let bottomId = "chat-bottom"

    var body: some View {
        GeometryReader { outer in
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(spacing: 0) {
                        LazyVStack(alignment: .leading, spacing: 18) {
                            if store.messages.isEmpty {
                                emptyState
                                    .padding(.top, 140)
                            }
                            ForEach(store.messages) { entry in
                                MessageBubble(
                                    entry: entry,
                                    activity: store.activities.first(where: { $0.id == entry.id }),
                                    cwd: store.cwd,
                                    onPreview: { preview = $0 },
                                    onOpenLog: { store.activeView = .tasks }
                                )
                                .id(entry.id)
                                .onAppear { rows.appeared(entry.id) }
                                .onDisappear { rows.disappeared(entry.id) }
                            }
                        }

                        Color.clear
                            .frame(height: composerClearance)
                            .id(Self.bottomId)
                    }
                    .padding(.leading, 28)
                    .padding(.trailing, 84)
                    .padding(.top, store.activities.isEmpty && queuedTasks.isEmpty ? 40 : 70)
                    .frame(maxWidth: .infinity)
                    .reportScrollContentFrame(in: "chatScroll")
                }
                .coordinateSpace(name: "chatScroll")
                .onPreferenceChange(ScrollContentFrameKey.self) { frame in
                    guard let near = tracker.update(frame: frame, viewportHeight: outer.size.height) else { return }
                    // Only user scrolls refresh the anchor, so view teardown (rows vanishing) can't corrupt it.
                    rows.refreshTopAnchor(in: store.messages)
                    if near != followBottom {
                        withAnimation(.easeOut(duration: 0.18)) { followBottom = near }
                    }
                    if near && hasUnseen { hasUnseen = false }
                }
                .overlay(alignment: .top) {
                    if !store.activities.isEmpty || !queuedTasks.isEmpty {
                        LiveWorkersPanel(store: store, queued: queuedTasks)
                            .padding(.top, 16)
                            .padding(.trailing, 56)
                            .transition(.move(edge: .top).combined(with: .opacity))
                    }
                }
                .overlay(alignment: .bottomTrailing) {
                    scrollToBottomButton(proxy: proxy)
                        .padding(.bottom, store.pendingAttachments.isEmpty ? 84 : 164)
                        .padding(.trailing, 96)
                }
                .onAppear { restoreScroll(proxy: proxy) }
                .onDisappear {
                    rows.isActive = false
                    store.saveScrollState(tabId: tabId, anchor: rows.topAnchor, atBottom: followBottom)
                }
                .onChange(of: store.activeTabId) { _, _ in
                    // Tab switched while Chat stays mounted: persist the old tab, then restore the new one.
                    rows.isActive = false
                    store.saveScrollState(tabId: tabId, anchor: rows.topAnchor, atBottom: followBottom)
                    hasUnseen = false
                    restoreScroll(proxy: proxy)
                }
                .onChange(of: store.messages.count) { _, _ in
                    let userJustSent = store.messages.last?.role == "user" || store.messages.last?.role == "shell_cmd"
                    if followBottom || userJustSent {
                        followBottom = true
                        tracker.scheduleScroll(after: 0.02) { scrollToBottom(proxy, animated: true) }
                    } else {
                        hasUnseen = true
                    }
                }
                .onChange(of: store.messages.last?.text.count) { _, _ in
                    if followBottom {
                        tracker.scheduleScroll { scrollToBottom(proxy, animated: false) }
                    } else if store.messages.last?.isStreaming == true {
                        hasUnseen = true
                    }
                }
            }
        }
        .sheet(item: $preview) { item in
            AttachmentPreviewSheet(item: item)
        }
    }

    /// Bottom spacer so the last message clears the floating composer (taller with attachments).
    private var composerClearance: CGFloat {
        store.pendingAttachments.isEmpty ? 140 : 220
    }

    /// Dispatched worker tasks that have not opened a stream yet.
    private var queuedTasks: [ActiveTaskItem] {
        LiveWorkersPanel.queuedTasks(store.activeTasks, activities: store.activities)
    }

    @ViewBuilder
    private func scrollToBottomButton(proxy: ScrollViewProxy) -> some View {
        let visible = !store.messages.isEmpty
        let highlighted = !followBottom || hasUnseen
        Button {
            followBottom = true
            hasUnseen = false
            scrollToBottom(proxy, animated: true)
        } label: {
            Image(systemName: "arrow.down")
                .font(.system(size: 14, weight: .semibold))
                .foregroundStyle(highlighted ? RosePine.base : RosePine.text)
                .frame(width: 36, height: 36)
                .background(
                    ZStack {
                        Circle().fill(.ultraThinMaterial)
                        Circle().fill(highlighted ? RosePine.text : RosePine.surface.opacity(0.75))
                    }
                )
                .overlay(Circle().stroke(Color.white.opacity(highlighted ? 0.5 : 0.18), lineWidth: 1))
                .overlay(alignment: .topTrailing) {
                    if hasUnseen {
                        Circle()
                            .fill(RosePine.foam)
                            .frame(width: 9, height: 9)
                            .overlay(Circle().stroke(RosePine.base, lineWidth: 1.5))
                            .offset(x: 1, y: -1)
                    }
                }
                .shadow(color: .black.opacity(0.4), radius: 10, y: 4)
                .contentShape(Circle())
        }
        .buttonStyle(.plain)
        .help("Jump to latest message")
        .opacity(visible ? (highlighted ? 1.0 : 0.72) : 0)
        .allowsHitTesting(visible)
        .animation(.easeOut(duration: 0.18), value: highlighted)
    }

    private func scrollToBottom(_ proxy: ScrollViewProxy, animated: Bool) {
        if animated {
            withAnimation(.easeOut(duration: 0.28)) {
                proxy.scrollTo(Self.bottomId, anchor: .bottom)
            }
        } else {
            proxy.scrollTo(Self.bottomId, anchor: .bottom)
        }
    }

    /// Restores this tab's scroll position (or pins to the bottom).
    private func restoreScroll(proxy: ScrollViewProxy) {
        tabId = store.activeTabId
        let tab = store.activeTab
        rows.topAnchor = nil
        DispatchQueue.main.async {
            if let anchor = tab?.scrollAnchor, tab?.wasAtBottom == false,
               store.messages.contains(where: { $0.id == anchor }) {
                followBottom = false
                rows.topAnchor = anchor
                proxy.scrollTo(anchor, anchor: .top)
                // LazyVStack sizes rows on demand; a second pass lands exactly once they're measured.
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) {
                    proxy.scrollTo(anchor, anchor: .top)
                }
            } else {
                followBottom = true
                proxy.scrollTo(Self.bottomId, anchor: .bottom)
            }
            rows.isActive = true
        }
    }

    private var emptyState: some View {
        VStack(spacing: 14) {
            if !store.thinkerNodes.isEmpty {
                HStack(spacing: 8) {
                    ForEach(store.thinkerNodes) { t in
                        AgentLogo(agentId: t.agent, size: 32)
                    }
                }
                Text("code772")
                    .font(.system(size: 28, weight: .semibold, design: .rounded))
                    .foregroundStyle(RosePine.text)
                let names = store.thinkerNodes.map { store.agentLabel($0.agent).uppercased() }.joined(separator: " + ")
                let roleTag = store.thinkerNodes.count > 1 ? "\(store.thinkerNodes.count) THINKERS" : "THINKER"
                Text("\(names) (\(roleTag)) · \(store.mode.uppercased())")
                    .font(.caption.monospaced())
                    .foregroundStyle(RosePine.subtle)
            } else {
                Image(systemName: "terminal.fill")
                    .font(.system(size: 30))
                    .foregroundStyle(RosePine.foam)
                Text("code772 Terminal")
                    .font(.system(size: 26, weight: .semibold, design: .rounded))
                    .foregroundStyle(RosePine.text)
                Text(store.cwd)
                    .font(.caption.monospaced())
                    .foregroundStyle(RosePine.subtle)
                Text("Running in normal terminal mode. Add a Thinker in Nodes to enable AI chat alongside terminal commands.")
                    .font(.callout)
                    .foregroundStyle(RosePine.muted)
                    .multilineTextAlignment(.center)
                HStack(spacing: 10) {
                    Button {
                        store.openInWezTerm()
                    } label: {
                        Label("Open in WezTerm", systemImage: "terminal.fill")
                            .font(.callout.weight(.semibold))
                            .foregroundStyle(RosePine.base)
                            .padding(.horizontal, 18)
                            .padding(.vertical, 10)
                            .background(RosePine.text, in: Capsule())
                    }
                    .buttonStyle(.plain)

                    Button {
                        withAnimation(.spring(response: 0.25, dampingFraction: 0.85)) {
                            store.showNodeSetup = true
                        }
                    } label: {
                        Label("Add AI Agents", systemImage: "plus.circle.fill")
                            .font(.callout.weight(.semibold))
                            .foregroundStyle(RosePine.text)
                            .padding(.horizontal, 18)
                            .padding(.vertical, 10)
                            .glassCard(cornerRadius: 22, tint: RosePine.iris.opacity(0.24))
                    }
                    .buttonStyle(.plain)
                }
                .padding(.top, 4)

                if !store.agentPresets.isEmpty {
                    VStack(spacing: 8) {
                        Text("OR APPLY A PREBUILT SETUP")
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(RosePine.muted)
                        HStack(spacing: 8) {
                            ForEach(store.agentPresets) { preset in
                                Button {
                                    store.applyPreset(preset)
                                } label: {
                                    HStack(spacing: 6) {
                                        Image(systemName: "square.stack.3d.up.fill")
                                            .font(.caption2)
                                        Text(preset.name)
                                            .font(.caption.weight(.semibold))
                                        Text("(\(preset.nodes.count))")
                                            .font(.caption2.monospaced())
                                            .foregroundStyle(RosePine.subtle)
                                    }
                                    .foregroundStyle(RosePine.text)
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 6)
                                    .glassCard(cornerRadius: 14, tint: RosePine.surface.opacity(0.65))
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }
                    .padding(.top, 8)
                }
            }
        }
        .frame(maxWidth: .infinity)
    }
}

// MARK: - Visible-row tracking (LazyVStack → accurate per-tab scroll restore)

/// Plain reference type (not observed) so row appear/disappear never re-renders ChatView.
private final class VisibleRowTracker {
    private var visible = Set<String>()
    private var dirty = false
    /// Top-most on-screen message id, refreshed on user scrolls while the chat is active.
    var topAnchor: String?
    var isActive = false

    func appeared(_ id: String) {
        if visible.insert(id).inserted { dirty = true }
    }

    func disappeared(_ id: String) {
        if visible.remove(id) != nil { dirty = true }
    }

    func refreshTopAnchor(in messages: [ChatEntry]) {
        guard isActive, dirty, !visible.isEmpty else { return }
        dirty = false
        topAnchor = messages.first(where: { visible.contains($0.id) })?.id
    }
}

// MARK: - Live worker cards (expandable, links to the full Working AI Tasks view)

private struct LiveWorkersPanel: View {
    var store: CockpitStore
    var queued: [ActiveTaskItem]
    @State private var expanded = false

    private static let terminalStatuses: Set<String> = [
        "done", "completed", "complete", "success", "failed", "error", "cancelled", "canceled",
    ]

    /// Non-terminal tasks that have no activity stream yet (i.e. still queued).
    static func queuedTasks(_ tasks: [ActiveTaskItem], activities: [AgentActivity]) -> [ActiveTaskItem] {
        guard !tasks.isEmpty else { return [] }
        let started = Set(activities.map(\.taskId))
        return tasks.filter { !started.contains($0.id) && !terminalStatuses.contains($0.status.lowercased()) }
    }

    var body: some View {
        let acts = store.activities
        let live = acts.filter(\.isLive)
        let tools = acts.reduce(0) { $0 + $1.toolCount }
        let failed = acts.contains { $0.state == .failed }
        let current = live.last?.state ?? (failed ? .failed : .done)
        let busy = !live.isEmpty || !queued.isEmpty

        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 10) {
                if busy {
                    PulsingDot(color: RosePine.gold, size: 7)
                } else {
                    Image(systemName: failed ? "exclamationmark.triangle.fill" : "checkmark.circle.fill")
                        .font(.caption)
                        .foregroundStyle(failed ? RosePine.love : RosePine.foam)
                }

                HStack(spacing: -6) {
                    ForEach(Array(Set(acts.map(\.agent) + queued.map(\.agent))).sorted(), id: \.self) { aid in
                        AgentLogo(agentId: aid, size: 16)
                            .padding(3)
                            .background(RosePine.base.opacity(0.85), in: Circle())
                    }
                }

                Text(summary(live: live.count, total: acts.count))
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(RosePine.text)

                Text("· \(tools) tool call\(tools == 1 ? "" : "s")")
                    .font(.caption.monospaced())
                    .foregroundStyle(RosePine.subtle)

                if !live.isEmpty && !expanded {
                    Text("· \(current.label)")
                        .font(.caption)
                        .foregroundStyle(current.color)
                        .lineLimit(1)
                }

                Button {
                    withAnimation(.spring(response: 0.28, dampingFraction: 0.86)) { expanded.toggle() }
                } label: {
                    Image(systemName: "chevron.down")
                        .font(.system(size: 10, weight: .bold))
                        .foregroundStyle(RosePine.subtle)
                        .rotationEffect(.degrees(expanded ? 180 : 0))
                        .frame(width: 20, height: 20)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help(expanded ? "Collapse worker cards" : "Show live worker cards")

                Button {
                    store.activeView = .tasks
                } label: {
                    HStack(spacing: 4) {
                        Text("Tasks")
                        Image(systemName: "arrow.up.right")
                    }
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(RosePine.base)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 4)
                    .background(RosePine.gold, in: Capsule())
                }
                .buttonStyle(.plain)
                .help("Open the full Working AI Tasks view")

                if !busy {
                    Button {
                        withAnimation(.easeOut(duration: 0.2)) { store.dismissWorkerStreams() }
                    } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 10, weight: .bold))
                            .foregroundStyle(RosePine.muted)
                            .frame(width: 20, height: 20)
                    }
                    .buttonStyle(.plain)
                    .help("Dismiss")
                }
            }
            .contentShape(Rectangle())
            .onTapGesture {
                withAnimation(.spring(response: 0.28, dampingFraction: 0.86)) { expanded.toggle() }
            }

            if expanded {
                ScrollView(.vertical, showsIndicators: false) {
                    VStack(spacing: 6) {
                        ForEach(acts.reversed()) { act in
                            WorkerCard(store: store, activity: act)
                        }
                        ForEach(queued) { task in
                            QueuedWorkerCard(store: store, task: task)
                        }
                    }
                }
                .frame(maxHeight: 280)
                .fixedSize(horizontal: false, vertical: true)
                .transition(.move(edge: .top).combined(with: .opacity))
            }
        }
        .padding(.leading, 12)
        .padding(.trailing, 6)
        .padding(.vertical, 6)
        .frame(maxWidth: expanded ? 560 : nil)
        .glassCard(cornerRadius: 20, tint: RosePine.gold.opacity(busy ? 0.12 : 0.06))
    }

    private func summary(live: Int, total: Int) -> String {
        var parts: [String] = []
        if live > 0 {
            parts.append("\(live) agent\(live == 1 ? "" : "s") working")
        } else if total > 0 {
            parts.append("\(total) agent\(total == 1 ? "" : "s") finished")
        }
        if !queued.isEmpty { parts.append("\(queued.count) queued") }
        return parts.joined(separator: " · ")
    }

    /// Model label for a stream: its board node's model if it came from the board, else the agent config.
    static func modelLabel(store: CockpitStore, agent: String, taskId: String) -> String {
        let nodeModel = store.boardNodes.first(where: { $0.id == taskId || ($0.agent == agent && $0.role != "Thinker") })?.model
        let modelId = (nodeModel?.isEmpty == false ? nodeModel : nil)
            ?? store.agents.first(where: { $0.id == agent })?.model ?? ""
        return store.modelShortLabel(agentId: agent, modelId: modelId)
    }
}

private struct WorkerCard: View {
    var store: CockpitStore
    let activity: AgentActivity

    var body: some View {
        HStack(spacing: 10) {
            AgentLogo(agentId: activity.agent, size: 20)

            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(store.agentLabel(activity.agent))
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(RosePine.text)
                    Text(LiveWorkersPanel.modelLabel(store: store, agent: activity.agent, taskId: activity.taskId))
                        .font(.caption2.monospaced())
                        .foregroundStyle(RosePine.subtle)
                        .lineLimit(1)
                    Text(activity.role.uppercased())
                        .font(.system(size: 9, weight: .bold, design: .monospaced))
                        .foregroundStyle(RosePine.iris)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1)
                        .background(RosePine.iris.opacity(0.14), in: Capsule())
                }
                HStack(spacing: 5) {
                    Image(systemName: activity.state.icon)
                        .font(.system(size: 9, weight: .semibold))
                    Text(activity.state.label)
                        .lineLimit(1)
                }
                .font(.caption2)
                .foregroundStyle(activity.state.color)
            }

            Spacer(minLength: 8)

            Label("\(activity.toolCount)", systemImage: "wrench.and.screwdriver")
                .font(.caption2.monospaced())
                .foregroundStyle(RosePine.subtle)
                .help("\(activity.toolCount) tool call\(activity.toolCount == 1 ? "" : "s")")

            elapsed
                .font(.caption2.monospaced())
                .foregroundStyle(activity.isLive ? RosePine.gold : RosePine.muted)
                .frame(minWidth: 52, alignment: .trailing)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 7)
        .background(Color.white.opacity(activity.isLive ? 0.06 : 0.03), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .contentShape(Rectangle())
        .onTapGesture { store.activeView = .tasks }
        .help("Open live log in Tasks")
    }

    @ViewBuilder
    private var elapsed: some View {
        if activity.isLive {
            // Only live cards tick; finished cards render a static duration.
            TimelineView(.periodic(from: .now, by: 1)) { ctx in
                Text(ctx.date.timeIntervalSince(activity.startedAt).elapsedLabel)
            }
        } else {
            Text((activity.endedAt ?? activity.startedAt).timeIntervalSince(activity.startedAt).elapsedLabel)
        }
    }
}

private struct QueuedWorkerCard: View {
    var store: CockpitStore
    let task: ActiveTaskItem

    var body: some View {
        HStack(spacing: 10) {
            AgentLogo(agentId: task.agent, size: 20)
                .opacity(0.6)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(store.agentLabel(task.agent))
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(RosePine.text.opacity(0.8))
                    Text(LiveWorkersPanel.modelLabel(store: store, agent: task.agent, taskId: task.id))
                        .font(.caption2.monospaced())
                        .foregroundStyle(RosePine.subtle)
                        .lineLimit(1)
                    Text(task.role.uppercased())
                        .font(.system(size: 9, weight: .bold, design: .monospaced))
                        .foregroundStyle(RosePine.muted)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1)
                        .background(Color.white.opacity(0.06), in: Capsule())
                }
                HStack(spacing: 5) {
                    Image(systemName: "clock")
                        .font(.system(size: 9, weight: .semibold))
                    Text(task.status.isEmpty ? "Queued" : task.status.capitalized)
                }
                .font(.caption2)
                .foregroundStyle(RosePine.muted)
            }
            Spacer(minLength: 8)
            Text("queued")
                .font(.caption2.monospaced())
                .foregroundStyle(RosePine.muted)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 7)
        .background(Color.white.opacity(0.03), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }
}

// MARK: - Inline Live Activity Feed (Thinking, Tool Calls, Liveness / Lag / Stuck)

private struct InlineActivityFeed: View {
    let entry: ChatEntry
    let activity: AgentActivity?
    @Binding var expanded: Bool
    let onOpenLog: () -> Void

    var body: some View {
        if entry.isStreaming {
            TimelineView(.periodic(from: .now, by: 1.0)) { context in
                feedBody(now: context.date)
            }
        } else {
            feedBody(now: activity?.endedAt ?? Date())
        }
    }

    @ViewBuilder
    private func feedBody(now: Date) -> some View {
        let isLive = entry.isStreaming || (activity?.isLive ?? false)
        let state = activity?.state ?? (isLive ? .thinking : .done)
        let health = activity?.health(at: now) ?? .working
        let elapsed = activity.map { (isLive ? now : ($0.endedAt ?? now)).timeIntervalSince($0.startedAt) } ?? 0
        let stepLines = (activity?.lines ?? []).filter { $0.kind != .text && $0.kind != .output }

        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                if isLive {
                    PulsingDot(color: health.color, size: 6)
                } else {
                    Image(systemName: state.icon)
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(state.color)
                }

                Text(isLive ? state.label : (state == .failed ? "Failed" : "Completed"))
                    .font(.caption.monospaced().weight(.semibold))
                    .foregroundStyle(isLive ? state.color : RosePine.subtle)

                if isLive {
                    Text(health.label)
                        .font(.caption2.monospaced().weight(.semibold))
                        .foregroundStyle(health.color)
                        .padding(.horizontal, 7)
                        .padding(.vertical, 2)
                        .background(health.color.opacity(0.14), in: Capsule())
                }

                if elapsed > 0 {
                    Text(elapsed.elapsedLabel)
                        .font(.caption2.monospaced())
                        .foregroundStyle(RosePine.muted)
                }

                if !entry.tools.isEmpty {
                    Text("· \(entry.tools.count) tool\(entry.tools.count == 1 ? "" : "s")")
                        .font(.caption2.monospaced())
                        .foregroundStyle(RosePine.subtle)
                }

                Spacer()

                Button(action: onOpenLog) {
                    Text("Full log ↗")
                        .font(.caption2.monospaced())
                        .foregroundStyle(RosePine.subtle)
                }
                .buttonStyle(.plain)

                if !stepLines.isEmpty || !entry.thinking.isEmpty || !entry.tools.isEmpty {
                    Button {
                        withAnimation(.easeOut(duration: 0.16)) { expanded.toggle() }
                    } label: {
                        Image(systemName: "chevron.down")
                            .font(.system(size: 9, weight: .bold))
                            .foregroundStyle(RosePine.muted)
                            .rotationEffect(.degrees(expanded ? 180 : 0))
                    }
                    .buttonStyle(.plain)
                }
            }

            if expanded && (!stepLines.isEmpty || !entry.thinking.isEmpty || !entry.tools.isEmpty) {
                VStack(alignment: .leading, spacing: 4) {
                    if !stepLines.isEmpty {
                        ForEach(stepLines.suffix(6)) { line in
                            HStack(alignment: .top, spacing: 6) {
                                Image(systemName: iconFor(line.kind))
                                    .font(.system(size: 10))
                                    .foregroundStyle(colorFor(line.kind))
                                    .frame(width: 14, alignment: .center)
                                Text(line.text.trimmingCharacters(in: .whitespacesAndNewlines))
                                    .font(.system(size: 11.5, design: .monospaced))
                                    .foregroundStyle(line.kind == .thinking ? RosePine.subtle : RosePine.text.opacity(0.9))
                                    .lineLimit(line.kind == .thinking ? 2 : 1)
                                    .truncationMode(.tail)
                            }
                        }
                    } else {
                        if !entry.thinking.isEmpty {
                            HStack(alignment: .top, spacing: 6) {
                                Image(systemName: "brain")
                                    .font(.system(size: 10))
                                    .foregroundStyle(RosePine.iris)
                                Text(entry.thinking.trimmingCharacters(in: .whitespacesAndNewlines))
                                    .font(.system(size: 11.5, design: .monospaced))
                                    .foregroundStyle(RosePine.subtle)
                                    .lineLimit(2)
                            }
                        }
                        ForEach(Array(entry.tools.suffix(5).enumerated()), id: \.offset) { _, tool in
                            HStack(alignment: .top, spacing: 6) {
                                Image(systemName: "terminal")
                                    .font(.system(size: 10))
                                    .foregroundStyle(RosePine.gold)
                                Text(tool)
                                    .font(.system(size: 11.5, design: .monospaced))
                                    .foregroundStyle(RosePine.text.opacity(0.9))
                                    .lineLimit(1)
                                    .truncationMode(.tail)
                            }
                        }
                    }
                }
                .padding(.top, 2)
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .background(RosePine.base.opacity(0.75), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .stroke(
                    isLive ? health.color.opacity(0.35) : Color.white.opacity(0.1),
                    lineWidth: 1
                )
        )
    }

    private func iconFor(_ kind: AgentLogLine.Kind) -> String {
        switch kind {
        case .thinking: return "brain"
        case .command: return "terminal"
        case .edit: return "pencil.line"
        case .read: return "doc.text.magnifyingglass"
        case .error: return "exclamationmark.triangle.fill"
        default: return "wrench.and.screwdriver"
        }
    }

    private func colorFor(_ kind: AgentLogLine.Kind) -> Color {
        switch kind {
        case .thinking: return RosePine.iris
        case .command: return RosePine.foam
        case .edit: return RosePine.gold
        case .read: return RosePine.pine
        case .error: return RosePine.love
        default: return RosePine.subtle
        }
    }
}

// MARK: - Message bubble

private struct MessageBubble: View {
    let entry: ChatEntry
    var activity: AgentActivity? = nil
    var cwd: String = NSHomeDirectory()
    let onPreview: (AttachmentItem) -> Void
    let onOpenLog: () -> Void
    @State private var showActivityFeed = true

    private var isUser: Bool { entry.role == "user" }
    private var isShell: Bool { entry.role == "shell_cmd" || entry.role == "shell_out" || entry.role == "shell_err" }

    var body: some View {
        if isShell {
            VStack(alignment: .leading, spacing: 4) {
                if entry.role == "shell_cmd" {
                    Text(entry.text)
                        .font(.system(size: 14.5, weight: .semibold, design: .monospaced))
                        .foregroundStyle(RosePine.foam)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                } else {
                    Text(entry.text)
                        .font(.system(size: 14, design: .monospaced))
                        .foregroundStyle(entry.role == "shell_err" ? RosePine.love : RosePine.text.opacity(0.92))
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            .padding(.horizontal, 14)
            .padding(.vertical, entry.role == "shell_cmd" ? 8 : 10)
            .glassCard(
                cornerRadius: 12,
                tint: entry.role == "shell_err" ? RosePine.love.opacity(0.14) : Color.black.opacity(0.28)
            )
        } else if isUser {
            // Minimalist terminal-style user prompt: crisp ">" prefix, no box, no "You" header
            VStack(alignment: .leading, spacing: 8) {
                if !entry.attachments.isEmpty {
                    attachmentsView
                        .padding(.leading, 22)
                }
                if !entry.text.isEmpty {
                    HStack(alignment: .firstTextBaseline, spacing: 10) {
                        Text(">")
                            .font(.system(size: 16, weight: .bold, design: .monospaced))
                            .foregroundStyle(RosePine.subtle)
                        Text(entry.text)
                            .font(.system(size: 16, weight: .medium))
                            .lineSpacing(4)
                            .foregroundStyle(RosePine.text)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
            }
            .padding(.top, 10)
            .padding(.bottom, 2)
        } else {
            // Borderless, open minimalist AI response directly over the glassy backdrop
            VStack(alignment: .leading, spacing: 10) {
                header

                if entry.isStreaming || !entry.thinking.isEmpty || !entry.tools.isEmpty || activity != nil {
                    InlineActivityFeed(
                        entry: entry,
                        activity: activity,
                        expanded: $showActivityFeed,
                        onOpenLog: onOpenLog
                    )
                }

                if !entry.attachments.isEmpty {
                    attachmentsView
                }

                let parsed = Self.rendered(entry, cwd: cwd)
                if !parsed.segments.isEmpty {
                    VStack(alignment: .leading, spacing: 10) {
                        ForEach(Array(parsed.segments.enumerated()), id: \.offset) { _, segment in
                            switch segment {
                            case .text(let chunk):
                                Text(LocalizedStringKey(chunk))
                                    .font(.system(size: 15.5))
                                    .lineSpacing(5)
                                    .foregroundStyle(RosePine.text.opacity(0.94))
                                    .textSelection(.enabled)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                            case .code(let lang, let code):
                                CodeBlockCard(language: lang, code: code)
                            }
                        }
                    }

                    if !parsed.images.isEmpty {
                        PresentationImageGallery(images: parsed.images, onPreview: onPreview)
                            .padding(.top, 4)
                    }
                } else if !entry.isStreaming && entry.tools.isEmpty && entry.thinking.isEmpty {
                    Text("No response returned (check quota, model availability, or Tasks log).")
                        .font(.caption.monospaced())
                        .foregroundStyle(RosePine.muted)
                }

                if parsed.hiddenBlocks > 0 {
                    Button(action: onOpenLog) {
                        HStack(spacing: 6) {
                            Image(systemName: "chevron.left.forwardslash.chevron.right")
                            Text("\(parsed.hiddenBlocks) dispatch block\(parsed.hiddenBlocks == 1 ? "" : "s") moved to Working AI Tasks")
                            Image(systemName: "arrow.up.right")
                                .font(.system(size: 9, weight: .bold))
                        }
                        .font(.caption.weight(.medium))
                        .foregroundStyle(RosePine.foam)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 5)
                        .background(RosePine.foam.opacity(0.12), in: Capsule())
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.vertical, 4)
            .padding(.bottom, 10)
            .overlay(alignment: .bottom) {
                Rectangle()
                    .fill(Color.white.opacity(0.06))
                    .frame(height: 1)
            }
        }
    }

    private var header: some View {
        HStack(spacing: 8) {
            Circle()
                .fill(isUser ? RosePine.rose : RosePine.agentColor(entry.agent))
                .frame(width: 7, height: 7)
            Text(isUser ? "You" : entry.agent.uppercased())
                .font(.caption.monospaced().weight(.semibold))
                .foregroundStyle(isUser ? RosePine.rose : RosePine.agentColor(entry.agent))

            if entry.isStreaming {
                ProgressView()
                    .controlSize(.mini)
            }

            Spacer()

            if !entry.text.isEmpty {
                Button {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(entry.text, forType: .string)
                } label: {
                    Image(systemName: "doc.on.doc")
                        .font(.caption)
                        .foregroundStyle(RosePine.muted)
                }
                .buttonStyle(.plain)
                .help("Copy")
            }
        }
    }

    @ViewBuilder
    private var attachmentsView: some View {
        let media = entry.attachments.filter(\.isMedia)
        let files = entry.attachments.filter { !$0.isMedia }
        VStack(alignment: .leading, spacing: 8) {
            if !media.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 10) {
                        ForEach(media) { item in
                            Button { onPreview(item) } label: {
                                AttachmentThumbnailView(item: item, size: media.count == 1 ? 200 : 132, cornerRadius: 12)
                            }
                            .buttonStyle(.plain)
                            .help("\(item.name) · click to preview")
                        }
                    }
                }
            }
            if !files.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(files) { item in
                            Button { onPreview(item) } label: {
                                AttachmentFileChip(item: item)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
            }
        }
    }

    private func remoteImages(_ urls: [URL]) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(urls, id: \.self) { url in
                AsyncImage(url: url) { phase in
                    switch phase {
                    case .success(let image):
                        image
                            .resizable()
                            .aspectRatio(contentMode: .fit)
                            .frame(maxWidth: 460, maxHeight: 280)
                            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                            .overlay(
                                RoundedRectangle(cornerRadius: 12, style: .continuous)
                                    .stroke(Color.white.opacity(0.14), lineWidth: 1)
                            )
                            .onTapGesture { NSWorkspace.shared.open(url) }
                    case .failure:
                        EmptyView()
                    default:
                        ProgressView()
                            .controlSize(.small)
                            .frame(height: 60)
                    }
                }
            }
        }
    }

    private enum ChatSegment {
        case text(String)
        case code(language: String, code: String)
    }

    struct ResolvedImage: Identifiable, Hashable {
        let url: URL
        let caption: String
        var isLocal: Bool { url.isFileURL }
        var id: String { url.absoluteString }
    }

    /// Everything the bubble derives from `entry.text` via regex.
    private struct RenderedMessage {
        let segments: [ChatSegment]
        let hiddenBlocks: Int
        let images: [ResolvedImage]
    }

    /// In-memory cache for completed entries, keyed by `id#textCount`, so scrolling the
    /// LazyVStack or re-rendering during another stream never re-runs the regexes.
    @MainActor private static var renderCache: [String: RenderedMessage] = [:]
    private static let renderCacheLimit = 600

    @MainActor
    private static func rendered(_ entry: ChatEntry, cwd: String) -> RenderedMessage {
        let key = "\(entry.id)#\(entry.text.count)#\(cwd)"
        if !entry.isStreaming, let hit = renderCache[key] { return hit }

        let parsed = entry.role == "user"
            ? (segments: [ChatSegment.text(entry.text)], hiddenBlocks: 0)
            : parseMainChatSegments(entry.text)
        let result = RenderedMessage(
            segments: parsed.segments,
            hiddenBlocks: parsed.hiddenBlocks,
            images: extractImages(from: entry.text, cwd: cwd)
        )
        // Streaming text changes every chunk; only completed entries are worth keeping.
        if !entry.isStreaming {
            if renderCache.count >= renderCacheLimit { renderCache.removeAll(keepingCapacity: true) }
            renderCache[key] = result
        }
        return result
    }

    /// Strips internal dispatch/memory protocol blocks while preserving visible
    /// terminal commands and code blocks as green-highlighted cards.
    private static func parseMainChatSegments(_ raw: String) -> (segments: [ChatSegment], hiddenBlocks: Int) {
        var text = raw
        var hidden = 0

        // Strip XML-style internal dispatch/tool_call tags
        let xmlPattern = #"(?is)<(?:dispatch|tool_call|code772_dispatch)\b[^>]*>.*?</(?:dispatch|tool_call|code772_dispatch)>"#
        if let regex = try? NSRegularExpression(pattern: xmlPattern, options: []) {
            let ns = text as NSString
            let matches = regex.matches(in: text, range: NSRange(location: 0, length: ns.length))
            if !matches.isEmpty {
                hidden += matches.count
                text = regex.stringByReplacingMatches(
                    in: text,
                    options: [],
                    range: NSRange(location: 0, length: ns.length),
                    withTemplate: ""
                )
            }
        }

        // Split by fenced code blocks: ```lang\n...\n```
        let fencePattern = #"(?s)```([^\n`]*)\n(.*?)```"#
        guard let fenceRegex = try? NSRegularExpression(pattern: fencePattern, options: []) else {
            let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
            return (trimmed.isEmpty ? [] : [.text(trimmed)], hidden)
        }

        let ns = text as NSString
        let matches = fenceRegex.matches(in: text, range: NSRange(location: 0, length: ns.length))
        var segments: [ChatSegment] = []
        var cursor = 0

        for match in matches {
            if match.range.location > cursor {
                let before = ns.substring(with: NSRange(location: cursor, length: match.range.location - cursor))
                    .trimmingCharacters(in: .whitespacesAndNewlines)
                if !before.isEmpty {
                    segments.append(.text(before))
                }
            }

            let lang = ns.substring(with: match.range(at: 1))
                .trimmingCharacters(in: .whitespacesAndNewlines)
                .lowercased()
            let body = ns.substring(with: match.range(at: 2))
                .trimmingCharacters(in: .whitespacesAndNewlines)

            if lang == "dispatch" || lang == "memory" {
                hidden += 1
            } else if !body.isEmpty {
                segments.append(.code(language: lang, code: body))
            }

            cursor = match.range.location + match.range.length
        }

        if cursor < ns.length {
            let tail = ns.substring(from: cursor).trimmingCharacters(in: .whitespacesAndNewlines)
            if !tail.isEmpty {
                segments.append(.text(tail))
            }
        }

        return (segments, hidden)
    }

    private static let imageExtensions: Set<String> = ["png", "jpg", "jpeg", "webp", "gif", "heic", "bmp", "tiff"]

    private static func extractImages(from text: String, cwd: String) -> [ResolvedImage] {
        var results: [ResolvedImage] = []
        var seen = Set<String>()
        let fm = FileManager.default
        let ns = text as NSString
        let fullRange = NSRange(location: 0, length: ns.length)

        func addCandidate(rawTarget: String, label: String?) {
            let cleaned = rawTarget
                .trimmingCharacters(in: CharacterSet(charactersIn: "<>\"'`.,;:"))
                .removingPercentEncoding ?? rawTarget
            let url: URL
            if cleaned.lowercased().hasPrefix("http://") || cleaned.lowercased().hasPrefix("https://") {
                guard let u = URL(string: rawTarget) else { return }
                guard imageExtensions.contains(u.pathExtension.lowercased()) else { return }
                url = u
            } else if cleaned.lowercased().hasPrefix("file://") {
                guard let u = URL(string: rawTarget), u.isFileURL,
                      imageExtensions.contains(u.pathExtension.lowercased()),
                      fm.fileExists(atPath: u.path) else { return }
                url = u
            } else {
                let expanded = (cleaned as NSString).expandingTildeInPath
                let path = expanded.hasPrefix("/") ? expanded : (cwd as NSString).appendingPathComponent(expanded)
                let u = URL(fileURLWithPath: path).standardizedFileURL
                guard imageExtensions.contains(u.pathExtension.lowercased()),
                      fm.fileExists(atPath: u.path) else { return }
                url = u
            }
            let key = url.absoluteString
            guard seen.insert(key).inserted else { return }
            let rawLabel = (label ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let fallback = url.deletingPathExtension().lastPathComponent
                .replacingOccurrences(of: "_", with: " ")
                .replacingOccurrences(of: "-", with: " ")
                .capitalized
            let caption = (!rawLabel.isEmpty && !rawLabel.contains("/")) ? rawLabel : fallback
            results.append(ResolvedImage(url: url, caption: caption))
        }

        // 1. Markdown links & images: ![alt](target) or [label](target)
        let mdPattern = #"!?\[([^\]]*)\]\(([^)\s]+)\)"#
        if let regex = try? NSRegularExpression(pattern: mdPattern) {
            for m in regex.matches(in: text, range: fullRange) {
                let label = ns.substring(with: m.range(at: 1))
                let target = ns.substring(with: m.range(at: 2))
                addCandidate(rawTarget: target, label: label)
            }
        }

        // 2. Direct remote URLs, file:// URLs, or absolute /Users/... paths
        let directPattern = #"(?:https?://|file://|/Users/|~/)[^\s\)\]>\"'`]+\.(?:png|jpe?g|webp|gif|heic)(?:\?[^\s\)\]>\"'`]*)?"#
        if let regex = try? NSRegularExpression(pattern: directPattern, options: [.caseInsensitive]) {
            for m in regex.matches(in: text, range: fullRange) {
                addCandidate(rawTarget: ns.substring(with: m.range), label: nil)
            }
        }

        return results
    }
}

// MARK: - Presentation-grade Inline Image Gallery

@MainActor
private enum LocalChatImageCache {
    static var cache: [String: NSImage] = [:]

    static func image(for url: URL) -> NSImage? {
        let key = url.path
        if let hit = cache[key] { return hit }
        guard let img = NSImage(contentsOf: url) else { return nil }
        if cache.count > 120 { cache.removeAll(keepingCapacity: true) }
        cache[key] = img
        return img
    }
}

private struct PresentationImageGallery: View {
    let images: [MessageBubble.ResolvedImage]
    let onPreview: (AttachmentItem) -> Void

    var body: some View {
        if images.count == 1, let first = images.first {
            imageCard(first, maxHeight: 360)
        } else {
            VStack(alignment: .leading, spacing: 12) {
                // Hero first image if odd count (e.g. 1 lineup + 4 character sheets = 5)
                if images.count >= 3 && images.count % 2 == 1, let hero = images.first {
                    imageCard(hero, maxHeight: 320)
                    twoColumnRows(Array(images.dropFirst()), maxHeight: 210)
                } else {
                    twoColumnRows(images, maxHeight: 220)
                }
            }
        }
    }

    @ViewBuilder
    private func twoColumnRows(_ items: [MessageBubble.ResolvedImage], maxHeight: CGFloat) -> some View {
        let rows = stride(from: 0, to: items.count, by: 2).map { idx in
            Array(items[idx..<min(idx + 2, items.count)])
        }
        VStack(alignment: .leading, spacing: 12) {
            ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                HStack(alignment: .top, spacing: 12) {
                    ForEach(row) { item in
                        imageCard(item, maxHeight: maxHeight)
                            .frame(maxWidth: .infinity)
                    }
                    if row.count == 1 {
                        Spacer()
                            .frame(maxWidth: .infinity)
                    }
                }
            }
        }
    }

    @ViewBuilder
    private func imageCard(_ item: MessageBubble.ResolvedImage, maxHeight: CGFloat) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            ZStack {
                Color(hex: "#050505")
                if item.isLocal {
                    if let nsImg = LocalChatImageCache.image(for: item.url) {
                        Image(nsImage: nsImg)
                            .resizable()
                            .interpolation(.high)
                            .aspectRatio(contentMode: .fit)
                            .frame(maxWidth: .infinity, maxHeight: maxHeight)
                    } else {
                        Image(systemName: "photo")
                            .font(.title2)
                            .foregroundStyle(RosePine.muted)
                            .frame(height: 120)
                    }
                } else {
                    AsyncImage(url: item.url) { phase in
                        switch phase {
                        case .success(let image):
                            image
                                .resizable()
                                .aspectRatio(contentMode: .fit)
                                .frame(maxWidth: .infinity, maxHeight: maxHeight)
                        case .failure:
                            Image(systemName: "photo")
                                .foregroundStyle(RosePine.muted)
                                .frame(height: 120)
                        default:
                            ProgressView()
                                .controlSize(.small)
                                .frame(height: 120)
                        }
                    }
                }
            }
            .frame(maxWidth: .infinity)
            .contentShape(Rectangle())
            .onTapGesture {
                if item.isLocal {
                    onPreview(AttachmentItem.from(url: item.url))
                } else {
                    NSWorkspace.shared.open(item.url)
                }
            }

            HStack(spacing: 8) {
                Text(item.caption)
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(RosePine.text)
                    .lineLimit(1)
                Spacer()
                Text(item.url.lastPathComponent)
                    .font(.caption2.monospaced())
                    .foregroundStyle(RosePine.muted)
                    .lineLimit(1)
                if item.isLocal {
                    Button {
                        NSWorkspace.shared.activateFileViewerSelecting([item.url])
                    } label: {
                        Image(systemName: "folder")
                            .font(.caption2)
                            .foregroundStyle(RosePine.subtle)
                    }
                    .buttonStyle(.plain)
                    .help("Reveal in Finder")
                }
                Button {
                    if item.isLocal {
                        onPreview(AttachmentItem.from(url: item.url))
                    } else {
                        NSWorkspace.shared.open(item.url)
                    }
                } label: {
                    Image(systemName: "arrow.up.left.and.arrow.down.right")
                        .font(.caption2)
                        .foregroundStyle(RosePine.subtle)
                }
                .buttonStyle(.plain)
                .help("Expand")
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(RosePine.surface)
        }
        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .stroke(Color.white.opacity(0.14), lineWidth: 1)
        )
        .shadow(color: .black.opacity(0.45), radius: 12, y: 6)
    }
}

private struct CodeBlockCard: View {
    let language: String
    let code: String
    @State private var copied = false

    private var label: String {
        let trimmed = language.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty { return "TERMINAL" }
        return trimmed.uppercased()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                Image(systemName: "terminal")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(RosePine.foam)
                Text(label)
                    .font(.system(size: 11, weight: .semibold, design: .monospaced))
                    .foregroundStyle(RosePine.foam.opacity(0.85))
                Spacer()
                Button {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(code, forType: .string)
                    copied = true
                    DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) {
                        copied = false
                    }
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: copied ? "checkmark" : "doc.on.doc")
                        Text(copied ? "Copied" : "Copy")
                    }
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(copied ? RosePine.foam : RosePine.subtle)
                }
                .buttonStyle(.plain)
            }

            ScrollView(.horizontal, showsIndicators: false) {
                Text(code)
                    .font(.system(size: 14, weight: .medium, design: .monospaced))
                    .foregroundStyle(RosePine.foam)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .padding(12)
        .background(Color.black.opacity(0.72), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .stroke(RosePine.foam.opacity(0.32), lineWidth: 1)
        )
    }
}
