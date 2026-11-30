import SwiftUI

struct ContentView: View {
    @Bindable var store: CockpitStore
    @State private var isChatDropTargeted = false

    var body: some View {
        ZStack {
            GlassBackdrop()

            VStack(spacing: 0) {
                // Main workspace area
                ZStack {
                    Group {
                        switch store.activeView {
                        case .chat:
                            VStack(spacing: 0) {
                                ChatView(store: store)
                                ComposerView(store: store)
                                    .padding(.horizontal, 18)
                                    .padding(.bottom, 14)
                            }
                            .overlay(
                                RoundedRectangle(cornerRadius: 18, style: .continuous)
                                    .stroke(isChatDropTargeted ? RosePine.foam.opacity(0.7) : Color.clear, lineWidth: 1.5)
                                    .allowsHitTesting(false)
                            )
                            .onDrop(of: AttachmentIntake.dropTypes, isTargeted: $isChatDropTargeted) { providers in
                                AttachmentIntake.load(providers: providers) { url in
                                    store.addAttachment(url: url)
                                }
                            }
                        case .terminal:
                            WezTermHubView(store: store)
                        case .orchestration:
                            WorkflowBoardView(store: store)
                        case .tasks:
                            TasksView(store: store)
                        case .sessions:
                            SessionsView(store: store)
                        case .meter:
                            AgentMeterView(store: store)
                        case .plugins:
                            PluginsLinksView(store: store)
                        }
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .animation(.easeInOut(duration: 0.2), value: store.activeView)

                    // Subtle floating error pill (top center) only when needed
                    if let err = store.lastError {
                        VStack {
                            HStack(spacing: 10) {
                                Image(systemName: "exclamationmark.triangle.fill")
                                    .foregroundStyle(RosePine.love)
                                Text(err)
                                    .font(.caption)
                                    .foregroundStyle(RosePine.text)
                                    .lineLimit(2)
                                if !store.connected {
                                    Button("Reconnect") { store.restartBridge() }
                                        .buttonStyle(.borderedProminent)
                                        .tint(RosePine.pine)
                                        .controlSize(.mini)
                                }
                                Button {
                                    store.lastError = nil
                                } label: {
                                    Image(systemName: "xmark")
                                        .font(.caption2)
                                        .foregroundStyle(RosePine.subtle)
                                }
                                .buttonStyle(.plain)
                            }
                            .padding(.horizontal, 14)
                            .padding(.vertical, 8)
                            .glassCard(cornerRadius: 20, tint: RosePine.love.opacity(0.18))
                            .padding(.top, 16)
                            Spacer()
                        }
                    }

                    // Floating right-edge circular glass icon rail
                    HStack {
                        Spacer()
                        rightCircularDock
                            .padding(.trailing, 18)
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)

                // Bottom horizontal session tabs bar
                VerticalTabsBar(store: store)
            }
        }
        .tint(RosePine.iris)
    }

    private var rightCircularDock: some View {
        VStack(spacing: 12) {
            dockButton(
                icon: "bubble.left.and.bubble.right.fill",
                help: "Main Chat",
                active: store.activeView == .chat,
                accent: RosePine.foam
            ) {
                store.activeView = .chat
            }

            dockButton(
                icon: "terminal.fill",
                help: "WezTerm Hub",
                active: store.activeView == .terminal,
                accent: RosePine.pine
            ) {
                store.activeView = .terminal
            }

            dockButton(
                icon: "point.3.connected.trianglepath.dotted",
                help: "Agents & Orchestration Nodes",
                active: store.activeView == .orchestration,
                accent: RosePine.iris
            ) {
                store.activeView = .orchestration
            }

            ZStack(alignment: .topTrailing) {
                dockButton(
                    icon: "waveform.path.ecg",
                    help: "Working AI Tasks",
                    active: store.activeView == .tasks,
                    accent: RosePine.gold
                ) {
                    store.activeView = .tasks
                }
                if store.isRunning || !store.activeTasks.isEmpty {
                    Circle()
                        .fill(store.isRunning ? RosePine.gold : RosePine.foam)
                        .frame(width: 9, height: 9)
                        .offset(x: -2, y: 2)
                }
            }

            dockButton(
                icon: "clock.arrow.circlepath",
                help: "Sessions & Workspace",
                active: store.activeView == .sessions,
                accent: RosePine.rose
            ) {
                store.activeView = .sessions
            }

            dockButton(
                icon: "gauge.with.dots.needle.67percent",
                help: "Agent Meter (Quota & Limits)",
                active: store.activeView == .meter,
                accent: RosePine.foam
            ) {
                store.activeView = .meter
            }

            dockButton(
                icon: "puzzlepiece.extension.fill",
                help: "Plugins & Links (GitHub, Google, MCP)",
                active: store.activeView == .plugins,
                accent: RosePine.iris
            ) {
                store.activeView = .plugins
            }

            Divider()
                .frame(width: 24)
                .overlay(Color.white.opacity(0.14))
                .padding(.vertical, 2)

            dockButton(
                icon: "plus",
                help: "New Session",
                active: false,
                accent: RosePine.foam
            ) {
                store.newSession()
                store.activeView = .chat
            }
        }
    }

    private func dockButton(
        icon: String,
        help: String,
        active: Bool,
        accent: Color,
        action: @escaping () -> Void
    ) -> some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.system(size: 16, weight: .medium))
                .foregroundStyle(active ? accent : RosePine.text.opacity(0.82))
                .glassCircle(active: active, accent: accent)
        }
        .buttonStyle(.plain)
        .help(help)
    }
}
