// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "HireexAppleFoundation",
    platforms: [.macOS("26.0")],
    products: [
        .executable(name: "hireex-apple-foundation", targets: ["HireexAppleFoundation"])
    ],
    targets: [
        .executableTarget(name: "HireexAppleFoundation")
    ]
)
