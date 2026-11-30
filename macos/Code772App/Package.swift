// swift-tools-version: 5.10
import PackageDescription

let package = Package(
    name: "Code772App",
    platforms: [
        .macOS(.v14)
    ],
    products: [
        .executable(name: "Code772App", targets: ["Code772App"])
    ],
    targets: [
        .executableTarget(
            name: "Code772App",
            path: "Sources/Code772App",
            // Logos are copied into the .app bundle by build_app.sh (not SwiftPM resources).
            exclude: ["Resources"]
        )
    ]
)
