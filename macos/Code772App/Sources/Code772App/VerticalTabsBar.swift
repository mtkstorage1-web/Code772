import SwiftUI

struct VerticalTabsBar: View {
    @Bindable var store: CockpitStore
    @State private var hoveredTabId: String?

    var body: some View {
        HStack(spacing: 8) {
            Text("SESSIONS")
                .font(.system(size: 10, weight: .semibold, design: .monospaced))
                .foregroundStyle(RosePine.muted)
                .tracking(0.8)
                .padding(.leading, 14)

            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    ForEach(store.tabs) { tab in
                        tabPill(tab)
                    }
                }
                .padding(.vertical, 6)
            }

            Button {
                withAnimation(.spring(response: 0.22, dampingFraction: 0.85)) {
                    store.newSession()
                }
            } label: {
                HStack(spacing: 5) {
                    Image(systemName: "plus")
                        .font(.system(size: 12, weight: .semibold))
                    Text("New Tab")
                        .font(.system(size: 12, weight: .medium))
                }
                .foregroundStyle(RosePine.text)
                .padding(.horizontal, 12)
                .padding(.vertical, 6)
                .background(Color.white.opacity(0.08), in: Capsule())
                .overlay(Capsule().stroke(Color.white.opacity(0.14), lineWidth: 1))
            }
            .buttonStyle(.plain)
            .padding(.trailing, 14)
            .help("New Session Tab (⌘T)")
            .keyboardShortcut("t", modifiers: .command)
        }
        .frame(height: 44)
        .frame(maxWidth: .infinity)
        .background(
            ZStack {
                Rectangle().fill(.ultraThinMaterial)
                Rectangle().fill(RosePine.surface.opacity(0.72))
            }
        )
        .overlay(alignment: .top) {
            Rectangle()
                .fill(Color.white.opacity(0.10))
                .frame(height: 1)
        }
    }

    private func tabPill(_ tab: SessionTab) -> some View {
        let isActive = tab.id == store.activeTabId
        let isRunning = store.isTabRunning(tab.id)
        let isHovered = hoveredTabId == tab.id
        let accent = RosePine.agentColor(tab.thinker)

        return HStack(spacing: 7) {
            AgentLogo(agentId: tab.thinker, size: 14)
                .frame(width: 20, height: 20)
                .background(Circle().fill(accent.opacity(isActive ? 0.22 : 0.10)))

            Text(tab.title.isEmpty ? SessionTab.untitled : tab.title)
                .font(.system(size: 12, weight: isActive ? .semibold : .regular))
                .foregroundStyle(isActive ? RosePine.text : RosePine.subtle)
                .lineLimit(1)
                .frame(maxWidth: 160, alignment: .leading)

            if isRunning {
                PulsingDot(color: RosePine.gold, size: 5)
            }

            if isHovered || (isActive && store.tabs.count > 1) {
                Button {
                    withAnimation(.easeOut(duration: 0.16)) {
                        store.closeTab(tab.id)
                    }
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 9, weight: .bold))
                        .foregroundStyle(RosePine.muted)
                        .frame(width: 16, height: 16)
                }
                .buttonStyle(.plain)
                .help("Close Tab")
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 5)
        .background(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .fill(isActive ? Color.white.opacity(0.10) : (isHovered ? Color.white.opacity(0.05) : Color.clear))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .stroke(isActive ? Color.white.opacity(0.22) : Color.white.opacity(0.06), lineWidth: 1)
        )
        .contentShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
        .onTapGesture {
            store.switchToTab(tab.id)
        }
        .onHover { inside in
            hoveredTabId = inside ? tab.id : (hoveredTabId == tab.id ? nil : hoveredTabId)
        }
    }
}
