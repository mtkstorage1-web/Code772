import Foundation

final class BridgeClient: @unchecked Sendable {
    private var process: Process?
    private var stdinHandle: FileHandle?
    private let onEvent: @Sendable ([String: Any]) -> Void
    private let onExit: @Sendable (String) -> Void

    init(
        onEvent: @escaping @Sendable ([String: Any]) -> Void,
        onExit: @escaping @Sendable (String) -> Void
    ) {
        self.onEvent = onEvent
        self.onExit = onExit
    }

    static func resolveProjectRoot() -> URL {
        if let envRoot = ProcessInfo.processInfo.environment["CODE772_ROOT"] {
            return URL(fileURLWithPath: envRoot)
        }
        let defaultRoot = URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("code772")
        if FileManager.default.fileExists(atPath: defaultRoot.appendingPathComponent("macos/bridge.py").path) {
            return defaultRoot
        }
        return URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
    }

    func start() {
        stop()
        let root = Self.resolveProjectRoot()
        let bridgePath = root.appendingPathComponent("macos/bridge.py").path
        let venvPython = root.appendingPathComponent(".venv/bin/python").path
        let pythonPath = FileManager.default.isExecutableFile(atPath: venvPython) ? venvPython : "/usr/bin/python3"

        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: pythonPath)
        proc.arguments = ["-u", bridgePath]
        proc.currentDirectoryURL = root

        var env = ProcessInfo.processInfo.environment
        let extraPaths = "\(NSHomeDirectory())/.local/bin:/opt/homebrew/bin:/usr/local/bin"
        env["PATH"] = "\(extraPaths):\(env["PATH"] ?? "/usr/bin:/bin")"
        env["PYTHONUNBUFFERED"] = "1"
        proc.environment = env

        let stdinPipe = Pipe()
        let stdoutPipe = Pipe()
        let stderrPipe = Pipe()
        proc.standardInput = stdinPipe
        proc.standardOutput = stdoutPipe
        proc.standardError = stderrPipe

        self.stdinHandle = stdinPipe.fileHandleForWriting
        self.process = proc

        let eventCallback = self.onEvent
        let exitCallback = self.onExit

        stdoutPipe.fileHandleForReading.readabilityHandler = { handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            guard let chunk = String(data: data, encoding: .utf8) else { return }
            Self.processLines(chunk, callback: eventCallback)
        }

        stderrPipe.fileHandleForReading.readabilityHandler = { handle in
            let data = handle.availableData
            if data.isEmpty {
                handle.readabilityHandler = nil
                return
            }
            if let text = String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines), !text.isEmpty {
                eventCallback(["type": "status", "text": "bridge: \(text)"])
            }
        }

        proc.terminationHandler = { p in
            stdoutPipe.fileHandleForReading.readabilityHandler = nil
            stderrPipe.fileHandleForReading.readabilityHandler = nil
            exitCallback("Bridge exited (status \(p.terminationStatus))")
        }

        do {
            try proc.run()
        } catch {
            exitCallback("Failed to start bridge: \(error.localizedDescription)")
        }
    }

    private static var lineBuffer = ""
    private static let bufferLock = NSLock()

    private static func processLines(_ chunk: String, callback: @Sendable ([String: Any]) -> Void) {
        bufferLock.lock()
        lineBuffer.append(chunk)
        var lines: [String] = []
        while let newlineIndex = lineBuffer.firstIndex(of: "\n") {
            let line = String(lineBuffer[..<newlineIndex]).trimmingCharacters(in: .whitespacesAndNewlines)
            lineBuffer.removeSubrange(...newlineIndex)
            if !line.isEmpty {
                lines.append(line)
            }
        }
        bufferLock.unlock()

        for line in lines {
            guard let data = line.data(using: .utf8),
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
                continue
            }
            callback(obj)
        }
    }

    func send(_ payload: [String: Any]) {
        guard let handle = stdinHandle,
              let data = try? JSONSerialization.data(withJSONObject: payload),
              var line = String(data: data, encoding: .utf8) else {
            return
        }
        line.append("\n")
        if let out = line.data(using: .utf8) {
            try? handle.write(contentsOf: out)
        }
    }

    func stop() {
        stdinHandle?.closeFile()
        stdinHandle = nil
        if let proc = process, proc.isRunning {
            proc.terminate()
        }
        process = nil
    }
}
