import SwiftUI

enum RosePine {
    // Pure black-dominant monochrome chrome & surfaces
    static let base = Color(hex: "#000000")
    static let surface = Color(hex: "#0a0a0a")
    static let overlay = Color(hex: "#141414")
    static let muted = Color(hex: "#737373")
    static let subtle = Color(hex: "#a3a3a3")
    static let text = Color(hex: "#f5f5f5")
    static let highlightLow = Color(hex: "#111111")
    static let highlightMed = Color(hex: "#262626")
    static let highlightHigh = Color(hex: "#404040")

    // Semantic status & accent colors preserved for readability (limits, errors, warnings, status)
    static let love = Color(hex: "#ef4444")   // red (error / limit)
    static let gold = Color(hex: "#f59e0b")   // amber (warning / running)
    static let rose = Color(hex: "#f472b6")   // rose
    static let pine = Color(hex: "#38bdf8")   // cyan/blue (info)
    static let foam = Color(hex: "#22c55e")   // green (ok / healthy)
    static let iris = Color(hex: "#c4a7e7")   // violet (accent)

    static func agentColor(_ agentId: String) -> Color {
        switch agentId.lowercased() {
        case "gemini", "neon": return Color(hex: "#38bdf8")
        case "claude", "opus": return iris
        case "codex": return gold
        case "codex2": return rose
        case "codex3": return foam
        default: return text
        }
    }
}

struct GlassBackdrop: View {
    var body: some View {
        ZStack {
            LinearGradient(
                colors: [
                    Color(hex: "#000000"),
                    Color(hex: "#060606"),
                    Color(hex: "#0b0b0b")
                ],
                startPoint: .topLeading,
                endPoint: .bottomTrailing
            )

            RadialGradient(
                colors: [Color.white.opacity(0.06), .clear],
                center: UnitPoint(x: 0.2, y: 0.18),
                startRadius: 10,
                endRadius: 480
            )

            RadialGradient(
                colors: [Color.white.opacity(0.045), .clear],
                center: UnitPoint(x: 0.82, y: 0.82),
                startRadius: 10,
                endRadius: 440
            )

            Rectangle()
                .fill(.ultraThinMaterial)
                .opacity(0.45)
        }
        .ignoresSafeArea()
    }
}

extension View {
    func glassCard(cornerRadius: CGFloat = 18, tint: Color = RosePine.surface.opacity(0.82)) -> some View {
        self
            .background(
                ZStack {
                    RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                        .fill(Color.black.opacity(0.75))
                    RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                        .fill(tint)
                }
            )
            .overlay(
                RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                    .stroke(Color.white.opacity(0.14), lineWidth: 1)
            )
            .shadow(color: .black.opacity(0.5), radius: 16, y: 8)
    }

    func glassCircle(active: Bool = false, accent: Color = Color.white) -> some View {
        self
            .frame(width: 44, height: 44)
            .background(
                ZStack {
                    Circle().fill(Color.black.opacity(0.85))
                    Circle().fill(active ? accent.opacity(0.18) : RosePine.surface.opacity(0.75))
                }
            )
            .overlay(
                Circle()
                    .stroke(active ? accent.opacity(0.9) : Color.white.opacity(0.16), lineWidth: active ? 1.5 : 1)
            )
            .shadow(color: active ? accent.opacity(0.22) : .black.opacity(0.45), radius: active ? 10 : 8, y: 4)
    }
}

extension Color {
    init(hex: String) {
        let cleaned = hex.trimmingCharacters(in: CharacterSet.alphanumerics.inverted)
        var int: UInt64 = 0
        Scanner(string: cleaned).scanHexInt64(&int)
        let r, g, b: UInt64
        switch cleaned.count {
        case 6:
            (r, g, b) = ((int >> 16) & 0xFF, (int >> 8) & 0xFF, int & 0xFF)
        default:
            (r, g, b) = (224, 222, 244)
        }
        self.init(
            .sRGB,
            red: Double(r) / 255.0,
            green: Double(g) / 255.0,
            blue: Double(b) / 255.0,
            opacity: 1.0
        )
    }
}

// MARK: - Official Agent Brand Logos (in-memory cached for zero disk I/O)

@MainActor
private enum AgentLogoCache {
    static var images: [String: NSImage] = [:]

    static func image(named resourceName: String) -> NSImage? {
        if let cached = images[resourceName] {
            return cached
        }
        let loaded: NSImage?
        if let url = Bundle.main.url(forResource: resourceName, withExtension: "png") {
            loaded = NSImage(contentsOf: url)
        } else {
            let devPath = "\(NSHomeDirectory())/code772/macos/Code772App/Sources/Code772App/Resources/\(resourceName).png"
            loaded = NSImage(contentsOfFile: devPath)
        }
        if let loaded {
            images[resourceName] = loaded
        }
        return loaded
    }
}

struct AgentLogo: View {
    let agentId: String
    var size: CGFloat = 20

    private var resourceName: String {
        switch agentId.lowercased() {
        case "gemini", "neon": return "logo-gemini"
        case "claude", "opus": return "logo-claude"
        case "codex", "codex2", "codex3": return "logo-openai"
        default: return "logo-openai"
        }
    }

    var body: some View {
        if let nsImage = AgentLogoCache.image(named: resourceName) {
            Image(nsImage: nsImage)
                .resizable()
                .interpolation(.high)
                .aspectRatio(contentMode: .fit)
                .frame(width: size, height: size)
        } else {
            Circle()
                .fill(RosePine.agentColor(agentId))
                .frame(width: size * 0.7, height: size * 0.7)
        }
    }
}

// MARK: - Role accents (Thinker = orange, Worker = blue)

enum RoleAccent {
    static let thinker = Color(hex: "#f5a05a")
    static let worker = Color(hex: "#6aa8f7")

    static func color(_ role: String) -> Color {
        role.lowercased() == "thinker" ? thinker : worker
    }
}

// MARK: - Scroll helpers

/// Frame of a ScrollView's content in the ScrollView's own (viewport) coordinate space.
struct ScrollContentFrameKey: PreferenceKey {
    static let defaultValue: CGRect = .zero
    static func reduce(value: inout CGRect, nextValue: () -> CGRect) {
        value = nextValue()
    }
}

extension View {
    /// Attach to the (non-lazy) root content view inside a ScrollView named `coordinateSpace`.
    func reportScrollContentFrame(in coordinateSpace: String) -> some View {
        background(
            GeometryReader { geo in
                Color.clear.preference(key: ScrollContentFrameKey.self, value: geo.frame(in: .named(coordinateSpace)))
            }
        )
    }
}

/// Non-observable scratch state for stick-to-bottom scrolling. Tells a user scroll (content
/// top moves) apart from content growth (only the bottom moves) without re-rendering per frame.
final class ScrollFollowTracker {
    var lastMinY: CGFloat = .nan
    var scrollPending = false

    /// Returns the new "following bottom" value when the user scrolled, or nil when only content grew.
    func update(frame: CGRect, viewportHeight: CGFloat, threshold: CGFloat = 80) -> Bool? {
        defer { lastMinY = frame.minY }
        guard lastMinY.isNaN || abs(frame.minY - lastMinY) > 0.5 else { return nil }
        return frame.maxY - viewportHeight < threshold
    }

    /// Coalesces bursts of scroll requests (e.g. streaming chunks) into one trailing scroll.
    func scheduleScroll(after delay: TimeInterval = 0.08, _ action: @escaping () -> Void) {
        guard !scrollPending else { return }
        scrollPending = true
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
            self?.scrollPending = false
            action()
        }
    }
}

// MARK: - Small shared components

/// Subtle pulsing dot used for "agent is working" indicators.
struct PulsingDot: View {
    var color: Color = RosePine.gold
    var size: CGFloat = 8
    @State private var pulse = false

    var body: some View {
        ZStack {
            Circle()
                .fill(color.opacity(0.35))
                .frame(width: size, height: size)
                .scaleEffect(pulse ? 2.1 : 1)
                .opacity(pulse ? 0 : 0.8)
            Circle()
                .fill(color)
                .frame(width: size, height: size)
        }
        .frame(width: size * 2.2, height: size * 2.2)
        .onAppear {
            withAnimation(.easeOut(duration: 1.2).repeatForever(autoreverses: false)) {
                pulse = true
            }
        }
    }
}

struct HoverLift: ViewModifier {
    @State private var hovering = false
    var enabled = true

    func body(content: Content) -> some View {
        content
            .offset(y: hovering && enabled ? -2 : 0)
            .shadow(color: .black.opacity(hovering && enabled ? 0.32 : 0), radius: 14, y: 8)
            .animation(.easeOut(duration: 0.15), value: hovering)
            .onHover { hovering = $0 }
    }
}
