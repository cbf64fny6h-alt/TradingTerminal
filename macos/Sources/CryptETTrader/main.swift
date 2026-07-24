import AppKit
import Darwin
import Foundation
import Security
import WebKit

private struct BackendConnection {
    let baseURL: URL
    let token: String
}

private struct BackendReadyMessage: Decodable {
    let type: String
    let nonce: String
    let port: UInt16
}

private enum BackendFailure: LocalizedError {
    case missingResource(String)
    case randomFailure
    case portFailure
    case launchFailure(String)
    case stopped
    case statusUnavailable
    case timeout

    var errorDescription: String? {
        switch self {
        case .missingResource(let name):
            return "В приложении отсутствует компонент: \(name)"
        case .randomFailure:
            return "Не удалось создать защищённую локальную сессию"
        case .portFailure:
            return "Не удалось выбрать локальный сетевой порт"
        case .launchFailure(let message):
            return "Backend не запустился: \(message)"
        case .stopped:
            return "Backend неожиданно остановился"
        case .statusUnavailable:
            return "Не удалось проверить состояние автоторговли"
        case .timeout:
            return "Backend не ответил вовремя"
        }
    }
}

private final class BackendSupervisor {
    private(set) var connection: BackendConnection?
    private var process: Process?
    private var inputPipe: Pipe?
    private var outputPipe: Pipe?
    private var handshakeBuffer = Data()
    private var handshakeComplete = false
    private var expectedStop = false
    private var launchGeneration = UUID()
    var unexpectedExit: ((String) -> Void)?

    func start(completion: @escaping (Result<BackendConnection, Error>) -> Void) {
        stop()
        expectedStop = false
        let generation = UUID()
        launchGeneration = generation

        do {
            let resources = try requiredResources()
            let token = try randomToken()
            let nonce = try randomToken()
            let process = Process()
            let input = Pipe()
            let output = Pipe()

            process.executableURL = resources.python
            process.arguments = [
                resources.entry.path,
                "--port", "0",
                "--handshake-nonce", nonce
            ]
            process.currentDirectoryURL = resources.backend
            process.standardInput = input
            process.standardOutput = output
            process.standardError = FileHandle.nullDevice

            var environment = ProcessInfo.processInfo.environment
            environment["PYTHONHOME"] = resources.pythonHome.path
            environment["PYTHONPATH"] = [
                resources.backend.path,
                resources.pythonHome
                    .appendingPathComponent("lib/python3.14/site-packages")
                    .path
            ].joined(separator: ":")
            environment["PYTHONNOUSERSITE"] = "1"
            environment["PYTHONDONTWRITEBYTECODE"] = "1"
            environment["PYTHONUNBUFFERED"] = "1"
            environment["PYTHONUTF8"] = "1"
            environment["PATH"] = "/usr/bin:/bin:/usr/sbin:/sbin"
            environment["SSL_CERT_FILE"] = resources.certificate.path
            environment["CRYPTET_TERMINAL_DATA_DIR"] = try applicationDataDirectory().path
            process.environment = environment

            process.terminationHandler = { [weak self] terminated in
                DispatchQueue.main.async {
                    guard let self, self.launchGeneration == generation else { return }
                    let hadConnection = self.connection != nil
                    self.connection = nil
                    self.process = nil
                    self.inputPipe?.fileHandleForWriting.closeFile()
                    self.inputPipe = nil
                    self.outputPipe?.fileHandleForReading.readabilityHandler = nil
                    self.outputPipe?.fileHandleForReading.closeFile()
                    self.outputPipe = nil
                    if !self.expectedStop && hadConnection {
                        self.unexpectedExit?("Backend завершился с кодом \(terminated.terminationStatus)")
                    } else if !self.expectedStop && !self.handshakeComplete {
                        self.handshakeComplete = true
                        completion(.failure(BackendFailure.stopped))
                    }
                }
            }

            try process.run()
            self.process = process
            self.inputPipe = input
            self.outputPipe = output
            try input.fileHandleForWriting.write(contentsOf: Data((token + "\n").utf8))
            awaitHandshake(
                output: output,
                expectedNonce: nonce,
                token: token,
                generation: generation,
                completion: completion
            )
        } catch {
            stop()
            completion(.failure(error))
        }
    }

    func stop() {
        expectedStop = true
        launchGeneration = UUID()
        connection = nil
        inputPipe?.fileHandleForWriting.closeFile()
        inputPipe = nil
        if let process, process.isRunning {
            var deadline = Date().addingTimeInterval(2)
            while process.isRunning && Date() < deadline {
                RunLoop.current.run(mode: .default, before: Date().addingTimeInterval(0.05))
            }
            if process.isRunning {
                process.terminate()
                deadline = Date().addingTimeInterval(1)
                while process.isRunning && Date() < deadline {
                    RunLoop.current.run(
                        mode: .default,
                        before: Date().addingTimeInterval(0.05)
                    )
                }
                if process.isRunning {
                    kill(process.processIdentifier, SIGKILL)
                }
            }
        }
        outputPipe?.fileHandleForReading.readabilityHandler = nil
        outputPipe?.fileHandleForReading.closeFile()
        outputPipe = nil
        process = nil
    }

    func fetchStatus(completion: @escaping (Result<Bool, Error>) -> Void) {
        guard connection != nil else {
            completion(.failure(BackendFailure.stopped))
            return
        }
        authenticatedRequest(path: "/api/status", method: "GET") { data, response in
            guard
                response?.statusCode == 200,
                let data,
                let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                let automation = object["automation"] as? [String: Any],
                let enabled = automation["enabled"] as? Bool
            else {
                completion(.failure(BackendFailure.statusUnavailable))
                return
            }
            completion(.success(enabled))
        }
    }

    func stopAutomation(completion: @escaping () -> Void) {
        authenticatedRequest(
            path: "/api/automation/stop",
            method: "POST",
            terminalMutation: true
        ) { _, _ in completion() }
    }

    private func waitUntilReady(
        connection: BackendConnection,
        generation: UUID,
        attempt: Int,
        completion: @escaping (Result<BackendConnection, Error>) -> Void
    ) {
        guard launchGeneration == generation, let process, process.isRunning else {
            completion(.failure(BackendFailure.stopped))
            return
        }
        var request = URLRequest(url: connection.baseURL.appendingPathComponent("api/status"))
        request.timeoutInterval = 0.7
        request.setValue(connection.token, forHTTPHeaderField: "X-Terminal-Session")
        URLSession.shared.dataTask(with: request) { [weak self] _, response, _ in
            DispatchQueue.main.async {
                guard let self, self.launchGeneration == generation else { return }
                if
                    (response as? HTTPURLResponse)?.statusCode == 200,
                    let process = self.process,
                    process.isRunning
                {
                    self.connection = connection
                    completion(.success(connection))
                    return
                }
                guard attempt < 79 else {
                    self.stop()
                    completion(.failure(BackendFailure.timeout))
                    return
                }
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) {
                    self.waitUntilReady(
                        connection: connection,
                        generation: generation,
                        attempt: attempt + 1,
                        completion: completion
                    )
                }
            }
        }.resume()
    }

    private func awaitHandshake(
        output: Pipe,
        expectedNonce: String,
        token: String,
        generation: UUID,
        completion: @escaping (Result<BackendConnection, Error>) -> Void
    ) {
        handshakeBuffer.removeAll(keepingCapacity: true)
        handshakeComplete = false
        output.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            DispatchQueue.main.async {
                self?.consumeHandshake(
                    data,
                    output: output,
                    expectedNonce: expectedNonce,
                    token: token,
                    generation: generation,
                    completion: completion
                )
            }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 10) { [weak self] in
            guard
                let self,
                self.launchGeneration == generation,
                !self.handshakeComplete
            else { return }
            self.failHandshake(
                BackendFailure.timeout,
                generation: generation,
                completion: completion
            )
        }
    }

    private func consumeHandshake(
        _ data: Data,
        output: Pipe,
        expectedNonce: String,
        token: String,
        generation: UUID,
        completion: @escaping (Result<BackendConnection, Error>) -> Void
    ) {
        guard launchGeneration == generation, !handshakeComplete else { return }
        guard !data.isEmpty else {
            output.fileHandleForReading.readabilityHandler = nil
            failHandshake(
                BackendFailure.stopped,
                generation: generation,
                completion: completion
            )
            return
        }
        handshakeBuffer.append(data)
        guard handshakeBuffer.count <= 4096 else {
            output.fileHandleForReading.readabilityHandler = nil
            failHandshake(
                BackendFailure.launchFailure("некорректный ответ запуска"),
                generation: generation,
                completion: completion
            )
            return
        }
        guard let newline = handshakeBuffer.firstIndex(of: 0x0A) else { return }
        output.fileHandleForReading.readabilityHandler = nil
        let line = handshakeBuffer.prefix(upTo: newline)
        guard
            let message = try? JSONDecoder().decode(BackendReadyMessage.self, from: line),
            message.type == "ready",
            message.nonce == expectedNonce,
            message.port > 0,
            let baseURL = URL(string: "http://127.0.0.1:\(message.port)")
        else {
            failHandshake(
                BackendFailure.launchFailure("неверный ответ защищённой сессии"),
                generation: generation,
                completion: completion
            )
            return
        }
        handshakeComplete = true
        waitUntilReady(
            connection: BackendConnection(baseURL: baseURL, token: token),
            generation: generation,
            attempt: 0,
            completion: completion
        )
    }

    private func failHandshake(
        _ error: Error,
        generation: UUID,
        completion: @escaping (Result<BackendConnection, Error>) -> Void
    ) {
        guard launchGeneration == generation, !handshakeComplete else { return }
        handshakeComplete = true
        stop()
        completion(.failure(error))
    }

    private func authenticatedRequest(
        path: String,
        method: String,
        terminalMutation: Bool = false,
        completion: @escaping (Data?, HTTPURLResponse?) -> Void
    ) {
        guard let connection else {
            completion(nil, nil)
            return
        }
        let relativePath = path.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        var request = URLRequest(
            url: connection.baseURL.appendingPathComponent(relativePath)
        )
        request.httpMethod = method
        request.timeoutInterval = 3
        request.setValue(connection.token, forHTTPHeaderField: "X-Terminal-Session")
        if terminalMutation {
            request.setValue("1", forHTTPHeaderField: "X-Terminal-Request")
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = Data("{}".utf8)
        }
        URLSession.shared.dataTask(with: request) { data, response, _ in
            DispatchQueue.main.async {
                completion(data, response as? HTTPURLResponse)
            }
        }.resume()
    }

    private struct Resources {
        let python: URL
        let pythonHome: URL
        let backend: URL
        let entry: URL
        let certificate: URL
    }

    private func requiredResources() throws -> Resources {
        let contents = Bundle.main.bundleURL.appendingPathComponent("Contents")
        let pythonHome = contents.appendingPathComponent("Frameworks/Python.framework/Versions/3.14")
        let python = pythonHome.appendingPathComponent(
            "Resources/Python.app/Contents/MacOS/Python"
        )
        let backend = contents.appendingPathComponent("Resources/backend")
        let entry = backend.appendingPathComponent("backend_main.py")
        let certificate = pythonHome.appendingPathComponent(
            "lib/python3.14/site-packages/certifi/cacert.pem"
        )
        for (url, name) in [
            (python, "Python runtime"),
            (entry, "backend_main.py"),
            (certificate, "CA certificates")
        ] where !FileManager.default.fileExists(atPath: url.path) {
            throw BackendFailure.missingResource(name)
        }
        return Resources(
            python: python,
            pythonHome: pythonHome,
            backend: backend,
            entry: entry,
            certificate: certificate
        )
    }

    private func applicationDataDirectory() throws -> URL {
        let base = try FileManager.default.url(
            for: .applicationSupportDirectory,
            in: .userDomainMask,
            appropriateFor: nil,
            create: true
        )
        let directory = base.appendingPathComponent("CryptET Terminal", isDirectory: true)
        try FileManager.default.createDirectory(
            at: directory,
            withIntermediateDirectories: true,
            attributes: [.posixPermissions: 0o700]
        )
        return directory
    }

    private func randomToken() throws -> String {
        var bytes = [UInt8](repeating: 0, count: 32)
        guard SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes) == errSecSuccess else {
            throw BackendFailure.randomFailure
        }
        return bytes.map { String(format: "%02x", $0) }.joined()
    }

}

private final class StatusView: NSView {
    private let spinner = NSProgressIndicator()
    private let titleLabel = NSTextField(labelWithString: "Запуск CryptET Trader")
    private let detailLabel = NSTextField(wrappingLabelWithString: "Подготавливаю защищённый локальный backend…")
    private let retryButton = NSButton(title: "Повторить", target: nil, action: nil)
    private let quitButton = NSButton(title: "Закрыть", target: nil, action: nil)
    var retry: (() -> Void)?

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        layer?.backgroundColor = NSColor(calibratedRed: 0.03, green: 0.045, blue: 0.07, alpha: 1).cgColor

        spinner.style = .spinning
        spinner.controlSize = .large
        spinner.startAnimation(nil)
        titleLabel.font = .systemFont(ofSize: 24, weight: .semibold)
        titleLabel.textColor = .white
        titleLabel.alignment = .center
        detailLabel.font = .systemFont(ofSize: 13)
        detailLabel.textColor = NSColor(calibratedWhite: 0.68, alpha: 1)
        detailLabel.alignment = .center
        detailLabel.maximumNumberOfLines = 3
        retryButton.bezelStyle = .rounded
        retryButton.target = self
        retryButton.action = #selector(retryPressed)
        retryButton.isHidden = true
        quitButton.bezelStyle = .rounded
        quitButton.target = NSApp
        quitButton.action = #selector(NSApplication.terminate(_:))
        quitButton.isHidden = true

        let buttons = NSStackView(views: [retryButton, quitButton])
        buttons.orientation = .horizontal
        buttons.spacing = 10
        let stack = NSStackView(views: [spinner, titleLabel, detailLabel, buttons])
        stack.orientation = .vertical
        stack.alignment = .centerX
        stack.spacing = 14
        stack.translatesAutoresizingMaskIntoConstraints = false
        addSubview(stack)
        NSLayoutConstraint.activate([
            stack.centerXAnchor.constraint(equalTo: centerXAnchor),
            stack.centerYAnchor.constraint(equalTo: centerYAnchor),
            stack.leadingAnchor.constraint(greaterThanOrEqualTo: leadingAnchor, constant: 40),
            stack.trailingAnchor.constraint(lessThanOrEqualTo: trailingAnchor, constant: -40),
            detailLabel.widthAnchor.constraint(lessThanOrEqualToConstant: 520)
        ])
    }

    required init?(coder: NSCoder) { nil }

    func showLoading() {
        spinner.isHidden = false
        spinner.startAnimation(nil)
        titleLabel.stringValue = "Запуск CryptET Trader"
        detailLabel.stringValue = "Подготавливаю защищённый локальный backend…"
        retryButton.isHidden = true
        quitButton.isHidden = true
    }

    func showError(_ message: String) {
        spinner.stopAnimation(nil)
        spinner.isHidden = true
        titleLabel.stringValue = "Не удалось запустить приложение"
        detailLabel.stringValue = message
        retryButton.isHidden = false
        quitButton.isHidden = false
    }

    @objc private func retryPressed() { retry?() }
}

@MainActor
private final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate, WKNavigationDelegate, WKUIDelegate {
    private let backend = BackendSupervisor()
    private let statusView = StatusView(frame: .zero)
    private var window: NSWindow!
    private var webView: WKWebView?
    private var connection: BackendConnection?
    private var handlingTermination = false
    private var monitoringActivity: NSObjectProtocol?

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        buildMenu()
        buildWindow()
        statusView.retry = { [weak self] in self?.launchBackend() }
        backend.unexpectedExit = { [weak self] message in self?.showBackendError(message) }
        launchBackend()
        NSApp.activate(ignoringOtherApps: true)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        true
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard !handlingTermination else { return .terminateLater }
        guard backend.connection != nil else {
            backend.stop()
            return .terminateNow
        }
        handlingTermination = true
        backend.fetchStatus { [weak self] result in
            guard let self else {
                sender.reply(toApplicationShouldTerminate: true)
                return
            }
            guard case .success(let automationEnabled) = result else {
                let alert = NSAlert()
                alert.messageText = "Не удалось проверить автоторговлю"
                alert.informativeText = "Backend не ответил, поэтому невозможно подтвердить, что автоторговля выключена. Безопаснее остаться в приложении и повторить выход после восстановления связи."
                alert.alertStyle = .critical
                alert.addButton(withTitle: "Остаться")
                alert.addButton(
                    withTitle: "Принудительно остановить backend и выйти"
                )
                if alert.runModal() == .alertFirstButtonReturn {
                    self.handlingTermination = false
                    sender.reply(toApplicationShouldTerminate: false)
                    return
                }
                self.backend.stop()
                sender.reply(toApplicationShouldTerminate: true)
                return
            }
            if automationEnabled {
                let alert = NSAlert()
                alert.messageText = "Автоторговля сейчас включена"
                alert.informativeText = "При выходе новые сигналы и дедлайны перестанут обрабатываться. Открытые позиции не будут автоматически закрыты."
                alert.alertStyle = .critical
                alert.addButton(withTitle: "Остаться в приложении")
                alert.addButton(withTitle: "Остановить и выйти")
                if alert.runModal() == .alertFirstButtonReturn {
                    self.handlingTermination = false
                    sender.reply(toApplicationShouldTerminate: false)
                    return
                }
            }
            self.backend.stopAutomation {
                self.backend.stop()
                sender.reply(toApplicationShouldTerminate: true)
            }
        }
        return .terminateLater
    }

    func applicationWillTerminate(_ notification: Notification) {
        endMonitoringActivity()
        backend.stop()
    }

    private func buildWindow() {
        let visibleFrame = NSScreen.main?.visibleFrame
            ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let initialWidth = min(1440, max(1000, visibleFrame.width * 0.92))
        let initialHeight = min(920, max(700, visibleFrame.height * 0.90))
        window = NSWindow(
            contentRect: NSRect(
                x: 0,
                y: 0,
                width: initialWidth,
                height: initialHeight
            ),
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered,
            defer: false
        )
        window.title = "CryptET Trader"
        window.titlebarAppearsTransparent = true
        window.titleVisibility = .hidden
        window.backgroundColor = NSColor(calibratedRed: 0.03, green: 0.045, blue: 0.07, alpha: 1)
        window.minSize = NSSize(width: 980, height: 680)
        if !window.setFrameUsingName("CryptETTraderMainWindow") {
            window.center()
        }
        window.setFrameAutosaveName("CryptETTraderMainWindow")
        window.delegate = self
        window.contentView = statusView
        window.makeKeyAndOrderFront(nil)
    }

    private func buildMenu() {
        let mainMenu = NSMenu()
        let appItem = NSMenuItem()
        mainMenu.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "О CryptET Trader", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Скрыть CryptET Trader", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Выйти", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu

        let editItem = NSMenuItem()
        mainMenu.addItem(editItem)
        let editMenu = NSMenu(title: "Правка")
        editMenu.addItem(withTitle: "Отменить", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "Повторить", action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(.separator())
        editMenu.addItem(withTitle: "Вырезать", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "Копировать", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Вставить", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Выбрать всё", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = editMenu
        NSApp.mainMenu = mainMenu
    }

    private func launchBackend() {
        endMonitoringActivity()
        webView = nil
        connection = nil
        window.contentView = statusView
        statusView.showLoading()
        backend.start { [weak self] result in
            DispatchQueue.main.async {
                guard let self else { return }
                switch result {
                case .success(let connection):
                    self.connection = connection
                    self.beginMonitoringActivity()
                    self.showTerminal(connection)
                case .failure(let error):
                    self.statusView.showError(error.localizedDescription)
                }
            }
        }
    }

    private func showTerminal(_ connection: BackendConnection) {
        let configuration = WKWebViewConfiguration()
        configuration.websiteDataStore = .nonPersistent()
        configuration.preferences.javaScriptCanOpenWindowsAutomatically = false
        let webView = WKWebView(frame: .zero, configuration: configuration)
        webView.navigationDelegate = self
        webView.uiDelegate = self
        webView.setValue(false, forKey: "drawsBackground")
        // Pinch and trackpad gestures belong to the chart viewport. Allowing
        // WKWebView magnification here would zoom the entire terminal instead.
        webView.allowsMagnification = false
        window.contentView = webView
        self.webView = webView

        var request = URLRequest(url: connection.baseURL)
        request.setValue(connection.token, forHTTPHeaderField: "X-Terminal-Session")
        request.cachePolicy = .reloadIgnoringLocalCacheData
        webView.load(request)
    }

    private func showBackendError(_ message: String) {
        endMonitoringActivity()
        connection = nil
        webView = nil
        window.contentView = statusView
        statusView.showError(message)
    }

    private func beginMonitoringActivity() {
        guard monitoringActivity == nil else { return }
        monitoringActivity = ProcessInfo.processInfo.beginActivity(
            options: .userInitiatedAllowingIdleSystemSleep,
            reason: "Обновление котировок и мониторинг торговых сигналов"
        )
    }

    private func endMonitoringActivity() {
        guard let monitoringActivity else { return }
        ProcessInfo.processInfo.endActivity(monitoringActivity)
        self.monitoringActivity = nil
    }

    func webView(
        _ webView: WKWebView,
        decidePolicyFor navigationAction: WKNavigationAction,
        decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
    ) {
        guard
            let target = navigationAction.request.url,
            let connection,
            target.scheme == "http",
            target.host == "127.0.0.1",
            target.port == connection.baseURL.port
        else {
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    func webView(
        _ webView: WKWebView,
        createWebViewWith configuration: WKWebViewConfiguration,
        for navigationAction: WKNavigationAction,
        windowFeatures: WKWindowFeatures
    ) -> WKWebView? {
        nil
    }

    func webView(
        _ webView: WKWebView,
        didFailProvisionalNavigation navigation: WKNavigation!,
        withError error: Error
    ) {
        showBackendError("Не удалось открыть интерфейс: \(error.localizedDescription)")
    }
}

@main
private enum CryptETTraderMain {
    static func main() {
        let application = NSApplication.shared
        let delegate = AppDelegate()
        application.delegate = delegate
        application.run()
    }
}
