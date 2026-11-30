import SwiftUI

struct WezTermHubView: View {
    @Bindable var store: CockpitStore
    @State private var panes: [WezTermPane] = []
    @State private var selectedPaneId: Int?
    @State private var quickPrompt = ""
    @State private var isRefreshing = false

    private var isWezTermConnected: Bool { !panes.isEmpty }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 24) {
                // Header + live WezTerm status
                HStack(alignment: .center) {
                    VStack(alignment: .leading, spacing: 4) {
                        HStack(spacing: 10) {
                            Image(systemName: "terminal.fill")
                                .font(.title2)
                                .foregroundStyle(RosePine.text)
                            Text("code772 × WezTerm")
                                .font(.title2.weight(.semibold))
                                .foregroundStyle(RosePine.text)
                            HStack(spacing: 5) {
                                Circle()
                                    .fill(isWezTermConnected ? RosePine.foam : RosePine.love)
                                    .frame(width: 8, height: 8)
                                Text(isWezTermConnected ? "Connected (\(panes.count) panes)" : "WezTerm Idle")
                                    .font(.caption.monospaced())
                                    .foregroundStyle(isWezTermConnected ? RosePine.foam : RosePine.subtle)
                            }
                            .padding(.horizontal, 10)
                            .padding(.vertical, 4)
                            .background(RosePine.overlay, in: Capsule())
                        }
                        Text(store.cwd)
                            .font(.caption.monospaced())
                            .foregroundStyle(RosePine.subtle)
                    }
                    Spacer()
                    Button {
                        refreshPanes()
                    } label: {
                        Label("Refresh", systemImage: "arrow.clockwise")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(RosePine.text)
                            .padding(.horizontal, 12)
                            .padding(.vertical, 7)
                            .glassCard(cornerRadius: 14, tint: RosePine.surface.opacity(0.8))
                    }
                    .buttonStyle(.plain)
                }

                // Primary launch actions
                HStack(spacing: 12) {
                    Button {
                        store.openInWezTerm()
                        scheduleRefresh()
                    } label: {
                        Label(
                            store.boardNodes.isEmpty
                                ? "Launch agy in WezTerm"
                                : "Launch \(store.boardNodes.count) Nodes in WezTerm",
                            systemImage: "play.fill"
                        )
                        .font(.callout.weight(.semibold))
                        .foregroundStyle(RosePine.base)
                        .padding(.horizontal, 18)
                        .padding(.vertical, 11)
                        .background(RosePine.text, in: Capsule())
                    }
                    .buttonStyle(.plain)

                    Button {
                        if let err = WezTermLauncher.launchDefaultCockpit(cwd: store.cwd) {
                            store.lastError = err
                        }
                        scheduleRefresh()
                    } label: {
                        Label("Launch agy + claude + codex 1/2/3", systemImage: "rectangle.split.3x1.fill")
                            .font(.callout.weight(.semibold))
                            .foregroundStyle(RosePine.text)
                            .padding(.horizontal, 16)
                            .padding(.vertical, 11)
                            .glassCard(cornerRadius: 20, tint: RosePine.surface.opacity(0.85))
                    }
                    .buttonStyle(.plain)

                    Button {
                        store.activeView = .orchestration
                    } label: {
                        Label("Configure Nodes", systemImage: "point.3.connected.trianglepath.dotted")
                            .font(.callout.weight(.medium))
                            .foregroundStyle(RosePine.subtle)
                            .padding(.horizontal, 14)
                            .padding(.vertical, 11)
                            .glassCard(cornerRadius: 20, tint: RosePine.surface.opacity(0.6))
                    }
                    .buttonStyle(.plain)
                }

                // Prebuilt Agent Setups
                if !store.agentPresets.isEmpty {
                    VStack(alignment: .leading, spacing: 10) {
                        Text("PREBUILT SETUPS (CLICK TO LAUNCH IN WEZTERM)")
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(RosePine.muted)
                        HStack(spacing: 10) {
                            ForEach(store.agentPresets) { preset in
                                Button {
                                    store.openPresetInWezTerm(preset)
                                    scheduleRefresh()
                                } label: {
                                    HStack(spacing: 8) {
                                        Image(systemName: "terminal.fill")
                                            .font(.caption)
                                            .foregroundStyle(RosePine.foam)
                                        Text(preset.name)
                                            .font(.callout.weight(.semibold))
                                            .foregroundStyle(RosePine.text)
                                        Text("\(preset.nodes.count) nodes")
                                            .font(.caption2.monospaced())
                                            .foregroundStyle(RosePine.subtle)
                                    }
                                    .padding(.horizontal, 14)
                                    .padding(.vertical, 9)
                                    .glassCard(cornerRadius: 14, tint: RosePine.surface.opacity(0.8))
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }
                }

                // Send prompt directly to active WezTerm pane
                VStack(alignment: .leading, spacing: 10) {
                    Text("SEND TO WEZTERM")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(RosePine.muted)
                    HStack(spacing: 10) {
                        TextField("Send prompt or command straight to WezTerm...", text: $quickPrompt)
                            .textFieldStyle(.plain)
                            .font(.system(size: 15))
                            .foregroundStyle(RosePine.text)
                            .onSubmit { sendToWezTerm() }

                        Button {
                            sendToWezTerm()
                        } label: {
                            Image(systemName: "arrow.up")
                                .font(.system(size: 14, weight: .bold))
                                .foregroundStyle(RosePine.base)
                                .frame(width: 32, height: 32)
                                .background(
                                    quickPrompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                                        ? RosePine.muted
                                        : RosePine.text,
                                    in: Circle()
                                )
                        }
                        .buttonStyle(.plain)
                        .disabled(quickPrompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    }
                    .padding(.horizontal, 16)
                    .padding(.vertical, 10)
                    .glassCard(cornerRadius: 22, tint: RosePine.surface.opacity(0.85))
                }

                // Previous Sessions (1-click open in WezTerm)
                if !store.sessions.isEmpty {
                    VStack(alignment: .leading, spacing: 10) {
                        Text("PREVIOUS SESSIONS (CLICK TO OPEN IN WEZTERM)")
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(RosePine.muted)
                        VStack(spacing: 8) {
                            ForEach(store.sessions.prefix(8)) { session in
                                Button {
                                    if let err = WezTermLauncher.launchSession(cwd: store.cwd, session: session) {
                                        store.lastError = err
                                    }
                                    scheduleRefresh()
                                } label: {
                                    HStack(spacing: 12) {
                                        AgentLogo(agentId: session.thinker, size: 18)
                                        VStack(alignment: .leading, spacing: 2) {
                                            Text(session.title)
                                                .font(.callout.weight(.semibold))
                                                .foregroundStyle(RosePine.text)
                                                .lineLimit(1)
                                            Text("\(store.agentLabel(session.thinker)) · \(session.turns) turns")
                                                .font(.caption2.monospaced())
                                                .foregroundStyle(RosePine.subtle)
                                        }
                                        Spacer()
                                        Label("Open in WezTerm", systemImage: "terminal.fill")
                                            .font(.caption.weight(.semibold))
                                            .foregroundStyle(RosePine.foam)
                                    }
                                    .padding(12)
                                    .glassCard(cornerRadius: 12, tint: RosePine.surface.opacity(0.75))
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }
                }

                // Live WezTerm Panes
                VStack(alignment: .leading, spacing: 10) {
                    Text("LIVE WEZTERM PANES")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(RosePine.muted)

                    if panes.isEmpty {
                        Text("No active WezTerm panes detected. Click Launch above to start WezTerm.")
                            .font(.callout)
                            .foregroundStyle(RosePine.muted)
                            .padding(16)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .glassCard(cornerRadius: 14, tint: RosePine.surface.opacity(0.6))
                    } else {
                        VStack(spacing: 8) {
                            ForEach(panes) { pane in
                                let isSelected = selectedPaneId == pane.paneId
                                Button {
                                    selectedPaneId = pane.paneId
                                    WezTermLauncher.focusPane(pane.paneId)
                                } label: {
                                    HStack(spacing: 12) {
                                        Circle()
                                            .fill(pane.isActive ? RosePine.foam : RosePine.muted)
                                            .frame(width: 8, height: 8)
                                        VStack(alignment: .leading, spacing: 2) {
                                            Text(pane.title)
                                                .font(.callout.weight(.semibold))
                                                .foregroundStyle(RosePine.text)
                                                .lineLimit(1)
                                            if !pane.cwd.isEmpty {
                                                Text(pane.cwd)
                                                    .font(.caption2.monospaced())
                                                    .foregroundStyle(RosePine.subtle)
                                                    .lineLimit(1)
                                            }
                                        }
                                        Spacer()
                                        Text("pane #\(pane.paneId)")
                                            .font(.caption2.monospaced())
                                            .foregroundStyle(RosePine.muted)
                                        Image(systemName: "arrow.up.right.square")
                                            .font(.caption)
                                            .foregroundStyle(RosePine.subtle)
                                    }
                                    .padding(12)
                                    .glassCard(
                                        cornerRadius: 12,
                                        tint: isSelected ? RosePine.overlay : RosePine.surface.opacity(0.75)
                                    )
                                }
                                .buttonStyle(.plain)
                            }
                        }
                    }
                }
            }
            .frame(maxWidth: 820)
            .padding(.horizontal, 36)
            .padding(.top, 44)
            .padding(.bottom, 40)
            .padding(.trailing, 54)
            .frame(maxWidth: .infinity)
        }
        .onAppear { refreshPanes() }
    }

    private func sendToWezTerm() {
        let trimmed = quickPrompt.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        let target = selectedPaneId ?? panes.first(where: \.isActive)?.paneId ?? panes.first?.paneId
        if let err = WezTermLauncher.sendText(trimmed, paneId: target) {
            store.lastError = err
        } else {
            quickPrompt = ""
        }
    }

    private func refreshPanes() {
        guard !isRefreshing else { return }
        isRefreshing = true
        DispatchQueue.global(qos: .userInitiated).async {
            let found = WezTermLauncher.listPanes()
            DispatchQueue.main.async {
                panes = found
                if selectedPaneId == nil {
                    selectedPaneId = found.first(where: \.isActive)?.paneId ?? found.first?.paneId
                }
                isRefreshing = false
            }
        }
    }

    private func scheduleRefresh() {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.9) {
            refreshPanes()
        }
    }
}
