import AppKit
import SwiftUI

struct SessionsView: View {
    var store: CockpitStore
    @State private var searchQuery = ""
    @State private var modelFilter = "All"
    @State private var hoveredSessionId: String?
    @State private var renamingSession: SessionItem?
    @State private var renameDraft = ""

    private let filterOptions = ["All", "Claude", "Gemini"]
    private let columns = [GridItem(.adaptive(minimum: 260), spacing: 16)]

    private var filteredSessions: [SessionItem] {
        let q = searchQuery.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let filtered = store.sessions.filter { item in
            let matchesFilter: Bool = {
                switch modelFilter {
                case "Claude": return item.thinker.lowercased().contains("claude") || item.thinker.lowercased().contains("opus")
                case "Gemini": return item.thinker.lowercased().contains("gemini") || item.thinker.lowercased().contains("neon")
                default: return true
                }
            }()
            guard matchesFilter else { return false }
            if q.isEmpty { return true }
            return item.title.lowercased().contains(q)
                || item.preview.lowercased().contains(q)
                || item.thinker.lowercased().contains(q)
        }

        return filtered.sorted { a, b in
            let aActive = a.id == store.sessionId
            let bActive = b.id == store.sessionId
            if aActive != bActive { return aActive }

            let aPinned = store.pinnedSessionIds.contains(a.id)
            let bPinned = store.pinnedSessionIds.contains(b.id)
            if aPinned != bPinned { return aPinned }

            return a.updated > b.updated
        }
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                topUtilityBar

                if filteredSessions.isEmpty {
                    emptyState
                } else {
                    LazyVGrid(columns: columns, spacing: 16) {
                        ForEach(filteredSessions) { item in
                            sessionCard(item)
                        }
                    }
                }
            }
            .padding(.top, 28)
            .padding(.leading, 28)
            .padding(.bottom, 32)
            .padding(.trailing, 84)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .sheet(item: $renamingSession) { item in
            VStack(alignment: .leading, spacing: 14) {
                Text("Rename Session")
                    .font(.headline)
                    .foregroundStyle(RosePine.text)
                TextField("Session title", text: $renameDraft)
                    .textFieldStyle(.roundedBorder)
                    .onSubmit { commitRename(item) }
                HStack {
                    Spacer()
                    Button("Cancel") { renamingSession = nil }
                    Button("Save") { commitRename(item) }
                        .buttonStyle(.borderedProminent)
                        .tint(RosePine.iris)
                }
            }
            .padding(20)
            .frame(width: 340)
            .background(RosePine.surface)
        }
    }

    private var topUtilityBar: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 14) {
                titleAndWorkspacePill
                Spacer(minLength: 12)
                searchAndFilterControls
            }

            VStack(alignment: .leading, spacing: 12) {
                titleAndWorkspacePill
                searchAndFilterControls
            }
        }
    }

    private var titleAndWorkspacePill: some View {
        HStack(spacing: 14) {
            Text("Sessions & Workspace")
                .font(.title2.weight(.semibold))
                .foregroundStyle(RosePine.text)
                .lineLimit(1)

            // Compact inline Workspace pill
            HStack(spacing: 8) {
                Image(systemName: "folder.fill")
                    .font(.system(size: 13))
                    .foregroundStyle(RosePine.gold)

                Text(URL(fileURLWithPath: store.cwd).lastPathComponent)
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(RosePine.text)
                    .lineLimit(1)

                Text(store.cwd)
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(RosePine.muted)
                    .lineLimit(1)
                    .truncationMode(.middle)
                    .frame(maxWidth: 180, alignment: .leading)

                Button {
                    pickWorkspace()
                } label: {
                    Text("Change")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundStyle(RosePine.foam)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 4)
                        .background(RosePine.foam.opacity(0.16), in: Capsule())
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 6)
            .glassCard(cornerRadius: 18, tint: RosePine.surface.opacity(0.45))
        }
    }

    private var searchAndFilterControls: some View {
        HStack(spacing: 10) {
            // Search input
            HStack(spacing: 6) {
                Image(systemName: "magnifyingglass")
                    .font(.system(size: 12))
                    .foregroundStyle(RosePine.muted)
                TextField("Filter sessions...", text: $searchQuery)
                    .textFieldStyle(.plain)
                    .font(.system(size: 12.5))
                    .foregroundStyle(RosePine.text)
                if !searchQuery.isEmpty {
                    Button {
                        searchQuery = ""
                    } label: {
                        Image(systemName: "xmark.circle.fill")
                            .font(.system(size: 12))
                            .foregroundStyle(RosePine.muted)
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 7)
            .frame(width: 190)
            .glassCard(cornerRadius: 12, tint: RosePine.surface.opacity(0.42))

            // Model filter tabs
            HStack(spacing: 3) {
                ForEach(filterOptions, id: \.self) { opt in
                    let active = modelFilter == opt
                    Button {
                        modelFilter = opt
                    } label: {
                        Text(opt)
                            .font(.system(size: 11.5, weight: active ? .semibold : .medium))
                            .foregroundStyle(active ? RosePine.base : RosePine.subtle)
                            .padding(.horizontal, 10)
                            .padding(.vertical, 6)
                            .background(
                                active ? RosePine.iris : Color.clear,
                                in: RoundedRectangle(cornerRadius: 8, style: .continuous)
                            )
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(3)
            .glassCard(cornerRadius: 11, tint: RosePine.surface.opacity(0.42))

            // + New Session primary button
            Button {
                store.newSession()
                store.activeView = .chat
            } label: {
                Label("New Session", systemImage: "plus")
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(RosePine.base)
                    .padding(.horizontal, 14)
                    .padding(.vertical, 8)
                    .background(RosePine.foam, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            }
            .buttonStyle(.plain)
        }
    }

    private func sessionCard(_ item: SessionItem) -> some View {
        let isCurrent = item.id == store.sessionId
        let isPinned = store.pinnedSessionIds.contains(item.id)
        let isHovered = hoveredSessionId == item.id
        let accent = RosePine.agentColor(item.thinker)

        return VStack(alignment: .leading, spacing: 10) {
            // Card Header
            HStack(spacing: 6) {
                Circle()
                    .fill(accent)
                    .frame(width: 8, height: 8)

                Text(item.thinker.uppercased())
                    .font(.system(size: 10.5, weight: .bold, design: .monospaced))
                    .foregroundStyle(accent)

                if isPinned {
                    Image(systemName: "pin.fill")
                        .font(.system(size: 9.5))
                        .foregroundStyle(RosePine.gold)
                }

                Spacer()

                if isHovered {
                    HStack(spacing: 4) {
                        cardActionButton(
                            icon: isPinned ? "pin.slash.fill" : "pin",
                            color: RosePine.gold,
                            help: isPinned ? "Unpin Session" : "Pin Session"
                        ) {
                            store.togglePin(item.id)
                        }
                        cardActionButton(
                            icon: "pencil",
                            color: RosePine.foam,
                            help: "Rename Session"
                        ) {
                            renameDraft = item.title
                            renamingSession = item
                        }
                        cardActionButton(
                            icon: "trash",
                            color: RosePine.love,
                            help: "Delete Session"
                        ) {
                            store.deleteSession(item.id)
                        }
                    }
                    .transition(.opacity)
                } else if isCurrent {
                    Text("Active")
                        .font(.system(size: 10, weight: .bold))
                        .foregroundStyle(RosePine.foam)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(RosePine.foam.opacity(0.18), in: Capsule())
                }
            }

            // Card Body
            VStack(alignment: .leading, spacing: 6) {
                Text(item.title.isEmpty ? SessionTab.untitled : item.title)
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(RosePine.text)
                    .lineLimit(3)
                    .multilineTextAlignment(.leading)

                if !item.preview.isEmpty {
                    Text(item.preview)
                        .font(.system(size: 12))
                        .foregroundStyle(RosePine.muted)
                        .lineLimit(1)
                        .truncationMode(.tail)
                }
            }

            Spacer(minLength: 8)

            // Card Footer
            VStack(spacing: 8) {
                Divider()
                    .overlay(Color.white.opacity(0.08))

                HStack {
                    Text("\(item.turns) turn\(item.turns == 1 ? "" : "s")")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(RosePine.subtle)
                    Spacer()
                    if item.updated > 0 {
                        Text(shortTimestamp(item.updated))
                            .font(.system(size: 11, design: .monospaced))
                            .foregroundStyle(RosePine.muted)
                    }
                }
            }
        }
        .padding(16)
        .frame(minHeight: 174, alignment: .topLeading)
        .glassCard(
            cornerRadius: 12,
            tint: isCurrent ? RosePine.iris.opacity(0.22) : RosePine.surface.opacity(0.38)
        )
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .stroke(
                    isCurrent
                        ? accent.opacity(0.65)
                        : (isHovered ? Color.white.opacity(0.24) : Color.white.opacity(0.10)),
                    lineWidth: isCurrent ? 1.4 : 1
                )
        )
        .shadow(
            color: isCurrent ? accent.opacity(0.24) : .black.opacity(0.20),
            radius: isCurrent ? 14 : 8,
            y: 4
        )
        .modifier(HoverLift(enabled: !isCurrent))
        .contentShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        .onTapGesture {
            store.openSession(item.id)
            store.activeView = .chat
        }
        .onHover { hovering in
            withAnimation(.easeOut(duration: 0.14)) {
                hoveredSessionId = hovering ? item.id : (hoveredSessionId == item.id ? nil : hoveredSessionId)
            }
        }
    }

    private func cardActionButton(icon: String, color: Color, help: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: icon)
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(color)
                .frame(width: 24, height: 24)
                .background(color.opacity(0.14), in: Circle())
        }
        .buttonStyle(.plain)
        .help(help)
    }

    private var emptyState: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(store.sessions.isEmpty ? "No saved sessions yet" : "No matching sessions")
                .font(.headline)
                .foregroundStyle(RosePine.text)
            Text(store.sessions.isEmpty
                 ? "Start a conversation or click + New Session to create one."
                 : "Try clearing your search query or switching the model filter.")
                .font(.callout)
                .foregroundStyle(RosePine.subtle)
        }
        .padding(24)
        .frame(maxWidth: .infinity, alignment: .leading)
        .glassCard(cornerRadius: 14)
    }

    private func shortTimestamp(_ epoch: Double) -> String {
        let date = Date(timeIntervalSince1970: epoch)
        let f = DateFormatter()
        f.dateFormat = "d MMM · HH:mm"
        return f.string(from: date)
    }

    private func commitRename(_ item: SessionItem) {
        store.renameSession(item.id, title: renameDraft)
        renamingSession = nil
    }

    private func pickWorkspace() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        panel.directoryURL = URL(fileURLWithPath: store.cwd)
        if panel.runModal() == .OK, let url = panel.url {
            store.setCwd(url.path)
        }
    }
}
