import AppKit
import Darwin
import SwiftUI

@main
struct Code772App: App {
    @State private var store = CockpitStore()

    init() {
        signal(SIGPIPE, SIG_IGN)
    }

    var body: some Scene {
        WindowGroup("code772") {
            ContentView(store: store)
                .preferredColorScheme(.dark)
                .frame(minWidth: 760, minHeight: 520)
                .onAppear {
                    if let win = NSApp.windows.first {
                        win.collectionBehavior.insert(.fullScreenPrimary)
                        win.titleVisibility = .hidden
                        win.titlebarAppearsTransparent = true
                    }
                }
        }
        .windowStyle(.titleBar)
        .defaultSize(width: 1280, height: 820)
        .commands {
            CommandGroup(after: .windowSize) {
                Button("Toggle Full Screen") {
                    NSApp.keyWindow?.toggleFullScreen(nil)
                }
                .keyboardShortcut("f", modifiers: [.control, .command])
            }
        }
    }
}
