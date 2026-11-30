import SwiftUI

/// Agents available in the floating palette. Any number of copies may be placed on the board.
private let paletteAgents = ["gemini", "claude", "codex", "codex2", "codex3"]

/// In-flight drag from the Agent Palette onto the canvas.
private struct PaletteDrag: Equatable {
    var agent: String
    var location: CGPoint
}

struct WorkflowBoardView: View {
    @Bindable var store: CockpitStore
    @State private var connectMode = false
    @State private var showPresets = false
    @State private var newPresetName = ""
    @State private var linkingFromId: String?
    @State private var draggingNodeId: String?
    @State private var dragTranslation: CGSize = .zero
    @State private var paletteDrag: PaletteDrag?
    @State private var canvasSize: CGSize = .zero

    /// Drops whose y is above this are treated as "dropped back on the palette" (cancel).
    private let paletteDropCutoffY: CGFloat = 92

    private func livePosition(for node: BoardNode) -> CGPoint {
        if draggingNodeId == node.id {
            return CGPoint(
                x: node.position.x + dragTranslation.width,
                y: node.position.y + dragTranslation.height
            )
        }
        return node.position
    }

    private func clampedX(_ x: CGFloat) -> CGFloat {
        let maxX = canvasSize.width > 0 ? max(140, canvasSize.width - 80) : .greatestFiniteMagnitude
        return min(max(140, x), maxX)
    }

    /// Where a palette drag would land if released now (nil = over the palette → cancel).
    private func snappedDropPoint(for drag: PaletteDrag) -> CGPoint? {
        guard drag.location.y > paletteDropCutoffY else { return nil }
        let rank = BoardRank.nearestRank(for: drag.location.y)
        return CGPoint(x: clampedX(drag.location.x), y: BoardRank.y(for: rank))
    }

    private var paletteTargetRank: Int? {
        guard let drag = paletteDrag, let p = snappedDropPoint(for: drag) else { return nil }
        return BoardRank.nearestRank(for: p.y)
    }

    private func collapseAll(except keepId: String? = nil) {
        for i in store.boardNodes.indices {
            store.boardNodes[i].isMinimized = (store.boardNodes[i].id != keepId)
        }
    }

    var body: some View {
        ZStack(alignment: .topLeading) {
            GeometryReader { geo in
                ZStack(alignment: .topLeading) {
                    // Tap blank canvas to collapse open squares back to circles and cancel linking
                    Color.clear
                        .contentShape(Rectangle())
                        .onTapGesture {
                            connectMode = false
                            linkingFromId = nil
                            withAnimation(.spring(response: 0.22, dampingFraction: 0.85)) {
                                collapseAll()
                            }
                        }

                    // Fixed ranked horizontal lines (Line 1 Main -> Line 5)
                    Canvas { context, size in
                        for (idx, ly) in BoardRank.lineY.enumerated() {
                            let isTarget = paletteTargetRank == idx + 1
                            var line = Path()
                            line.move(to: CGPoint(x: 24, y: ly))
                            line.addLine(to: CGPoint(x: max(size.width - 76, 100), y: ly))
                            context.stroke(
                                line,
                                with: .color(
                                    isTarget
                                        ? RosePine.foam.opacity(0.55)
                                        : Color.white.opacity(idx == 0 ? 0.16 : 0.08)
                                ),
                                style: StrokeStyle(lineWidth: isTarget ? 2 : 1, dash: (idx == 0 || isTarget) ? [] : [5, 6])
                            )
                        }
                    }
                    .allowsHitTesting(false)

                    ForEach(0..<BoardRank.count, id: \.self) { idx in
                        let isTarget = paletteTargetRank == idx + 1
                        Text(BoardRank.labels[idx])
                            .font(.system(size: 10, weight: .semibold, design: .monospaced))
                            .foregroundStyle(
                                isTarget
                                    ? RosePine.foam
                                    : (idx == 0 ? RosePine.text.opacity(0.65) : RosePine.muted.opacity(0.75))
                            )
                            .position(x: 78, y: BoardRank.lineY[idx] - 14)
                            .allowsHitTesting(false)
                    }

                    // Live smooth bezier dependency curves
                    Canvas { context, _ in
                        for target in store.boardNodes {
                            for depId in target.dependsOn {
                                guard let source = store.boardNodes.first(where: { $0.id == depId }) else { continue }
                                let sPos = livePosition(for: source)
                                let tPos = livePosition(for: target)
                                let sRadius: CGFloat = source.isMinimized ? 50 : 170
                                let tRadius: CGFloat = target.isMinimized ? 50 : 170
                                var path = Path()
                                let start = CGPoint(x: sPos.x + sRadius, y: sPos.y)
                                let end = CGPoint(x: tPos.x - tRadius, y: tPos.y)
                                let midX = (start.x + end.x) / 2
                                path.move(to: start)
                                path.addCurve(
                                    to: end,
                                    control1: CGPoint(x: midX, y: start.y),
                                    control2: CGPoint(x: midX, y: end.y)
                                )
                                context.stroke(path, with: .color(RosePine.iris.opacity(0.85)), lineWidth: 2)
                            }
                        }
                    }
                    .allowsHitTesting(false)

                    if store.boardNodes.isEmpty && paletteDrag == nil {
                        VStack(spacing: 12) {
                            Text("No Agents Configured")
                                .font(.title3.weight(.semibold))
                                .foregroundStyle(RosePine.text)
                            Text("Drag an agent from the palette onto a line — or tap it to add. Add as many copies as you like.")
                                .font(.callout)
                                .foregroundStyle(RosePine.subtle)
                                .multilineTextAlignment(.center)
                        }
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                        .allowsHitTesting(false)
                    }

                    // Zero-delay draggable square/circle glass nodes
                    ForEach($store.boardNodes) { $node in
                        let isDragging = draggingNodeId == node.id
                        SquareAgentNode(
                            node: $node,
                            store: store,
                            isLinkingSource: linkingFromId == node.id,
                            isLinkingActive: linkingFromId != nil,
                            onStartLink: {
                                if let from = linkingFromId {
                                    store.toggleDependency(from: from, to: node.id)
                                    linkingFromId = nil
                                } else {
                                    linkingFromId = node.id
                                }
                            },
                            onDelete: {
                                if linkingFromId == node.id { linkingFromId = nil }
                                store.removeBoardNode(node.id)
                                store.syncNodesToBridge()
                            }
                        )
                        .position(node.position)
                        .offset(isDragging ? dragTranslation : .zero)
                        .zIndex(isDragging ? 20 : (node.isMinimized ? 2 : 10))
                        .transition(.scale(scale: 0.4).combined(with: .opacity))
                        .gesture(
                            DragGesture(
                                minimumDistance: node.isMinimized ? 0 : 4,
                                coordinateSpace: .named("boardCanvas")
                            )
                            .onChanged { value in
                                draggingNodeId = node.id
                                dragTranslation = value.translation
                            }
                            .onEnded { value in
                                let dist = hypot(value.translation.width, value.translation.height)
                                if node.isMinimized && dist < 5 {
                                    if connectMode || linkingFromId != nil {
                                        if let from = linkingFromId {
                                            if from != node.id {
                                                store.toggleDependency(from: from, to: node.id)
                                            }
                                            linkingFromId = nil
                                        } else {
                                            linkingFromId = node.id
                                        }
                                    } else {
                                        withAnimation(.spring(response: 0.24, dampingFraction: 0.85)) {
                                            collapseAll(except: node.id)
                                        }
                                    }
                                } else {
                                    let rawY = node.position.y + value.translation.height
                                    let snappedRank = BoardRank.nearestRank(for: rawY)
                                    let newX = clampedX(node.position.x + value.translation.width)
                                    withAnimation(.spring(response: 0.2, dampingFraction: 0.85)) {
                                        node.rank = snappedRank
                                        node.position = CGPoint(x: newX, y: BoardRank.y(for: snappedRank))
                                    }
                                    store.saveBoardNodesToBridge()
                                }
                                draggingNodeId = nil
                                dragTranslation = .zero
                            }
                        )
                    }
                }
                .onAppear { canvasSize = geo.size }
                .onChange(of: geo.size) { _, newSize in canvasSize = newSize }
            }

            // Live ghost for a palette drag: snap-preview ring on the target line + circle under the cursor
            if let drag = paletteDrag {
                if let snap = snappedDropPoint(for: drag) {
                    Circle()
                        .stroke(
                            RosePine.agentColor(drag.agent).opacity(0.6),
                            style: StrokeStyle(lineWidth: 1.6, dash: [5, 5])
                        )
                        .frame(width: 100, height: 100)
                        .position(snap)
                        .animation(.spring(response: 0.18, dampingFraction: 0.8), value: snap)
                        .allowsHitTesting(false)
                }
                PaletteGhost(agentId: drag.agent, label: store.agentLabel(drag.agent))
                    .position(drag.location)
                    .allowsHitTesting(false)
                    .zIndex(50)
            }

            // Top-center floating Agent Palette (always visible): drag to place, tap to add
            VStack {
                HStack(spacing: 8) {
                    Image(systemName: "square.grid.2x2")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(RosePine.muted)
                        .padding(.leading, 4)
                        .help("Agent Palette — drag onto a line or tap to add")
                    ForEach(paletteAgents, id: \.self) { aid in
                        PaletteChip(
                            agentId: aid,
                            label: store.agentLabel(aid),
                            count: store.boardNodes.filter { $0.agent == aid }.count,
                            isDragging: paletteDrag?.agent == aid
                        )
                        .gesture(paletteGesture(for: aid))
                    }
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 8)
                .glassCard(cornerRadius: 20, tint: RosePine.surface.opacity(0.6))
                .padding(.top, 14)
                Spacer()
            }
            .frame(maxWidth: .infinity)
            .zIndex(40)

            // Bottom-center minimalist circular glass icon dock
            VStack(spacing: 12) {
                Spacer()

                if showPresets {
                    presetsPanel
                }

                HStack(spacing: 14) {
                    // Prebuilt Agent Setups (create / apply / remove)
                    Button {
                        withAnimation(.spring(response: 0.22, dampingFraction: 0.85)) {
                            showPresets.toggle()
                        }
                    } label: {
                        Image(systemName: "square.stack.3d.up.fill")
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(showPresets ? RosePine.text : RosePine.subtle)
                            .glassCircle(active: showPresets, accent: RosePine.text)
                    }
                    .buttonStyle(.plain)
                    .help("Prebuilt Agent Setups (\(store.agentPresets.count))")

                    // Cycle Mode (Auto / Solo / Loop)
                    Button {
                        let order = ["auto", "solo", "loop"]
                        let next = order[((order.firstIndex(of: store.mode) ?? 0) + 1) % order.count]
                        store.setMode(next)
                    } label: {
                        Image(systemName: modeIcon(store.mode))
                            .font(.system(size: 15, weight: .medium))
                            .foregroundStyle(RosePine.rose)
                            .glassCircle(active: false, accent: RosePine.rose)
                    }
                    .buttonStyle(.plain)
                    .help("Mode: \(store.mode.capitalized) (click to cycle)")

                    // Connect (Q)
                    Button {
                        connectMode.toggle()
                        if !connectMode { linkingFromId = nil }
                    } label: {
                        Image(systemName: "link")
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(connectMode ? RosePine.gold : RosePine.text.opacity(0.85))
                            .glassCircle(active: connectMode, accent: RosePine.gold)
                    }
                    .buttonStyle(.plain)
                    .keyboardShortcut("q", modifiers: [])
                    .help(connectMode ? "Connect Mode ON (Q)" : "Connect Nodes (Q)")

                    // Parallel Fan-Out
                    Button {
                        withAnimation(.spring(response: 0.45, dampingFraction: 0.8)) {
                            store.connectAllParallel()
                        }
                    } label: {
                        Image(systemName: "arrow.triangle.branch")
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(RosePine.foam)
                            .glassCircle(active: false, accent: RosePine.foam)
                    }
                    .buttonStyle(.plain)
                    .disabled(store.boardNodes.isEmpty)
                    .help("Connect All in Parallel")

                    // Run in WezTerm (native terminal panes)
                    Button {
                        store.openInWezTerm()
                    } label: {
                        Image(systemName: "terminal.fill")
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(RosePine.foam)
                            .glassCircle(active: false, accent: RosePine.foam)
                    }
                    .buttonStyle(.plain)
                    .help("Launch Nodes in WezTerm")

                    // Run
                    Button {
                        store.syncNodesToBridge()
                        store.activeView = .chat
                        store.runBoard()
                    } label: {
                        Image(systemName: "play.fill")
                            .font(.system(size: 15, weight: .semibold))
                            .foregroundStyle(
                                store.isActiveTabRunning || !store.hasConfiguredThinker || !store.connected
                                    ? RosePine.muted
                                    : RosePine.iris
                            )
                            .glassCircle(active: store.hasConfiguredThinker && !store.isActiveTabRunning, accent: RosePine.iris)
                    }
                    .buttonStyle(.plain)
                    .disabled(store.isActiveTabRunning || !store.hasConfiguredThinker || !store.connected)
                    .help("Run Workflow")
                }
                .padding(.bottom, 24)
            }
            .frame(maxWidth: .infinity)
        }
        .coordinateSpace(name: "boardCanvas")
    }

    /// One gesture per palette chip: tap (< 5pt movement) spawns immediately in the next free slot;
    /// a drag shows a live ghost and spawns at the drop point, snapped to the nearest Line 1-5.
    private func paletteGesture(for aid: String) -> some Gesture {
        DragGesture(minimumDistance: 0, coordinateSpace: .named("boardCanvas"))
            .onChanged { value in
                let dist = hypot(value.translation.width, value.translation.height)
                guard dist >= 5 || paletteDrag != nil else { return }
                if paletteDrag == nil {
                    connectMode = false
                    linkingFromId = nil
                }
                paletteDrag = PaletteDrag(agent: aid, location: value.location)
            }
            .onEnded { value in
                let dist = hypot(value.translation.width, value.translation.height)
                let drag = paletteDrag
                paletteDrag = nil
                if dist < 5 {
                    withAnimation(.spring(response: 0.28, dampingFraction: 0.78)) {
                        _ = store.addBoardNode(agent: aid)
                    }
                    return
                }
                let final = PaletteDrag(agent: aid, location: value.location)
                guard drag != nil, let drop = snappedDropPoint(for: final) else { return }
                withAnimation(.spring(response: 0.28, dampingFraction: 0.78)) {
                    _ = store.addBoardNode(agent: aid, at: drop)
                }
            }
    }

    private var presetsPanel: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                TextField("New preset name...", text: $newPresetName)
                    .textFieldStyle(.plain)
                    .font(.callout)
                    .foregroundStyle(RosePine.text)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                    .background(RosePine.base, in: RoundedRectangle(cornerRadius: 10))
                    .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.white.opacity(0.14), lineWidth: 1))
                Button {
                    store.saveCurrentSetupAsPreset(name: newPresetName)
                    newPresetName = ""
                } label: {
                    Text("Save Current")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(RosePine.base)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 6)
                        .background(
                            newPresetName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || store.boardNodes.isEmpty
                                ? RosePine.muted
                                : RosePine.text,
                            in: Capsule()
                        )
                }
                .buttonStyle(.plain)
                .disabled(newPresetName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || store.boardNodes.isEmpty)
            }

            if store.agentPresets.isEmpty {
                Text("No prebuilt setups yet. Configure nodes and save one above.")
                    .font(.caption)
                    .foregroundStyle(RosePine.muted)
                    .padding(.vertical, 4)
            } else {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(store.agentPresets) { preset in
                            HStack(spacing: 6) {
                                Button {
                                    store.applyPreset(preset)
                                    withAnimation(.easeOut(duration: 0.15)) {
                                        showPresets = false
                                    }
                                } label: {
                                    HStack(spacing: 5) {
                                        Text(preset.name)
                                            .font(.caption.weight(.semibold))
                                            .foregroundStyle(RosePine.text)
                                        Text("\(preset.nodes.count)")
                                            .font(.caption2.monospaced())
                                            .foregroundStyle(RosePine.subtle)
                                    }
                                }
                                .buttonStyle(.plain)

                                Button {
                                    store.deletePreset(preset.id)
                                } label: {
                                    Image(systemName: "xmark")
                                        .font(.system(size: 9, weight: .bold))
                                        .foregroundStyle(RosePine.muted)
                                }
                                .buttonStyle(.plain)
                                .help("Remove preset")
                            }
                            .padding(.horizontal, 10)
                            .padding(.vertical, 6)
                            .background(RosePine.overlay, in: Capsule())
                            .overlay(Capsule().stroke(Color.white.opacity(0.14), lineWidth: 1))
                        }
                    }
                }
            }
        }
        .frame(maxWidth: 460)
        .padding(12)
        .glassCard(cornerRadius: 18, tint: RosePine.surface.opacity(0.92))
        .transition(.scale(scale: 0.94).combined(with: .opacity))
    }

    private func modeIcon(_ mode: String) -> String {
        switch mode {
        case "solo": return "person.fill"
        case "loop": return "arrow.triangle.2.circlepath"
        default: return "sparkles"
        }
    }
}

/// Palette entry: agent logo + label, with a badge showing how many copies are on the board.
private struct PaletteChip: View {
    let agentId: String
    let label: String
    let count: Int
    let isDragging: Bool
    @State private var hovering = false

    var body: some View {
        let accent = RosePine.agentColor(agentId)
        VStack(spacing: 4) {
            AgentLogo(agentId: agentId, size: 22)
            Text(label)
                .font(.system(size: 10, weight: .semibold, design: .rounded))
                .foregroundStyle(RosePine.text)
                .lineLimit(1)
        }
        .frame(width: 66, height: 54)
        .background(accent.opacity(hovering || isDragging ? 0.24 : 0.12), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .stroke(accent.opacity(hovering || isDragging ? 0.8 : 0.42), lineWidth: 1)
        )
        .overlay(alignment: .topTrailing) {
            if count > 0 {
                Text("×\(count)")
                    .font(.system(size: 9, weight: .bold, design: .monospaced))
                    .foregroundStyle(RosePine.base)
                    .padding(.horizontal, 5)
                    .padding(.vertical, 1.5)
                    .background(accent, in: Capsule())
                    .offset(x: 5, y: -5)
            }
        }
        .scaleEffect(isDragging ? 0.94 : (hovering ? 1.04 : 1))
        .animation(.spring(response: 0.2, dampingFraction: 0.8), value: hovering)
        .animation(.spring(response: 0.2, dampingFraction: 0.8), value: isDragging)
        .contentShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
        .onHover { hovering = $0 }
        .help("Drag \(label) onto a line, or tap to add another \(label) node")
    }
}

/// Translucent circle that follows the cursor while dragging an agent out of the palette.
private struct PaletteGhost: View {
    let agentId: String
    let label: String

    var body: some View {
        let accent = RosePine.agentColor(agentId)
        VStack(spacing: 4) {
            AgentLogo(agentId: agentId, size: 24)
            Text(label)
                .font(.system(size: 11, weight: .bold, design: .rounded))
                .foregroundStyle(RosePine.text)
        }
        .frame(width: 100, height: 100)
        .background(
            ZStack {
                Circle().fill(.ultraThinMaterial)
                Circle().fill(accent.opacity(0.2))
            }
        )
        .overlay(Circle().stroke(accent.opacity(0.9), lineWidth: 2))
        .shadow(color: accent.opacity(0.45), radius: 18, y: 6)
        .opacity(0.88)
        .scaleEffect(1.04)
    }
}

private struct SquareAgentNode: View {
    @Binding var node: BoardNode
    var store: CockpitStore
    let isLinkingSource: Bool
    let isLinkingActive: Bool
    let onStartLink: () -> Void
    let onDelete: () -> Void

    var body: some View {
        if node.isMinimized {
            minimizedCircle
        } else {
            expandedSquare
        }
    }

    private var roleAccent: Color {
        RoleAccent.color(node.role)
    }

    private var minimizedCircle: some View {
        let modelLabel = store.modelShortLabel(agentId: node.agent, modelId: node.model)
        let tierLabel = node.thinking.isEmpty ? "Default" : node.thinking.capitalized

        return VStack(spacing: 3) {
            // 1. Top: Provider logo
            AgentLogo(agentId: node.agent, size: 22)

            // 2. Middle: Model name (bold & legible)
            Text(modelLabel)
                .font(.system(size: 11.5, weight: .bold, design: .rounded))
                .foregroundStyle(RosePine.text)
                .lineLimit(1)
                .minimumScaleFactor(0.75)

            // 3. Bottom: Effort / tier label (muted)
            Text(tierLabel)
                .font(.system(size: 9.5, weight: .medium, design: .rounded))
                .foregroundStyle(RosePine.subtle)
                .lineLimit(1)
        }
        .padding(.horizontal, 8)
        .frame(width: 100, height: 100)
        .background(
            ZStack {
                Circle().fill(.ultraThinMaterial)
                Circle().fill(roleAccent.opacity(node.role == "Thinker" ? 0.22 : 0.16))
            }
        )
        .overlay(
            Circle()
                .stroke(
                    isLinkingSource ? RosePine.gold : roleAccent.opacity(node.role == "Thinker" ? 0.92 : 0.78),
                    lineWidth: isLinkingSource || node.role == "Thinker" ? 2.4 : 1.8
                )
        )
        .overlay(alignment: .top) {
            // Per-instance id so multiple copies of the same agent are distinguishable
            Text(node.id.uppercased())
                .font(.system(size: 8.5, weight: .bold, design: .monospaced))
                .foregroundStyle(RosePine.subtle)
                .padding(.horizontal, 5)
                .padding(.vertical, 1)
                .background(RosePine.base.opacity(0.85), in: Capsule())
                .overlay(Capsule().stroke(roleAccent.opacity(0.5), lineWidth: 0.8))
                .offset(y: -7)
        }
        .shadow(color: roleAccent.opacity(0.36), radius: 14, y: 4)
        .contentShape(Circle())
        .help("Drag to move · Tap to configure \(modelLabel) (\(node.role))")
    }

    private var expandedSquare: some View {
        VStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 14) {
                // Header: logo + node id + role badge + large action buttons
                HStack(spacing: 10) {
                    AgentLogo(agentId: node.agent, size: 22)

                    VStack(alignment: .leading, spacing: 1) {
                        Text(store.modelShortLabel(agentId: node.agent, modelId: node.model))
                            .font(.system(size: 13.5, weight: .bold, design: .rounded))
                            .foregroundStyle(RosePine.text)
                            .lineLimit(1)
                        HStack(spacing: 6) {
                            Text(node.id.uppercased())
                                .font(.system(size: 10, weight: .semibold, design: .monospaced))
                                .foregroundStyle(RosePine.muted)
                            Text(node.role.uppercased())
                                .font(.system(size: 9.5, weight: .bold, design: .monospaced))
                                .foregroundStyle(roleAccent)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 1.5)
                                .background(roleAccent.opacity(0.18), in: Capsule())
                        }
                    }

                    Spacer()

                    Button(action: onStartLink) {
                        Image(systemName: isLinkingActive ? "arrow.right.circle.fill" : "link")
                            .font(.system(size: 13, weight: .semibold))
                            .foregroundStyle(isLinkingSource ? RosePine.gold : RosePine.foam)
                            .frame(width: 32, height: 32)
                            .background(Color.white.opacity(0.08), in: Circle())
                    }
                    .buttonStyle(.plain)
                    .help(isLinkingActive ? "Connect dependency" : "Link from node")

                    Button {
                        withAnimation(.spring(response: 0.25, dampingFraction: 0.8)) {
                            node.isMinimized = true
                        }
                    } label: {
                        Image(systemName: "circle.inset.filled")
                            .font(.system(size: 13, weight: .medium))
                            .foregroundStyle(RosePine.subtle)
                            .frame(width: 32, height: 32)
                            .background(Color.white.opacity(0.08), in: Circle())
                    }
                    .buttonStyle(.plain)
                    .help("Minimize to circle")

                    Button(action: onDelete) {
                        Image(systemName: "xmark")
                            .font(.system(size: 13, weight: .bold))
                            .foregroundStyle(RosePine.love)
                            .frame(width: 34, height: 34)
                            .background(RosePine.love.opacity(0.16), in: Circle())
                            .overlay(Circle().stroke(RosePine.love.opacity(0.35), lineWidth: 1))
                    }
                    .buttonStyle(.plain)
                    .help("Remove Node")
                }

                // 1. Agent Selector
                VStack(alignment: .leading, spacing: 6) {
                    Text("PROVIDER / AGENT")
                        .font(.system(size: 10, weight: .semibold, design: .monospaced))
                        .foregroundStyle(RosePine.muted)
                    HStack(spacing: 6) {
                        ForEach(["gemini", "claude", "codex", "codex2", "codex3"], id: \.self) { aid in
                            let active = node.agent == aid
                            Button {
                                node.agent = aid
                                let models = store.modelsForAgent(aid)
                                if let firstModel = models.first {
                                    node.model = firstModel.id
                                    if let firstEffort = firstModel.efforts.first {
                                        node.thinking = firstEffort
                                    }
                                }
                                store.syncNodesToBridge()
                            } label: {
                                Text(store.agentLabel(aid))
                                    .font(.system(size: 11.5, weight: .semibold))
                                    .foregroundStyle(active ? RosePine.base : RosePine.text)
                                    .lineLimit(1)
                                    .frame(maxWidth: .infinity)
                                    .padding(.vertical, 8)
                                    .background(
                                        active ? RosePine.agentColor(aid) : Color.white.opacity(0.08),
                                        in: RoundedRectangle(cornerRadius: 9, style: .continuous)
                                    )
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }

                // 2. Role & Permissions side-by-side in a balanced 2-column grid
                HStack(spacing: 12) {
                    VStack(alignment: .leading, spacing: 6) {
                        Text("ROLE")
                            .font(.system(size: 10, weight: .semibold, design: .monospaced))
                            .foregroundStyle(RosePine.muted)
                        HStack(spacing: 6) {
                            roleSegment("Thinker", active: node.role == "Thinker", accent: RoleAccent.thinker) {
                                store.setNodeRole(node.id, role: "Thinker")
                            }
                            roleSegment("Worker", active: node.role == "Worker", accent: RoleAccent.worker) {
                                store.setNodeRole(node.id, role: "Worker")
                            }
                        }
                    }
                    .frame(maxWidth: .infinity)

                    VStack(alignment: .leading, spacing: 6) {
                        Text("PERMISSIONS")
                            .font(.system(size: 10, weight: .semibold, design: .monospaced))
                            .foregroundStyle(RosePine.muted)
                        HStack(spacing: 4) {
                            permissionSegment("RO", active: !node.write, accent: RosePine.foam) {
                                node.write = false
                                store.syncNodesToBridge()
                            }
                            permissionSegment("RW", active: node.write, accent: RosePine.love) {
                                node.write = true
                                store.syncNodesToBridge()
                            }
                        }
                        .padding(3)
                        .background(Color.white.opacity(0.07), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 10, style: .continuous)
                                .stroke(Color.white.opacity(0.12), lineWidth: 1)
                        )
                    }
                    .frame(width: 124)
                }

                // 3. Model Selector
                let agentModels = store.modelsForAgent(node.agent)
                VStack(alignment: .leading, spacing: 6) {
                    Text("MODEL")
                        .font(.system(size: 10, weight: .semibold, design: .monospaced))
                        .foregroundStyle(RosePine.muted)
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 6) {
                            ForEach(agentModels) { m in
                                let active = node.model == m.id
                                Button {
                                    node.model = m.id
                                    let validEfforts = store.effortsFor(agentId: node.agent, modelId: m.id)
                                    if !validEfforts.contains(node.thinking), let first = validEfforts.first {
                                        node.thinking = first
                                    }
                                    store.syncNodesToBridge()
                                } label: {
                                    Text(m.short)
                                        .font(.system(size: 11.5, weight: .semibold))
                                        .foregroundStyle(active ? RosePine.base : RosePine.text)
                                        .padding(.horizontal, 12)
                                        .padding(.vertical, 7)
                                        .background(
                                            active ? RosePine.foam : Color.white.opacity(0.08),
                                            in: Capsule()
                                        )
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }
                }

                // 4. Thinking / Effort Level
                let officialEfforts = store.effortsFor(agentId: node.agent, modelId: node.model)
                VStack(alignment: .leading, spacing: 6) {
                    Text("EFFORT / THINKING")
                        .font(.system(size: 10, weight: .semibold, design: .monospaced))
                        .foregroundStyle(RosePine.muted)
                    HStack(spacing: 6) {
                        ForEach(officialEfforts, id: \.self) { level in
                            let active = node.thinking == level
                            Button {
                                node.thinking = level
                                store.syncNodesToBridge()
                            } label: {
                                Text(level.capitalized)
                                    .font(.system(size: 11.5, weight: .semibold))
                                    .foregroundStyle(active ? RosePine.base : RosePine.subtle)
                                    .frame(maxWidth: .infinity)
                                    .padding(.vertical, 7)
                                    .background(
                                        active ? RosePine.iris : Color.white.opacity(0.08),
                                        in: RoundedRectangle(cornerRadius: 8, style: .continuous)
                                    )
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }

                // 5. Task / System Prompt
                VStack(alignment: .leading, spacing: 6) {
                    Text("TASK / SYSTEM INSTRUCTIONS")
                        .font(.system(size: 10, weight: .semibold, design: .monospaced))
                        .foregroundStyle(RosePine.muted)
                    TextField("Optional task or system instructions...", text: $node.prompt, axis: .vertical)
                        .textFieldStyle(.plain)
                        .font(.system(size: 12))
                        .foregroundStyle(RosePine.text)
                        .lineLimit(2...4)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 8)
                        .background(Color.white.opacity(0.06), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                        .overlay(
                            RoundedRectangle(cornerRadius: 10, style: .continuous)
                                .stroke(Color.white.opacity(0.10), lineWidth: 1)
                        )
                }

                // Footer: dependencies + Add Note button
                HStack {
                    if !node.dependsOn.isEmpty {
                        Text("← \(node.dependsOn.joined(separator: ", "))")
                            .font(.caption.monospaced())
                            .foregroundStyle(RosePine.iris)
                            .lineLimit(1)
                    } else {
                        Text("\(node.notes.count) extra note\(node.notes.count == 1 ? "" : "s")")
                            .font(.caption)
                            .foregroundStyle(RosePine.muted)
                    }
                    Spacer()
                    Button {
                        withAnimation(.easeOut(duration: 0.15)) {
                            node.notes.append(NodeNote(text: ""))
                        }
                    } label: {
                        Label("Add Note", systemImage: "plus")
                            .font(.system(size: 11.5, weight: .semibold))
                            .foregroundStyle(RosePine.foam)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 6)
                            .background(RosePine.foam.opacity(0.16), in: Capsule())
                            .overlay(Capsule().stroke(RosePine.foam.opacity(0.45), lineWidth: 1))
                    }
                    .buttonStyle(.plain)
                    .help("Add extra instruction note")
                }
            }
            .padding(18)
            .frame(width: 340)
            .glassCard(
                cornerRadius: 22,
                tint: isLinkingSource ? RosePine.gold.opacity(0.22) : RosePine.surface.opacity(0.56)
            )
            .overlay(
                RoundedRectangle(cornerRadius: 22, style: .continuous)
                    .stroke(
                        isLinkingSource ? RosePine.gold : roleAccent.opacity(0.75),
                        lineWidth: isLinkingSource ? 2.2 : 1.6
                    )
            )
            .shadow(color: roleAccent.opacity(0.22), radius: 18, y: 8)

            // Attached extra instruction notes below the panel
            if !node.notes.isEmpty {
                VStack(spacing: 6) {
                    ForEach($node.notes) { $note in
                        HStack(alignment: .top, spacing: 8) {
                            Image(systemName: "note.text")
                                .font(.caption)
                                .foregroundStyle(RosePine.gold)
                                .padding(.top, 4)
                            TextField("Extra instruction...", text: $note.text, axis: .vertical)
                                .textFieldStyle(.plain)
                                .font(.caption)
                                .foregroundStyle(RosePine.text)
                                .lineLimit(1...3)
                            Button {
                                node.notes.removeAll { $0.id == note.id }
                            } label: {
                                Image(systemName: "xmark")
                                    .font(.system(size: 10, weight: .semibold))
                                    .foregroundStyle(RosePine.muted)
                                    .frame(width: 24, height: 24)
                            }
                            .buttonStyle(.plain)
                        }
                        .padding(.horizontal, 12)
                        .padding(.vertical, 8)
                        .frame(width: 340)
                        .glassCard(cornerRadius: 12, tint: RosePine.gold.opacity(0.1))
                    }
                }
            }
        }
    }

    private func roleSegment(_ title: String, active: Bool, accent: Color, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 11.5, weight: .semibold))
                .foregroundStyle(active ? RosePine.base : RosePine.subtle)
                .frame(maxWidth: .infinity)
                .padding(.vertical, 8)
                .background(
                    active ? accent : Color.white.opacity(0.08),
                    in: RoundedRectangle(cornerRadius: 9, style: .continuous)
                )
        }
        .buttonStyle(.plain)
    }

    private func permissionSegment(_ title: String, active: Bool, accent: Color, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.system(size: 12, weight: .bold, design: .monospaced))
                .foregroundStyle(active ? RosePine.base : RosePine.subtle)
                .frame(maxWidth: .infinity)
                .padding(.vertical, 6)
                .background(
                    active ? accent : Color.clear,
                    in: RoundedRectangle(cornerRadius: 7, style: .continuous)
                )
        }
        .buttonStyle(.plain)
    }
}
