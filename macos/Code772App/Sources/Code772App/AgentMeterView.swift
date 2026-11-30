import Foundation
import SwiftUI

struct QuotaWindow: Equatable {
    let usedPercent: Double?
    let resetsAt: Double?

    var remainingPercent: Double? {
        guard let used = usedPercent else { return nil }
        return max(0, min(100, 100 - used))
    }

    var severityColor: Color {
        guard let used = usedPercent else { return RosePine.muted }
        if used >= 85 { return RosePine.love }
        if used >= 65 { return RosePine.gold }
        return RosePine.foam
    }
}

struct ProviderQuotaSnapshot: Identifiable, Equatable {
    let id: String          // "gemini", "claude", "codex", "codex2"
    let title: String
    let subtitle: String
    let sourcePath: String
    let updatedAt: Double?
    let fiveHour: QuotaWindow
    let sevenDay: QuotaWindow
    let available: Bool

    var peakUsage: Double {
        max(fiveHour.usedPercent ?? 0, sevenDay.usedPercent ?? 0)
    }

    var statusLabel: String {
        guard available else { return "No Data" }
        if peakUsage >= 95 { return "Exhausted" }
        if peakUsage >= 85 { return "Near Limit" }
        if peakUsage >= 65 { return "Elevated" }
        return "Healthy"
    }

    var statusColor: Color {
        guard available else { return RosePine.muted }
        if peakUsage >= 85 { return RosePine.love }
        if peakUsage >= 65 { return RosePine.gold }
        return RosePine.foam
    }
}

enum AgentMeterReader {
    static func loadAll() -> [ProviderQuotaSnapshot] {
        [
            readGemini(),
            readClaude(),
            readCodex(
                id: "codex",
                title: "Codex 1",
                subtitle: "Primary OpenAI Codex account",
                path: "\(NSHomeDirectory())/.cache/agent-widget/codex.json"
            ),
            readCodex(
                id: "codex2",
                title: "Codex 2",
                subtitle: "Spillover OpenAI Codex account",
                path: "\(NSHomeDirectory())/.cache/agent-widget/codex2.json"
            ),
            readCodex(
                id: "codex3",
                title: "Codex 3",
                subtitle: "Business Standard Codex workspace",
                path: "\(NSHomeDirectory())/.cache/agent-widget/codex3.json"
            ),
        ]
    }

    private static func readJSON(at path: String) -> [String: Any]? {
        guard let data = FileManager.default.contents(atPath: path),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return nil
        }
        return obj
    }

    private static func num(_ value: Any?) -> Double? {
        if let d = value as? Double { return d }
        if let i = value as? Int { return Double(i) }
        if let n = value as? NSNumber { return n.doubleValue }
        return nil
    }

    private static func readGemini() -> ProviderQuotaSnapshot {
        let path = "/tmp/agent-widget-agy.json"
        guard let raw = readJSON(at: path) else {
            return ProviderQuotaSnapshot(
                id: "gemini",
                title: "Gemini",
                subtitle: "Antigravity / Neon quota",
                sourcePath: path,
                updatedAt: nil,
                fiveHour: QuotaWindow(usedPercent: nil, resetsAt: nil),
                sevenDay: QuotaWindow(usedPercent: nil, resetsAt: nil),
                available: false
            )
        }
        let d = raw["d"] as? [String: Any] ?? [:]
        let h5 = num(d["gem_h5"]) ?? num(d["h5"])
        let h5Reset = num(d["h5_reset"])
        let d7 = num(d["gem_wk"]) ?? num(d["d7"])
        let d7Reset = num(d["gem_wk_reset"]) ?? num(d["d7_reset"])
        return ProviderQuotaSnapshot(
            id: "gemini",
            title: "Gemini",
            subtitle: "Antigravity / Neon quota",
            sourcePath: path,
            updatedAt: num(raw["t"]),
            fiveHour: QuotaWindow(usedPercent: h5, resetsAt: h5Reset),
            sevenDay: QuotaWindow(usedPercent: d7, resetsAt: d7Reset),
            available: h5 != nil || d7 != nil
        )
    }

    private static func readClaude() -> ProviderQuotaSnapshot {
        let path = "\(NSHomeDirectory())/.claude/statusline-cache.json"
        guard let raw = readJSON(at: path) else {
            return ProviderQuotaSnapshot(
                id: "claude",
                title: "Claude",
                subtitle: "Anthropic Claude Code quota",
                sourcePath: path,
                updatedAt: nil,
                fiveHour: QuotaWindow(usedPercent: nil, resetsAt: nil),
                sevenDay: QuotaWindow(usedPercent: nil, resetsAt: nil),
                available: false
            )
        }
        let limits = raw["rate_limits"] as? [String: Any] ?? [:]
        let five = limits["five_hour"] as? [String: Any] ?? [:]
        let seven = limits["seven_day"] as? [String: Any] ?? [:]
        let h5 = num(five["used_percentage"])
        let h5Reset = num(five["resets_at"])
        let d7 = num(seven["used_percentage"])
        let d7Reset = num(seven["resets_at"])
        return ProviderQuotaSnapshot(
            id: "claude",
            title: "Claude",
            subtitle: "Anthropic Claude Code quota",
            sourcePath: path,
            updatedAt: num(raw["updated_at"]),
            fiveHour: QuotaWindow(usedPercent: h5, resetsAt: h5Reset),
            sevenDay: QuotaWindow(usedPercent: d7, resetsAt: d7Reset),
            available: h5 != nil || d7 != nil
        )
    }

    private static func readCodex(id: String, title: String, subtitle: String, path: String) -> ProviderQuotaSnapshot {
        guard let raw = readJSON(at: path) else {
            return ProviderQuotaSnapshot(
                id: id,
                title: title,
                subtitle: subtitle,
                sourcePath: path,
                updatedAt: nil,
                fiveHour: QuotaWindow(usedPercent: nil, resetsAt: nil),
                sevenDay: QuotaWindow(usedPercent: nil, resetsAt: nil),
                available: false
            )
        }
        let d = raw["d"] as? [String: Any] ?? [:]
        let h5 = num(d["h5"])
        let h5Reset = num(d["h5_reset"])
        let d7 = num(d["d7"])
        let d7Reset = num(d["d7_reset"])
        return ProviderQuotaSnapshot(
            id: id,
            title: title,
            subtitle: subtitle,
            sourcePath: path,
            updatedAt: num(raw["t"]),
            fiveHour: QuotaWindow(usedPercent: h5, resetsAt: h5Reset),
            sevenDay: QuotaWindow(usedPercent: d7, resetsAt: d7Reset),
            available: h5 != nil || d7 != nil
        )
    }
}

struct AgentMeterView: View {
    var store: CockpitStore
    @State private var snapshots: [ProviderQuotaSnapshot] = AgentMeterReader.loadAll()
    @State private var lastRefreshed = Date()
    @State private var now = Date()

    private let columns = [GridItem(.adaptive(minimum: 340), spacing: 18)]

    private var healthyCount: Int {
        snapshots.filter { $0.available && $0.peakUsage < 65 }.count
    }

    private var warningCount: Int {
        snapshots.filter { $0.available && $0.peakUsage >= 85 }.count
    }

    private var highest5h: ProviderQuotaSnapshot? {
        snapshots
            .filter { $0.fiveHour.usedPercent != nil }
            .max(by: { ($0.fiveHour.usedPercent ?? 0) < ($1.fiveHour.usedPercent ?? 0) })
    }

    private var highest7d: ProviderQuotaSnapshot? {
        snapshots
            .filter { $0.sevenDay.usedPercent != nil }
            .max(by: { ($0.sevenDay.usedPercent ?? 0) < ($1.sevenDay.usedPercent ?? 0) })
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                headerBar
                summaryStrip

                LazyVGrid(columns: columns, spacing: 18) {
                    ForEach(snapshots) { snap in
                        providerCard(snap)
                    }
                }
            }
            .padding(.top, 28)
            .padding(.leading, 28)
            .padding(.bottom, 32)
            .padding(.trailing, 84)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .task {
            refresh()
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(10))
                refresh()
            }
        }
    }

    private func refresh() {
        snapshots = AgentMeterReader.loadAll()
        let current = Date()
        lastRefreshed = current
        now = current
    }

    private var headerBar: some View {
        HStack(spacing: 14) {
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 10) {
                    Text("Agent Meter")
                        .font(.title2.weight(.semibold))
                        .foregroundStyle(RosePine.text)
                    Text("LIVE QUOTA")
                        .font(.system(size: 10, weight: .bold, design: .monospaced))
                        .foregroundStyle(RosePine.foam)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(RosePine.foam.opacity(0.16), in: Capsule())
                }
                Text("Expanded 5-hour & 7-day rate-limit usage across Gemini, Claude, and Codex accounts")
                    .font(.callout)
                    .foregroundStyle(RosePine.subtle)
            }

            Spacer()

            HStack(spacing: 10) {
                Text("Updated \(relativeAgo(lastRefreshed.timeIntervalSince1970))")
                    .font(.system(size: 11.5, design: .monospaced))
                    .foregroundStyle(RosePine.muted)

                Button {
                    withAnimation(.easeOut(duration: 0.2)) {
                        refresh()
                    }
                } label: {
                    Label("Refresh", systemImage: "arrow.clockwise")
                        .font(.system(size: 12.5, weight: .semibold))
                        .foregroundStyle(RosePine.text)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 7)
                        .glassCard(cornerRadius: 12, tint: RosePine.surface.opacity(0.45))
                }
                .buttonStyle(.plain)
            }
        }
    }

    private var summaryStrip: some View {
        HStack(spacing: 14) {
            kpiCard(
                title: "HEALTHY",
                value: "\(healthyCount) / \(snapshots.count)",
                subtitle: "Under 65% peak",
                accent: RosePine.foam
            )
            kpiCard(
                title: "NEAR LIMIT",
                value: "\(warningCount)",
                subtitle: "At or above 85%",
                accent: warningCount > 0 ? RosePine.love : RosePine.subtle
            )
            kpiCard(
                title: "PEAK 5H WINDOW",
                value: highest5h.flatMap { s in s.fiveHour.usedPercent.map { "\(Int($0.rounded()))%" } } ?? "—",
                subtitle: highest5h?.title ?? "No data",
                accent: highest5h?.fiveHour.severityColor ?? RosePine.muted
            )
            kpiCard(
                title: "PEAK 7D WINDOW",
                value: highest7d.flatMap { s in s.sevenDay.usedPercent.map { "\(Int($0.rounded()))%" } } ?? "—",
                subtitle: highest7d?.title ?? "No data",
                accent: highest7d?.sevenDay.severityColor ?? RosePine.muted
            )
        }
    }

    private func kpiCard(title: String, value: String, subtitle: String, accent: Color) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title)
                .font(.system(size: 10, weight: .semibold, design: .monospaced))
                .foregroundStyle(RosePine.muted)
            Text(value)
                .font(.system(size: 22, weight: .bold, design: .rounded))
                .foregroundStyle(accent)
            Text(subtitle)
                .font(.system(size: 11.5))
                .foregroundStyle(RosePine.subtle)
                .lineLimit(1)
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .glassCard(cornerRadius: 14, tint: RosePine.surface.opacity(0.40))
    }

    private func providerCard(_ snap: ProviderQuotaSnapshot) -> some View {
        let accent = RosePine.agentColor(snap.id)

        return VStack(alignment: .leading, spacing: 16) {
            // Card Header
            HStack(spacing: 12) {
                AgentLogo(agentId: snap.id, size: 26)
                    .frame(width: 40, height: 40)
                    .background(accent.opacity(0.16), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                    .overlay(
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .stroke(accent.opacity(0.40), lineWidth: 1)
                    )

                VStack(alignment: .leading, spacing: 2) {
                    Text(snap.title)
                        .font(.system(size: 16, weight: .bold, design: .rounded))
                        .foregroundStyle(RosePine.text)
                    Text(snap.subtitle)
                        .font(.system(size: 11.5))
                        .foregroundStyle(RosePine.subtle)
                }

                Spacer()

                VStack(alignment: .trailing, spacing: 4) {
                    Text(snap.statusLabel)
                        .font(.system(size: 10.5, weight: .bold, design: .monospaced))
                        .foregroundStyle(snap.statusColor)
                        .padding(.horizontal, 9)
                        .padding(.vertical, 3.5)
                        .background(snap.statusColor.opacity(0.16), in: Capsule())

                    if let updated = snap.updatedAt {
                        Text(relativeAgo(updated))
                            .font(.system(size: 10, design: .monospaced))
                            .foregroundStyle(RosePine.muted)
                    }
                }
            }

            Divider()
                .overlay(Color.white.opacity(0.08))

            // 5-Hour Rolling Window
            quotaWindowSection(
                label: "5-HOUR ROLLING WINDOW",
                window: snap.fiveHour
            )

            // 7-Day Weekly Window
            quotaWindowSection(
                label: "7-DAY WEEKLY WINDOW",
                window: snap.sevenDay
            )

            Divider()
                .overlay(Color.white.opacity(0.08))

            // Footer: cache source + active indicator
            HStack {
                Text(snap.sourcePath.replacingOccurrences(of: NSHomeDirectory(), with: "~"))
                    .font(.system(size: 10.5, design: .monospaced))
                    .foregroundStyle(RosePine.muted)
                    .lineLimit(1)
                    .truncationMode(.middle)

                Spacer()

                if store.thinker == snap.id {
                    Text("Active Thinker")
                        .font(.system(size: 10.5, weight: .semibold))
                        .foregroundStyle(RoleAccent.thinker)
                        .padding(.horizontal, 8)
                        .padding(.vertical, 3)
                        .background(RoleAccent.thinker.opacity(0.16), in: Capsule())
                }
            }
        }
        .padding(18)
        .glassCard(cornerRadius: 16, tint: RosePine.surface.opacity(0.42))
        .overlay(
            RoundedRectangle(cornerRadius: 16, style: .continuous)
                .stroke(
                    snap.peakUsage >= 85 ? RosePine.love.opacity(0.55) : accent.opacity(0.28),
                    lineWidth: snap.peakUsage >= 85 ? 1.4 : 1
                )
        )
    }

    private func quotaWindowSection(label: String, window: QuotaWindow) -> some View {
        let pct = window.usedPercent
        let clamped = max(0, min(100, pct ?? 0)) / 100.0

        return VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline) {
                Text(label)
                    .font(.system(size: 10, weight: .semibold, design: .monospaced))
                    .foregroundStyle(RosePine.muted)
                Spacer()
                if let used = pct, let rem = window.remainingPercent {
                    HStack(spacing: 6) {
                        Text("\(Int(used.rounded()))% used")
                            .font(.system(size: 14, weight: .bold, design: .rounded))
                            .foregroundStyle(window.severityColor)
                        Text("· \(Int(rem.rounded()))% left")
                            .font(.system(size: 11.5, weight: .medium))
                            .foregroundStyle(RosePine.subtle)
                    }
                } else {
                    Text("N/A")
                        .font(.system(size: 12, weight: .semibold, design: .monospaced))
                        .foregroundStyle(RosePine.muted)
                }
            }

            // Progress bar
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule()
                        .fill(Color.white.opacity(0.08))
                    Capsule()
                        .fill(
                            LinearGradient(
                                colors: [window.severityColor.opacity(0.75), window.severityColor],
                                startPoint: .leading,
                                endPoint: .trailing
                            )
                        )
                        .frame(width: pct == nil ? 0 : max(6, geo.size.width * clamped))
                        .animation(.easeOut(duration: 0.3), value: clamped)
                }
            }
            .frame(height: 9)

            // Reset countdown & exact timestamp
            HStack {
                if let reset = window.resetsAt {
                    Label(resetCountdown(reset), systemImage: "clock")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(RosePine.subtle)
                    Spacer()
                    Text(resetAbsolute(reset))
                        .font(.system(size: 11, design: .monospaced))
                        .foregroundStyle(RosePine.muted)
                } else {
                    Text("No active reset window")
                        .font(.system(size: 11))
                        .foregroundStyle(RosePine.muted)
                }
            }
        }
    }

    private func relativeAgo(_ epoch: Double) -> String {
        let delta = max(0, Int(now.timeIntervalSince1970 - epoch))
        if delta < 5 { return "just now" }
        if delta < 60 { return "\(delta)s ago" }
        if delta < 3600 { return "\(delta / 60)m ago" }
        return "\(delta / 3600)h ago"
    }

    private func resetCountdown(_ epoch: Double) -> String {
        let remaining = Int(epoch - now.timeIntervalSince1970)
        if remaining <= 0 { return "Resetting now" }
        let days = remaining / 86400
        let hours = (remaining % 86400) / 3600
        let mins = (remaining % 3600) / 60
        if days > 0 { return "Resets in \(days)d \(hours)h" }
        if hours > 0 { return "Resets in \(hours)h \(mins)m" }
        return "Resets in \(max(1, mins))m"
    }

    private func resetAbsolute(_ epoch: Double) -> String {
        let date = Date(timeIntervalSince1970: epoch)
        let f = DateFormatter()
        f.dateFormat = "E d MMM · HH:mm"
        return f.string(from: date)
    }
}
