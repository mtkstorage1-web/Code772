import AppKit
import AVFoundation
import AVKit
import ImageIO
import SwiftUI
import UniformTypeIdentifiers

// MARK: - Model

enum AttachmentKind: String, Hashable {
    case image, video, file, folder
}

/// A local-first attachment: always a reference to a file on disk (no uploads).
struct AttachmentItem: Identifiable, Hashable {
    let id: String
    let url: URL
    let name: String
    let kind: AttachmentKind
    let size: Int64

    var isDirectory: Bool { kind == .folder }
    var isImage: Bool { kind == .image }
    var isVideo: Bool { kind == .video }
    var isMedia: Bool { isImage || isVideo }
    var ext: String { url.pathExtension.uppercased() }

    var sizeLabel: String {
        kind == .folder ? "Folder" : ByteCountFormatter.string(fromByteCount: size, countStyle: .file)
    }

    var detailLabel: String {
        ext.isEmpty ? sizeLabel : "\(ext) · \(sizeLabel)"
    }

    var bridgePayload: [String: Any] {
        ["path": url.path, "name": name, "kind": kind.rawValue, "size": size]
    }

    static func from(url: URL) -> AttachmentItem {
        let values = try? url.resourceValues(forKeys: [.isDirectoryKey, .fileSizeKey, .contentTypeKey])
        let isDir = values?.isDirectory ?? false
        let type = values?.contentType ?? UTType(filenameExtension: url.pathExtension)
        let kind: AttachmentKind
        if isDir {
            kind = .folder
        } else if let type, type.conforms(to: .image) {
            kind = .image
        } else if let type, type.conforms(to: .movie) || type.conforms(to: .video) {
            kind = .video
        } else {
            kind = .file
        }
        return AttachmentItem(
            id: UUID().uuidString,
            url: url,
            name: url.lastPathComponent,
            kind: kind,
            size: Int64(values?.fileSize ?? 0)
        )
    }

    var symbolName: String {
        switch kind {
        case .folder: return "folder.fill"
        case .image: return "photo.fill"
        case .video: return "film.fill"
        case .file:
            switch url.pathExtension.lowercased() {
            case "pdf": return "doc.richtext.fill"
            case "zip", "tar", "gz", "tgz", "rar", "7z": return "doc.zipper"
            case "swift", "py", "js", "ts", "tsx", "jsx", "rs", "go", "c", "cpp", "h", "m", "java", "kt", "rb", "sh", "json", "yml", "yaml", "toml", "html", "css":
                return "chevron.left.forwardslash.chevron.right"
            case "md", "txt", "rtf": return "doc.text.fill"
            default: return "doc.fill"
            }
        }
    }

    var accent: Color {
        switch kind {
        case .folder: return RosePine.gold
        case .image: return RosePine.foam
        case .video: return RosePine.rose
        case .file: return RosePine.iris
        }
    }
}

// MARK: - Local thumbnail generation (downsampled, cached, off the main thread)

@MainActor
final class AttachmentThumbnails {
    static let shared = AttachmentThumbnails()
    private var cache: [URL: NSImage] = [:]

    func cached(_ url: URL) -> NSImage? { cache[url] }

    func thumbnail(for item: AttachmentItem, maxPixel: CGFloat = 320) async -> NSImage? {
        if let hit = cache[item.url] { return hit }
        let url = item.url
        let kind = item.kind
        let image: NSImage? = await Task.detached(priority: .userInitiated) {
            switch kind {
            case .image: return Self.imageThumbnail(url: url, maxPixel: maxPixel)
            case .video: return await Self.videoThumbnail(url: url, maxPixel: maxPixel)
            default: return nil
            }
        }.value
        if let image { cache[url] = image }
        return image
    }

    nonisolated private static func imageThumbnail(url: URL, maxPixel: CGFloat) -> NSImage? {
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil) else { return nil }
        let options: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceThumbnailMaxPixelSize: maxPixel
        ]
        guard let cg = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary) else { return nil }
        return NSImage(cgImage: cg, size: NSSize(width: cg.width, height: cg.height))
    }

    nonisolated private static func videoThumbnail(url: URL, maxPixel: CGFloat) async -> NSImage? {
        let asset = AVURLAsset(url: url)
        let generator = AVAssetImageGenerator(asset: asset)
        generator.appliesPreferredTrackTransform = true
        generator.maximumSize = CGSize(width: maxPixel, height: maxPixel)
        guard let result = try? await generator.image(at: CMTime(seconds: 0.5, preferredTimescale: 600)) else {
            return nil
        }
        let cg = result.image
        return NSImage(cgImage: cg, size: NSSize(width: cg.width, height: cg.height))
    }
}

/// Async-loading square thumbnail for image/video attachments.
struct AttachmentThumbnailView: View {
    let item: AttachmentItem
    var size: CGFloat = 52
    var cornerRadius: CGFloat = 10
    @State private var image: NSImage?

    var body: some View {
        ZStack {
            if let image {
                Image(nsImage: image)
                    .resizable()
                    .aspectRatio(contentMode: .fill)
            } else {
                Rectangle()
                    .fill(item.accent.opacity(0.14))
                    .overlay(
                        Image(systemName: item.symbolName)
                            .font(.system(size: size * 0.32))
                            .foregroundStyle(item.accent)
                    )
            }
            if item.isVideo {
                Image(systemName: "play.circle.fill")
                    .font(.system(size: size * 0.36))
                    .foregroundStyle(.white.opacity(0.92), .black.opacity(0.35))
                    .shadow(radius: 3)
            }
        }
        .frame(width: size, height: size)
        .clipShape(RoundedRectangle(cornerRadius: cornerRadius, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                .stroke(Color.white.opacity(0.16), lineWidth: 1)
        )
        .task(id: item.url) {
            image = AttachmentThumbnails.shared.cached(item.url)
            if image == nil {
                image = await AttachmentThumbnails.shared.thumbnail(for: item, maxPixel: max(size * 3, 240))
            }
        }
    }
}

/// Compact file chip: icon + filename + extension/size (+ optional remove).
struct AttachmentFileChip: View {
    let item: AttachmentItem
    var onRemove: (() -> Void)?

    var body: some View {
        HStack(spacing: 8) {
            Image(systemName: item.symbolName)
                .font(.system(size: 13, weight: .semibold))
                .foregroundStyle(item.accent)
                .frame(width: 28, height: 28)
                .background(item.accent.opacity(0.14), in: RoundedRectangle(cornerRadius: 7, style: .continuous))
            VStack(alignment: .leading, spacing: 1) {
                Text(item.name)
                    .font(.caption.weight(.medium))
                    .foregroundStyle(RosePine.text)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Text(item.detailLabel)
                    .font(.system(size: 10, design: .monospaced))
                    .foregroundStyle(RosePine.muted)
                    .lineLimit(1)
            }
            .frame(maxWidth: 160, alignment: .leading)
            if let onRemove {
                RemoveBadge(action: onRemove)
            }
        }
        .padding(.leading, 6)
        .padding(.trailing, onRemove == nil ? 10 : 6)
        .padding(.vertical, 6)
        .background(Color.white.opacity(0.07), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .stroke(Color.white.opacity(0.12), lineWidth: 1)
        )
        .help(item.url.path)
    }
}

struct RemoveBadge: View {
    let action: () -> Void
    var body: some View {
        Button(action: action) {
            Image(systemName: "xmark")
                .font(.system(size: 8, weight: .bold))
                .foregroundStyle(RosePine.text)
                .frame(width: 18, height: 18)
                .background(RosePine.base.opacity(0.85), in: Circle())
                .overlay(Circle().stroke(Color.white.opacity(0.25), lineWidth: 1))
        }
        .buttonStyle(.plain)
        .help("Remove attachment")
    }
}

// MARK: - Lightbox preview

struct AttachmentPreviewSheet: View {
    let item: AttachmentItem
    @Environment(\.dismiss) private var dismiss
    @State private var player: AVPlayer?

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Image(systemName: item.symbolName)
                    .foregroundStyle(item.accent)
                VStack(alignment: .leading, spacing: 1) {
                    Text(item.name)
                        .font(.headline)
                        .foregroundStyle(RosePine.text)
                        .lineLimit(1)
                    Text(item.url.deletingLastPathComponent().path)
                        .font(.caption.monospaced())
                        .foregroundStyle(RosePine.muted)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                Spacer()
                Button("Reveal in Finder") {
                    NSWorkspace.shared.activateFileViewerSelecting([item.url])
                }
                .buttonStyle(.bordered)
                Button("Open") { NSWorkspace.shared.open(item.url) }
                    .buttonStyle(.bordered)
                Button {
                    dismiss()
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 13, weight: .bold))
                        .foregroundStyle(RosePine.text)
                        .frame(width: 32, height: 32)
                        .background(Color.white.opacity(0.1), in: Circle())
                }
                .buttonStyle(.plain)
                .keyboardShortcut(.cancelAction)
            }
            .padding(14)

            Divider().overlay(Color.white.opacity(0.1))

            Group {
                if item.isVideo, let player {
                    VideoPlayer(player: player)
                } else if item.isImage, let img = NSImage(contentsOf: item.url) {
                    Image(nsImage: img)
                        .resizable()
                        .aspectRatio(contentMode: .fit)
                        .padding(16)
                } else {
                    VStack(spacing: 10) {
                        Image(systemName: item.symbolName)
                            .font(.system(size: 44))
                            .foregroundStyle(item.accent)
                        Text(item.detailLabel)
                            .font(.callout.monospaced())
                            .foregroundStyle(RosePine.subtle)
                    }
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .frame(minWidth: 720, idealWidth: 960, minHeight: 520, idealHeight: 680)
        .background(RosePine.base)
        .onAppear {
            if item.isVideo {
                let p = AVPlayer(url: item.url)
                player = p
                p.play()
            }
        }
        .onDisappear { player?.pause() }
    }
}

// MARK: - Intake helpers (picker, drop, paste)

enum AttachmentIntake {
    /// Native multi-select picker for any file type or folder.
    @MainActor
    static func pickFiles(startingAt directory: String) -> [URL] {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = true
        panel.allowedContentTypes = [.item]
        panel.directoryURL = URL(fileURLWithPath: directory)
        panel.prompt = "Attach"
        return panel.runModal() == .OK ? panel.urls : []
    }

    static let dropTypes: [UTType] = [.fileURL, .image, .movie, .data, .item, .url]

    /// Loads dropped providers into local file URLs (Finder file URLs, dragged images, or arbitrary items).
    static func load(providers: [NSItemProvider], into handler: @escaping @MainActor (URL) -> Void) -> Bool {
        var handled = false
        for provider in providers {
            if provider.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) {
                handled = true
                provider.loadItem(forTypeIdentifier: UTType.fileURL.identifier, options: nil) { item, _ in
                    let resolvedURL: URL? = {
                        if let url = item as? URL { return url }
                        if let nsurl = item as? NSURL { return nsurl as URL }
                        if let data = item as? Data {
                            if let url = URL(dataRepresentation: data, relativeTo: nil) { return url }
                            if let str = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines),
                               let url = URL(string: str) {
                                return url
                            }
                        }
                        if let str = item as? String {
                            return URL(string: str.trimmingCharacters(in: .whitespacesAndNewlines))
                        }
                        return nil
                    }()
                    guard let resolvedURL else { return }
                    Task { @MainActor in handler(resolvedURL) }
                }
            } else if provider.hasItemConformingToTypeIdentifier(UTType.image.identifier) {
                handled = true
                provider.loadDataRepresentation(forTypeIdentifier: UTType.image.identifier) { data, _ in
                    guard let data, let url = writeTemp(imageData: data) else { return }
                    Task { @MainActor in handler(url) }
                }
            } else if provider.hasItemConformingToTypeIdentifier(UTType.item.identifier) {
                handled = true
                provider.loadFileRepresentation(forTypeIdentifier: UTType.item.identifier) { tempURL, _ in
                    guard let tempURL, let copied = copyToTemp(tempURL) else { return }
                    Task { @MainActor in handler(copied) }
                }
            }
        }
        return handled
    }

    private static func copyToTemp(_ sourceURL: URL) -> URL? {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("code772-attachments", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let stamp = Int(Date().timeIntervalSince1970 * 1000)
        let dest = dir.appendingPathComponent("\(stamp)-\(sourceURL.lastPathComponent)")
        do {
            try FileManager.default.copyItem(at: sourceURL, to: dest)
            return dest
        } catch {
            return nil
        }
    }

    /// Reads file URLs or image data from the general pasteboard. Returns nil when the
    /// pasteboard only holds text (so the text field handles a normal paste).
    @MainActor
    static func urlsFromPasteboard(_ pb: NSPasteboard = .general) -> [URL]? {
        if let urls = pb.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL],
           !urls.isEmpty {
            return urls
        }
        let imageTypes: [NSPasteboard.PasteboardType] = [.png, .tiff]
        if pb.availableType(from: imageTypes) != nil,
           let image = NSImage(pasteboard: pb),
           let tiff = image.tiffRepresentation,
           let rep = NSBitmapImageRep(data: tiff),
           let png = rep.representation(using: .png, properties: [:]),
           let url = writeTemp(imageData: png, ext: "png") {
            return [url]
        }
        return nil
    }

    static func writeTemp(imageData: Data, ext: String? = nil) -> URL? {
        let dir = FileManager.default.temporaryDirectory.appendingPathComponent("code772-attachments", isDirectory: true)
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let detectedExt: String = {
            if let ext { return ext }
            if let src = CGImageSourceCreateWithData(imageData as CFData, nil),
               let uti = CGImageSourceGetType(src) as String?,
               let type = UTType(uti), let e = type.preferredFilenameExtension {
                return e
            }
            return "png"
        }()
        let stamp = Int(Date().timeIntervalSince1970 * 1000)
        let url = dir.appendingPathComponent("pasted-\(stamp).\(detectedExt)")
        do {
            try imageData.write(to: url)
            return url
        } catch {
            return nil
        }
    }
}
