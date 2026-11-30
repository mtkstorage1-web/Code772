import AppKit
import Foundation
import SwiftUI

struct PluginLinkItem: Identifiable, Codable, Equatable {
    var id: String = UUID().uuidString
    var name: String
    var value: String
    var enabled: Bool = true
    var installStatus: String = "installed" // "installing" | "installed" | "failed"
    var localPath: String = ""
}

enum PluginLinkStorage {
    static var fileURL: URL {
        URL(fileURLWithPath: NSHomeDirectory())
            .appendingPathComponent(".config/code772/plugins_links.json")
    }

    static var pluginsDir: URL {
        URL(fileURLWithPath: NSHomeDirectory())
            .appendingPathComponent(".local/share/code772/plugins")
    }

    static var skillsDir: URL {
        URL(fileURLWithPath: NSHomeDirectory())
            .appendingPathComponent(".agents/skills")
    }

    static func load() -> [PluginLinkItem] {
        var items: [PluginLinkItem] = []
        if let data = try? Data(contentsOf: fileURL),
           let decoded = try? JSONDecoder().decode([PluginLinkItem].self, from: data) {
            items = decoded
        }

        // Also discover any plugins/skills installed on disk (e.g. via Main Chat)
        let fm = FileManager.default
        let existingNames = Set(items.map { $0.name.lowercased() })
        var seen = existingNames

        for dir in [pluginsDir, skillsDir] {
            guard let entries = try? fm.contentsOfDirectory(
                at: dir,
                includingPropertiesForKeys: nil,
                options: [.skipsHiddenFiles]
            ) else { continue }

            for entry in entries {
                let name = entry.lastPathComponent
                if seen.contains(name.lowercased()) { continue }
                seen.insert(name.lowercased())
                items.append(PluginLinkItem(
                    id: "disk-\(dir.lastPathComponent)-\(name)",
                    name: name,
                    value: entry.path.replacingOccurrences(of: NSHomeDirectory(), with: "~"),
                    enabled: true,
                    installStatus: "installed",
                    localPath: entry.path
                ))
            }
        }
        return items
    }

    static func save(_ items: [PluginLinkItem]) {
        let dir = fileURL.deletingLastPathComponent()
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        if let data = try? JSONEncoder().encode(items) {
            try? data.write(to: fileURL, options: .atomic)
        }
    }
}

struct PluginsLinksView: View {
    @Bindable var store: CockpitStore
    @State private var quickRepoURL: String = ""

    private let columns = [GridItem(.adaptive(minimum: 280), spacing: 16)]

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                headerBar
                quickInstallBar

                if store.pluginLinks.isEmpty {
                    emptyState
                } else {
                    LazyVGrid(columns: columns, spacing: 16) {
                        ForEach(store.pluginLinks) { item in
                            pluginCard(item)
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
        .onAppear {
            store.reloadPlugins()
        }
    }

    private var headerBar: some View {
        HStack {
            VStack(alignment: .leading, spacing: 4) {
                Text("Plugins")
                    .font(.title2.weight(.semibold))
                    .foregroundStyle(RosePine.text)
                Text("Installed plugins & skills · toggle on/off or remove")
                    .font(.callout)
                    .foregroundStyle(RosePine.subtle)
            }
            Spacer()
            Button {
                store.reloadPlugins()
            } label: {
                Image(systemName: "arrow.clockwise")
                    .font(.system(size: 13, weight: .semibold))
                    .foregroundStyle(RosePine.text)
                    .frame(width: 34, height: 34)
                    .glassCard(cornerRadius: 12, tint: RosePine.surface.opacity(0.45))
            }
            .buttonStyle(.plain)
            .help("Refresh installed plugins")
        }
    }

    private var quickInstallBar: some View {
        HStack(spacing: 10) {
            Image(systemName: "arrow.down.circle.fill")
                .font(.system(size: 16))
                .foregroundStyle(RosePine.foam)

            TextField("Paste GitHub repo URL to install...", text: $quickRepoURL)
                .textFieldStyle(.plain)
                .font(.system(size: 14))
                .foregroundStyle(RosePine.text)
                .onSubmit { triggerQuickInstall() }

            Button {
                triggerQuickInstall()
            } label: {
                Text("Install")
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(RosePine.base)
                    .padding(.horizontal, 16)
                    .padding(.vertical, 7)
                    .background(
                        quickRepoURL.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                            ? RosePine.muted.opacity(0.45)
                            : RosePine.foam,
                        in: Capsule()
                    )
            }
            .buttonStyle(.plain)
            .disabled(quickRepoURL.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 11)
        .glassCard(cornerRadius: 14, tint: RosePine.surface.opacity(0.45))
    }

    private func triggerQuickInstall() {
        let raw = quickRepoURL.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.isEmpty else { return }
        store.installRepoPlugin(url: raw)
        quickRepoURL = ""
    }

    private func pluginCard(_ item: PluginLinkItem) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 10) {
                Image(systemName: "puzzlepiece.extension.fill")
                    .font(.system(size: 15, weight: .semibold))
                    .foregroundStyle(item.enabled ? RosePine.iris : RosePine.muted)
                    .frame(width: 34, height: 34)
                    .background(
                        (item.enabled ? RosePine.iris : RosePine.muted).opacity(0.16),
                        in: RoundedRectangle(cornerRadius: 10, style: .continuous)
                    )

                VStack(alignment: .leading, spacing: 3) {
                    Text(item.name)
                        .font(.system(size: 14.5, weight: .semibold))
                        .foregroundStyle(RosePine.text)
                        .lineLimit(1)

                    if item.installStatus == "installing" {
                        HStack(spacing: 4) {
                            ProgressView().controlSize(.mini)
                            Text("Installing…")
                                .font(.system(size: 10, weight: .semibold))
                                .foregroundStyle(RosePine.gold)
                        }
                    } else if item.installStatus == "failed" {
                        Text("Failed")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(RosePine.love)
                    } else {
                        Text(item.enabled ? "Active" : "Disabled")
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(item.enabled ? RosePine.foam : RosePine.muted)
                    }
                }

                Spacer()

                Toggle("", isOn: Binding(
                    get: { item.enabled },
                    set: { val in
                        var copy = item
                        copy.enabled = val
                        store.upsertPluginLink(copy)
                    }
                ))
                .toggleStyle(.switch)
                .labelsHidden()
                .controlSize(.mini)
            }

            HStack(spacing: 8) {
                Text(item.value)
                    .font(.system(size: 11, design: .monospaced))
                    .foregroundStyle(RosePine.muted)
                    .lineLimit(1)
                    .truncationMode(.middle)

                Spacer()

                Button {
                    store.deletePluginLink(item.id)
                } label: {
                    Image(systemName: "trash")
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(RosePine.love)
                        .frame(width: 28, height: 28)
                        .background(RosePine.love.opacity(0.14), in: Circle())
                }
                .buttonStyle(.plain)
                .help("Remove plugin")
            }
        }
        .padding(16)
        .glassCard(cornerRadius: 14, tint: RosePine.surface.opacity(item.enabled ? 0.44 : 0.24))
        .overlay(
            RoundedRectangle(cornerRadius: 14, style: .continuous)
                .stroke(item.enabled ? RosePine.iris.opacity(0.32) : Color.white.opacity(0.08), lineWidth: 1)
        )
        .opacity(item.enabled ? 1.0 : 0.65)
    }

    private var emptyState: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("No plugins installed")
                .font(.headline)
                .foregroundStyle(RosePine.text)
            Text("Paste a GitHub repo link above (or ask an agent in Chat to install one) and it will appear here.")
                .font(.callout)
                .foregroundStyle(RosePine.subtle)
        }
        .padding(22)
        .frame(maxWidth: .infinity, alignment: .leading)
        .glassCard(cornerRadius: 14)
    }
}
