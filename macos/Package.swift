// swift-tools-version: 6.2

import PackageDescription

let package = Package(
    name: "CryptETTrader",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "CryptETTrader", targets: ["CryptETTrader"])
    ],
    targets: [
        .executableTarget(name: "CryptETTrader")
    ],
    swiftLanguageModes: [.v5]
)
