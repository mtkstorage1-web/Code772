import AppKit
import SwiftUI
import UniformTypeIdentifiers

struct ComposerView: View {
    @Bindable var store: CockpitStore
    @State private var isDropTargeted = false
    @State private var pasteMonitor: Any?
    @FocusState private var fieldFocused: Bool
    @State private var slashIndex = 0
    /// Draft value for which the user pressed Esc; hides the slash menu until the draft changes.
    @State private var slashDismissedDraft: String?
    @State private var showThinkerPopover = false

    private static let modes: [(id: String, label: String, icon: String)] = [
        ("auto", "Auto", "sparkles"),
        ("solo", "Solo", "person.fill"),
        ("loop", "Loop", "arrow.triangle.2.circlepath"),
    ]

    private var shortCwd: String {
        URL(fileURLWithPath: store.cwd).lastPathComponent
    }

    private var canSend: Bool {
        let hasText = !store.draft.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        return (hasText || !store.pendingAttachments.isEmpty) && store.connected
    }

    private var hasAttachments: Bool { !store.pendingAttachments.isEmpty }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if hasAttachments {
                attachmentStrip
                    .transition(.move(edge: .bottom).combined(with: .opacity))
            }

            HStack(alignment: .center, spacing: 10) {
                attachButton
                nodeSetupButton

                Button {
                    store.openInWezTerm()
                } label: {
                    Image(systemName: "terminal")
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(RosePine.foam)
                        .frame(width: 34, height: 34)
                        .background(Color.white.opacity(0.09), in: Circle())
                        .overlay(Circle().stroke(Color.white.opacity(0.14), lineWidth: 1))
                        .contentShape(Circle())
                }
                .buttonStyle(.plain)
                .help("Open this session & agent setup in WezTerm")

                TextField(
                    store.inputTarget == .terminal || !store.hasConfiguredThinker
                        ? "\(shortCwd) $  Run terminal command..."
                        : (store.thinkerNodes.count > 1
                            ? "Message \(store.thinkerNodes.count) Thinkers..."
                            : "Message \(store.agentLabel(store.thinkerNode?.agent ?? store.thinker))..."),
                    text: $store.draft,
                    axis: .vertical
                )
                .textFieldStyle(.plain)
                .font(.system(size: 17, weight: .regular))
                .foregroundStyle(RosePine.text)
                .lineLimit(1...5)
                .focused($fieldFocused)
                .onSubmit {
                    submit()
                }
                .onKeyPress(.downArrow) { moveSlashSelection(1) }
                .onKeyPress(.upArrow) { moveSlashSelection(-1) }
                .onKeyPress(.tab) { applyHighlightedSlashCommand() ? .handled : .ignored }
                .onKeyPress(.escape) {
                    guard slashMenuVisible else { return .ignored }
                    slashDismissedDraft = store.draft
                    return .handled
                }
                .onChange(of: slashQuery) { _, _ in slashIndex = 0 }

                if store.hasConfiguredThinker {
                    thinkerModePill
                }

                targetToggleButton

                writeAccessPill

                sendOrStopButton
            }
        }
        .overlay(alignment: .topLeading) {
            if slashMenuVisible {
                slashMenu
                    .alignmentGuide(.top) { d in d[.bottom] + 14 }
                    .padding(.leading, 4)
                    .transition(.opacity.combined(with: .move(edge: .bottom)))
            }
        }
        .animation(.easeOut(duration: 0.14), value: slashMenuVisible)
        .padding(.leading, 10)
        .padding(.trailing, 14)
        .padding(.top, hasAttachments ? 12 : 10)
        .padding(.bottom, 10)
        .glassCard(
            cornerRadius: hasAttachments ? 22 : 28,
            tint: isDropTargeted ? RosePine.foam.opacity(0.22) : RosePine.surface.opacity(0.48)
        )
        .overlay(
            RoundedRectangle(cornerRadius: hasAttachments ? 22 : 28, style: .continuous)
                .stroke(isDropTargeted ? RosePine.foam : Color.clear, lineWidth: 1.5)
        )
        .animation(.spring(response: 0.28, dampingFraction: 0.86), value: store.pendingAttachments.count)
        .padding(.trailing, 56)
        .onDrop(of: AttachmentIntake.dropTypes, isTargeted: $isDropTargeted) { providers in
            AttachmentIntake.load(providers: providers) { url in
                store.addAttachment(url: url)
            }
        }
        .onAppear(perform: installPasteMonitor)
        .onDisappear(perform: removePasteMonitor)
    }

    // MARK: Thinker / model / mode

    private var thinkerAgent: String { store.thinkerNode?.agent ?? store.thinker }

    private var thinkerModelId: String {
        if let m = store.thinkerNode?.model, !m.isEmpty { return m }
        return store.agents.first(where: { $0.id == thinkerAgent })?.model ?? ""
    }

    private var modeLabel: String {
        Self.modes.first(where: { $0.id == store.mode })?.label ?? store.mode.capitalized
    }

    /// Compact "logo Model · MODE" pill; click for a quick mode/model switcher.
    private var thinkerModePill: some View {
        let extra = store.thinkerNodes.count - 1
        return Button {
            showThinkerPopover.toggle()
        } label: {
            HStack(spacing: 5) {
                AgentLogo(agentId: thinkerAgent, size: 14)
                Text(store.modelShortLabel(agentId: thinkerAgent, modelId: thinkerModelId))
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(RosePine.text)
                    .lineLimit(1)
                if extra > 0 {
                    Text("+\(extra)")
                        .font(.system(size: 10, weight: .bold, design: .monospaced))
                        .foregroundStyle(RosePine.iris)
                }
                Text("·")
                    .foregroundStyle(RosePine.muted)
                Text(modeLabel.uppercased())
                    .font(.system(size: 10, weight: .bold, design: .monospaced))
                    .foregroundStyle(RosePine.gold)
            }
            .padding(.horizontal, 9)
            .padding(.vertical, 6)
            .background(Color.white.opacity(0.07), in: Capsule())
            .overlay(Capsule().stroke(Color.white.opacity(0.14), lineWidth: 1))
            .fixedSize()
        }
        .buttonStyle(.plain)
        .help("Thinker \(store.agentLabel(thinkerAgent)) · mode \(modeLabel) — click to switch (or type /)")
        .popover(isPresented: $showThinkerPopover, arrowEdge: .top) {
            thinkerPopoverContent
        }
    }

    private var thinkerPopoverContent: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("MODE")
                .font(.caption2.weight(.semibold))
                .foregroundStyle(RosePine.muted)
            Picker("Mode", selection: Binding(get: { store.mode }, set: { applyMode($0) })) {
                ForEach(Self.modes, id: \.id) { m in
                    Text(m.label).tag(m.id)
                }
            }
            .pickerStyle(.segmented)
            .labelsHidden()

            let models = store.modelsForAgent(thinkerAgent)
            if !models.isEmpty {
                Text("\(store.agentLabel(thinkerAgent).uppercased()) MODEL")
                    .font(.caption2.weight(.semibold))
                    .foregroundStyle(RosePine.muted)
                VStack(alignment: .leading, spacing: 2) {
                    ForEach(models) { m in
                        Button {
                            applyThinkerModel(m.id)
                            showThinkerPopover = false
                        } label: {
                            HStack {
                                Text(m.label)
                                Spacer()
                                if m.id == thinkerModelId {
                                    Image(systemName: "checkmark")
                                        .foregroundStyle(RosePine.iris)
                                }
                            }
                            .font(.callout)
                            .padding(.horizontal, 8)
                            .padding(.vertical, 5)
                            .contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                    }
                }
            }
        }
        .padding(14)
        .frame(width: 260)
    }

    private func applyMode(_ mode: String) {
        store.mode = mode // optimistic; the bridge echoes config_updated
        store.setMode(mode)
    }

    private func applyThinkerModel(_ modelId: String) {
        if let id = store.thinkerNode?.id, let idx = store.boardNodes.firstIndex(where: { $0.id == id }) {
            store.boardNodes[idx].model = modelId
        }
        store.setModel(thinkerAgent, model: modelId)
        store.saveBoardNodesToBridge()
    }

    // MARK: Write access

    /// Agents that can modify files this turn: enabled workers with write=true (+ a write-enabled Thinker).
    private var writeCapableAgents: [String] {
        var names = store.agents.filter { $0.worker && $0.write }.map { store.agentLabel($0.id) }
        if store.hasConfiguredThinker && store.thinkerWrite {
            names.insert("\(store.agentLabel(thinkerAgent)) (Thinker)", at: 0)
        }
        return names
    }

    private var writeAccessPill: some View {
        let writers = writeCapableAgents
        let canWrite = !writers.isEmpty
        let tint = canWrite ? RosePine.gold : RosePine.foam
        return Button {
            withAnimation(.spring(response: 0.25, dampingFraction: 0.85)) {
                store.showNodeSetup = true
            }
        } label: {
            HStack(spacing: 4) {
                Image(systemName: canWrite ? "pencil.line" : "lock.fill")
                    .font(.system(size: 10, weight: .bold))
                Text(canWrite ? "Write" : "Read-only")
                    .font(.system(size: 11, weight: .semibold))
            }
            .foregroundStyle(tint)
            .padding(.horizontal, 9)
            .padding(.vertical, 6)
            .background(tint.opacity(0.14), in: Capsule())
            .overlay(Capsule().stroke(tint.opacity(0.45), lineWidth: 1))
            .fixedSize()
        }
        .buttonStyle(.plain)
        .help(canWrite
              ? "Write-capable: \(writers.joined(separator: ", ")) can modify files. Click to change in Node Setup."
              : "Read-only: no enabled worker has write access. Click to change in Node Setup.")
    }

    // MARK: Slash commands

    private struct SlashCommand: Identifiable {
        let id: String
        let title: String
        let subtitle: String
        let icon: String
        let isCurrent: Bool
        let run: () -> Void
    }

    /// Range of the trailing `/token` being typed, if any.
    private var slashTokenRange: Range<String.Index>? {
        let draft = store.draft
        guard let slash = draft.lastIndex(of: "/") else { return nil }
        if slash != draft.startIndex {
            // Only a word-initial slash counts (so URLs / paths mid-word don't trigger).
            guard draft[draft.index(before: slash)].isWhitespace else { return nil }
            // In terminal mode `/` is a path character; only a draft that *starts* with `/` is a command.
            if store.inputTarget == .terminal || !store.hasConfiguredThinker { return nil }
        }
        let token = draft[slash...]
        guard !token.contains(where: { $0.isWhitespace && $0 != " " }) else { return nil }
        // Allow "/mode solo" (one inner space) but not longer prose.
        if token.filter({ $0 == " " }).count > 1 || token.hasSuffix("  ") { return nil }
        return slash..<draft.endIndex
    }

    private var slashQuery: String? {
        guard let range = slashTokenRange else { return nil }
        return String(store.draft[range].dropFirst()).lowercased()
    }

    private var slashCommands: [SlashCommand] {
        var cmds: [SlashCommand] = []
        if store.hasConfiguredThinker {
            for m in Self.modes {
                cmds.append(SlashCommand(
                    id: "mode.\(m.id)", title: "Mode: \(m.label)", subtitle: "mode",
                    icon: m.icon, isCurrent: store.mode == m.id, run: { applyMode(m.id) }
                ))
            }
            for m in store.modelsForAgent(thinkerAgent) {
                cmds.append(SlashCommand(
                    id: "model.\(m.id)", title: "Model: \(m.label)",
                    subtitle: "model \(store.agentLabel(thinkerAgent).lowercased()) \(m.short.lowercased())",
                    icon: "cpu", isCurrent: m.id == thinkerModelId, run: { applyThinkerModel(m.id) }
                ))
            }
            let toTerminal = store.inputTarget == .agent
            cmds.append(SlashCommand(
                id: "target", title: toTerminal ? "Talk to Terminal" : "Talk to Agents",
                subtitle: "target input terminal agents", icon: toTerminal ? "terminal.fill" : "sparkles",
                isCurrent: false, run: { store.inputTarget = toTerminal ? .terminal : .agent }
            ))
        }
        for v in AppViewMode.allCases {
            cmds.append(SlashCommand(
                id: "view.\(v.rawValue)", title: "Go to \(v.rawValue)", subtitle: "view open",
                icon: Self.viewIcon(v), isCurrent: store.activeView == v, run: { store.activeView = v }
            ))
        }
        cmds.append(SlashCommand(
            id: "nodes", title: "Node Setup", subtitle: "agents workers write permissions",
            icon: "point.3.connected.trianglepath.dotted", isCurrent: store.showNodeSetup,
            run: { store.showNodeSetup = true }
        ))
        return cmds
    }

    private var filteredSlashCommands: [SlashCommand] {
        guard let query = slashQuery else { return [] }
        let words = query.split(whereSeparator: { $0.isWhitespace }).map(String.init)
        guard !words.isEmpty else { return slashCommands }
        return slashCommands.filter { cmd in
            let hay = "\(cmd.title) \(cmd.subtitle)".lowercased()
            return words.allSatisfy { hay.contains($0) }
        }
    }

    private var slashMenuVisible: Bool {
        slashQuery != nil && slashDismissedDraft != store.draft && !filteredSlashCommands.isEmpty
    }

    private static func viewIcon(_ v: AppViewMode) -> String {
        switch v {
        case .chat: return "bubble.left.and.bubble.right"
        case .terminal: return "terminal"
        case .orchestration: return "point.3.filled.connected.trianglepath.dotted"
        case .tasks: return "list.bullet.rectangle"
        case .sessions: return "clock.arrow.circlepath"
        case .meter: return "gauge.with.dots.needle.33percent"
        case .plugins: return "puzzlepiece.extension"
        }
    }

    private var slashMenu: some View {
        let cmds = filteredSlashCommands
        let selected = min(slashIndex, max(cmds.count - 1, 0))
        return VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Image(systemName: "magnifyingglass")
                Text("/" + (slashQuery ?? ""))
                    .font(.system(size: 11.5, weight: .semibold, design: .monospaced))
                Spacer()
                Text("↑↓ select · ↩ run · esc")
                    .font(.system(size: 10, design: .monospaced))
            }
            .font(.system(size: 11))
            .foregroundStyle(RosePine.subtle)
            .padding(.horizontal, 6)

            ScrollViewReader { proxy in
                ScrollView(.vertical, showsIndicators: false) {
                    VStack(spacing: 2) {
                        ForEach(Array(cmds.enumerated()), id: \.element.id) { idx, cmd in
                            Button {
                                runSlashCommand(cmd)
                            } label: {
                                HStack(spacing: 8) {
                                    Image(systemName: cmd.icon)
                                        .font(.system(size: 12, weight: .semibold))
                                        .foregroundStyle(RosePine.iris)
                                        .frame(width: 18)
                                    Text(cmd.title)
                                        .font(.system(size: 13, weight: .medium))
                                        .foregroundStyle(RosePine.text)
                                    Spacer()
                                    if cmd.isCurrent {
                                        Image(systemName: "checkmark")
                                            .font(.system(size: 10, weight: .bold))
                                            .foregroundStyle(RosePine.foam)
                                    }
                                }
                                .padding(.horizontal, 8)
                                .padding(.vertical, 6)
                                .background(
                                    idx == selected ? RosePine.iris.opacity(0.22) : Color.clear,
                                    in: RoundedRectangle(cornerRadius: 8, style: .continuous)
                                )
                                .contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                            .id(cmd.id)
                            .onHover { if $0 { slashIndex = idx } }
                        }
                    }
                }
                .frame(maxHeight: 260)
                .fixedSize(horizontal: false, vertical: true)
                .onChange(of: selected) { _, new in
                    if cmds.indices.contains(new) { proxy.scrollTo(cmds[new].id) }
                }
            }
        }
        .padding(8)
        .frame(width: 340)
        .glassCard(cornerRadius: 14, tint: RosePine.surface.opacity(0.85))
        .shadow(color: .black.opacity(0.4), radius: 16, y: 6)
    }

    private func moveSlashSelection(_ delta: Int) -> KeyPress.Result {
        guard slashMenuVisible else { return .ignored }
        let count = filteredSlashCommands.count
        slashIndex = (min(slashIndex, count - 1) + delta + count) % count
        return .handled
    }

    /// Runs the highlighted command; returns false when the menu isn't showing.
    @discardableResult
    private func applyHighlightedSlashCommand() -> Bool {
        guard slashMenuVisible else { return false }
        let cmds = filteredSlashCommands
        runSlashCommand(cmds[min(slashIndex, cmds.count - 1)])
        return true
    }

    /// Strips only the `/token` and keeps the rest of the draft, then runs the command.
    private func runSlashCommand(_ cmd: SlashCommand) {
        if let range = slashTokenRange {
            store.draft.removeSubrange(range)
        }
        slashIndex = 0
        slashDismissedDraft = nil
        cmd.run()
        fieldFocused = true
    }

    // MARK: Subviews

    private var attachButton: some View {
        Button {
            store.addAttachments(AttachmentIntake.pickFiles(startingAt: store.cwd))
        } label: {
            Image(systemName: "plus")
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(RosePine.text.opacity(0.9))
                .frame(width: 34, height: 34)
                .background(Color.white.opacity(0.09), in: Circle())
                .overlay(Circle().stroke(Color.white.opacity(0.14), lineWidth: 1))
                .contentShape(Circle())
        }
        .buttonStyle(.plain)
        .help("Attach files, photos or videos (or drop / ⌘V paste)")
    }

    private var nodeSetupButton: some View {
        let active = store.showNodeSetup
        let hasAgents = !store.boardNodes.isEmpty
        return Button {
            withAnimation(.spring(response: 0.25, dampingFraction: 0.85)) {
                store.showNodeSetup.toggle()
            }
        } label: {
            Image(systemName: "point.3.connected.trianglepath.dotted")
                .font(.system(size: 14, weight: .semibold))
                .foregroundStyle(active ? RosePine.base : (hasAgents ? RosePine.iris : RosePine.text.opacity(0.85)))
                .frame(width: 34, height: 34)
                .background(
                    active ? RosePine.iris : (hasAgents ? RosePine.iris.opacity(0.16) : Color.white.opacity(0.09)),
                    in: Circle()
                )
                .overlay(
                    Circle().stroke(
                        active || hasAgents ? RosePine.iris.opacity(0.65) : Color.white.opacity(0.14),
                        lineWidth: 1
                    )
                )
                .contentShape(Circle())
        }
        .buttonStyle(.plain)
        .help("Session Agent & Node Setup (\(store.boardNodes.count) node\(store.boardNodes.count == 1 ? "" : "s"))")
    }

    private var targetToggleButton: some View {
        let isTerminal = store.inputTarget == .terminal || !store.hasConfiguredThinker
        return Button {
            withAnimation(.easeOut(duration: 0.16)) {
                if !store.hasConfiguredThinker {
                    store.showNodeSetup = true
                } else {
                    store.inputTarget = (store.inputTarget == .agent) ? .terminal : .agent
                }
            }
        } label: {
            HStack(spacing: 5) {
                if isTerminal {
                    Image(systemName: "terminal.fill")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(RosePine.foam)
                    Text("Terminal")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(RosePine.foam)
                } else {
                    AgentLogo(agentId: store.thinkerNode?.agent ?? store.thinker, size: 15)
                    Text("Agents")
                        .font(.system(size: 11.5, weight: .semibold))
                        .foregroundStyle(RosePine.iris)
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
            .background(
                (isTerminal ? RosePine.foam : RosePine.iris).opacity(0.16),
                in: Capsule()
            )
            .overlay(
                Capsule().stroke(
                    (isTerminal ? RosePine.foam : RosePine.iris).opacity(0.45),
                    lineWidth: 1
                )
            )
        }
        .buttonStyle(.plain)
        .help(isTerminal ? "Talking to Terminal (click to switch to AI Agents)" : "Talking to AI Agents (click to switch to Terminal)")
    }

    private var attachmentStrip: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 10) {
                ForEach(store.pendingAttachments) { item in
                    if item.isMedia {
                        AttachmentThumbnailView(item: item, size: 56)
                            .overlay(alignment: .topTrailing) {
                                RemoveBadge { store.removeAttachment(item.id) }
                                    .offset(x: 6, y: -6)
                            }
                            .help("\(item.name) · \(item.sizeLabel)")
                    } else {
                        AttachmentFileChip(item: item) {
                            store.removeAttachment(item.id)
                        }
                    }
                }
            }
            .padding(.top, 6)
            .padding(.trailing, 6)
            .padding(.leading, 4)
        }
    }

    @ViewBuilder
    private var sendOrStopButton: some View {
        if store.isActiveTabRunning {
            Button {
                store.cancelTurn()
            } label: {
                Image(systemName: "stop.fill")
                    .font(.system(size: 14, weight: .bold))
                    .foregroundStyle(RosePine.base)
                    .frame(width: 36, height: 36)
                    .background(RosePine.love, in: Circle())
            }
            .buttonStyle(.plain)
            .keyboardShortcut(".", modifiers: .command)
            .help("Stop (⌘.)")
        } else {
            Button {
                submit()
            } label: {
                Image(systemName: "arrow.up")
                    .font(.system(size: 15, weight: .bold))
                    .foregroundStyle(RosePine.base)
                    .frame(width: 36, height: 36)
                    .background(
                        canSend
                            ? (store.hasConfiguredThinker ? RosePine.iris : RosePine.foam)
                            : RosePine.muted.opacity(0.45),
                        in: Circle()
                    )
            }
            .buttonStyle(.plain)
            .disabled(!canSend)
            .keyboardShortcut(.return, modifiers: .command)
            .help(store.isActiveTabRunning ? "Running..." : "Run / Send (↩ or ⌘↩)")
        }
    }

    // MARK: Actions

    private func submit() {
        if applyHighlightedSlashCommand() { return }
        guard canSend else { return }
        let text = store.draft.trimmingCharacters(in: .whitespacesAndNewlines)
        // Keep the draft only if THIS tab is already running a turn.
        if store.isActiveTabRunning && !(store.pendingAttachments.isEmpty && store.isTerminalCommand(text)) {
            NSSound.beep()
            return
        }
        store.draft = ""
        store.sendPrompt(text)
    }

    /// ⌘V: attach copied files / images; plain text falls through to the text field.
    private func installPasteMonitor() {
        guard pasteMonitor == nil else { return }
        pasteMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { event in
            let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
            guard flags == .command, event.charactersIgnoringModifiers?.lowercased() == "v",
                  store.activeView == .chat,
                  let window = event.window, window.isKeyWindow,
                  window.firstResponder is NSTextView,
                  let urls = AttachmentIntake.urlsFromPasteboard() else {
                return event
            }
            store.addAttachments(urls)
            return nil
        }
    }

    private func removePasteMonitor() {
        if let pasteMonitor {
            NSEvent.removeMonitor(pasteMonitor)
        }
        pasteMonitor = nil
    }
}
