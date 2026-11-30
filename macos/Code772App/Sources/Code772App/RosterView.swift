import SwiftUI

struct RosterView: View {
    var store: CockpitStore

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 24) {
                // Header + Mode selector
                HStack(alignment: .center) {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Agents & Orchestration")
                            .font(.title2.weight(.semibold))
                            .foregroundStyle(RosePine.text)
                        Text("Configure Thinker, Workers, models, effort, and write permissions")
                            .font(.callout)
                            .foregroundStyle(RosePine.subtle)
                    }
                    Spacer()
                    Picker("Mode", selection: Binding(
                        get: { store.mode },
                        set: { store.setMode($0) }
                    )) {
                        Text("Auto").tag("auto")
                        Text("Solo").tag("solo")
                        Text("Loop").tag("loop")
                    }
                    .pickerStyle(.segmented)
                    .labelsHidden()
                    .frame(width: 190)
                }

                // Thinker selector
                VStack(alignment: .leading, spacing: 12) {
                    HStack {
                        Text("THINKER")
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(RosePine.muted)
                        Spacer()
                        Button {
                            store.setThinkerWrite(!store.thinkerWrite)
                        } label: {
                            Text(store.thinkerWrite ? "Thinker: RW" : "Thinker: RO")
                                .font(.caption.monospaced().weight(.semibold))
                                .foregroundStyle(store.thinkerWrite ? RosePine.base : RosePine.subtle)
                                .padding(.horizontal, 12)
                                .padding(.vertical, 5)
                                .background(
                                    store.thinkerWrite ? RosePine.gold : Color.white.opacity(0.08),
                                    in: Capsule()
                                )
                        }
                        .buttonStyle(.plain)
                    }

                    LazyVGrid(columns: [GridItem(.adaptive(minimum: 160), spacing: 12)], spacing: 12) {
                        ForEach(store.agents) { ag in
                            let isSelected = ag.id == store.thinker
                            Button {
                                store.setThinker(ag.id)
                            } label: {
                                HStack(spacing: 10) {
                                    Circle()
                                        .fill(RosePine.agentColor(ag.id))
                                        .frame(width: 9, height: 9)
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(ag.name)
                                            .font(.callout.weight(.semibold))
                                            .foregroundStyle(RosePine.text)
                                        Text(ag.display)
                                            .font(.caption2)
                                            .foregroundStyle(RosePine.subtle)
                                            .lineLimit(1)
                                    }
                                    Spacer()
                                }
                                .padding(12)
                                .glassCard(
                                    cornerRadius: 14,
                                    tint: isSelected ? RosePine.agentColor(ag.id).opacity(0.22) : RosePine.surface.opacity(0.28)
                                )
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }

                // Workers 2x2 glass grid
                VStack(alignment: .leading, spacing: 12) {
                    Text("WORKERS")
                        .font(.caption2.weight(.semibold))
                        .foregroundStyle(RosePine.muted)

                    LazyVGrid(columns: [GridItem(.flexible(), spacing: 14), GridItem(.flexible(), spacing: 14)], spacing: 14) {
                        ForEach(store.agents) { ag in
                            VStack(alignment: .leading, spacing: 10) {
                                HStack(spacing: 8) {
                                    Circle()
                                        .fill(RosePine.agentColor(ag.id))
                                        .frame(width: 9, height: 9)
                                    Text(ag.name)
                                        .font(.headline)
                                        .foregroundStyle(RosePine.text)
                                    Spacer()

                                    Button {
                                        store.setWorker(ag.id, write: !ag.write)
                                    } label: {
                                        Text(ag.write ? "RW" : "RO")
                                            .font(.caption2.monospaced().weight(.bold))
                                            .foregroundStyle(ag.write ? RosePine.base : RosePine.subtle)
                                            .padding(.horizontal, 8)
                                            .padding(.vertical, 3)
                                            .background(
                                                ag.write ? RosePine.love : Color.white.opacity(0.08),
                                                in: Capsule()
                                            )
                                    }
                                    .buttonStyle(.plain)

                                    Toggle("", isOn: Binding(
                                        get: { ag.worker },
                                        set: { store.setWorker(ag.id, enabled: $0) }
                                    ))
                                    .toggleStyle(.switch)
                                    .controlSize(.mini)
                                    .labelsHidden()
                                }

                                if !ag.models.isEmpty {
                                    Picker("Model", selection: Binding(
                                        get: { ag.model },
                                        set: { store.setModel(ag.id, model: $0) }
                                    )) {
                                        ForEach(ag.models) { m in
                                            Text(m.short).tag(m.id)
                                        }
                                    }
                                    .labelsHidden()
                                    .controlSize(.small)
                                }

                                let efforts = ag.models.first(where: { $0.id == ag.model })?.efforts ?? ["low", "medium", "high"]
                                HStack {
                                    Text("Effort")
                                        .font(.caption)
                                        .foregroundStyle(RosePine.muted)
                                    Spacer()
                                    Picker("Effort", selection: Binding(
                                        get: { ag.effort },
                                        set: { store.setEffort(ag.id, effort: $0) }
                                    )) {
                                        ForEach(efforts, id: \.self) { level in
                                            Text(level).tag(level)
                                        }
                                    }
                                    .labelsHidden()
                                    .controlSize(.small)
                                    .frame(width: 100)
                                }
                            }
                            .padding(14)
                            .glassCard(cornerRadius: 16)
                        }
                    }
                }

                if !store.activeTasks.isEmpty {
                    VStack(alignment: .leading, spacing: 10) {
                        Text("ACTIVE TASKS")
                            .font(.caption2.weight(.semibold))
                            .foregroundStyle(RosePine.muted)
                        ForEach(store.activeTasks) { task in
                            HStack(spacing: 10) {
                                Circle()
                                    .fill(statusColor(task.status))
                                    .frame(width: 8, height: 8)
                                Text("\(task.id) · \(task.agent)")
                                    .font(.callout.monospaced().weight(.semibold))
                                    .foregroundStyle(RosePine.text)
                                Text(task.role)
                                    .font(.caption)
                                    .foregroundStyle(RosePine.subtle)
                                Spacer()
                                Text(task.status)
                                    .font(.caption.monospaced())
                                    .foregroundStyle(statusColor(task.status))
                            }
                            .padding(12)
                            .glassCard(cornerRadius: 12)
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
