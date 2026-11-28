import AppKit
import Combine
import CryptoKit
import ImageIO
import SwiftUI
import UniformTypeIdentifiers

/// The web interface: owns the server while it is on and connects the page to the same Camera, InspectorModel,
/// GuestShell, AppManager and NANDStudio objects the native window uses. Runs on the main thread; see
/// Web/PROTOCOL.md for the messages, slices and actions.
final class WebBridge: ObservableObject, WebServerDelegate {
    // MARK: Settings

    /// Settings › Web › Web interface.
    @Published var enabled = UserDefaults.standard.bool(forKey: "webEnabled") {
        didSet {
            guard enabled != oldValue else { return }
            UserDefaults.standard.set(enabled, forKey: "webEnabled")
            if !enabled { sessionOverride = false }
            apply()
        }
    }
    /// Settings › Web › Port (1024…65535).
    @Published private(set) var port = WebBridge.storedPort
    /// Settings › Web › Allow other devices on this network.
    @Published var lan = UserDefaults.standard.bool(forKey: "webLAN") {
        didSet {
            guard lan != oldValue else { return }
            UserDefaults.standard.set(lan, forKey: "webLAN")
            if server != nil { restart(reason: "The server's network setting changed.") }
        }
    }
    @Published private(set) var key: String
    @Published private(set) var running = false
    @Published private(set) var problem: String?
    @Published private(set) var clientCount = 0
    /// This Mac's name on the local network, for the link other devices use.
    @Published private(set) var networkName: String?

    /// --web or A6K_WEB=1: on for this run without changing the setting.
    let launchOverride: Bool
    /// A6K_WEB_PORT=n
    let portOverride: Int?
    /// Camera › Open Web Interface started the server for this run.
    private var sessionOverride = false

    var active: Bool { enabled || launchOverride || sessionOverride }
    var effectivePort: Int { portOverride ?? port }
    // The key goes in the fragment: browsers never send it to a server, and it is not in request logs.
    var localLink: String { "http://127.0.0.1:\(effectivePort)/#key=\(key)" }
    var networkLink: String { "http://\(networkName ?? "this-mac.local"):\(effectivePort)/#key=\(key)" }

    private static var storedPort: Int {
        let value = UserDefaults.standard.integer(forKey: "webPort")
        return (1024...65535).contains(value) ? value : 8611
    }

    // MARK: State

    unowned let camera: Camera
    private var server: WebServer?
    private var openWhenReady = false
    /// Servers whose listener has not released the port yet, and whether a start waits for them.
    private var stopping = 0
    private var startAfterStop = false

    private final class Client {
        var ready = false
        var sent: [String: Data] = [:]
        var studioTelemetry = false
    }
    private var clients: [UUID: Client] = [:]
    private var readyClients: [UUID] { clients.filter { $0.value.ready }.map(\.key) }

    private var subscriptions: Set<AnyCancellable> = []
    private var terminalListener: UUID?
    private var dirty: Set<String> = []
    private var flushScheduled = false
    private var lastFlush = 0.0
    private var logsDirty = false
    private var forceLogReset = false
    private var lastLineID: UUID?
    private var lastLineCount = 0

    private var frameGeneration = 0
    private var latestFrame: Data?
    private var encoding = false
    private var waitingImage: (image: CGImage, generation: Int)?
    private let encoder = DispatchQueue(label: "web.jpeg", qos: .userInitiated)

    private var cardImagesCache: [String] = []
    private var cardImagesTime = -Double.infinity
    /// The upload NAND Studio has open (kept until another dump is opened).
    private var studioSession: URL?
    private var cleanedUploads = false

    /// NAND tab › Load a binary, as the page shows it.
    private var pushStatus: String? { didSet { markDirty(["push"]) } }
    private var pushProgress: Double? { didSet { markDirty(["push"]) } }

    private var uploads: URL { camera.folder.appendingPathComponent("WebUploads", isDirectory: true) }

    init(camera: Camera) {
        self.camera = camera
        let environment = ProcessInfo.processInfo.environment
        launchOverride = CommandLine.arguments.contains("--web") || environment["A6K_WEB"] == "1"
        portOverride = environment["A6K_WEB_PORT"].flatMap(Int.init).flatMap { (1024...65535).contains($0) ? $0 : nil }
        if let stored = UserDefaults.standard.string(forKey: "webToken"), stored.count == 64,
           stored.allSatisfy(\.isHexDigit) {
            key = stored
        } else {
            key = Self.makeKey()
            UserDefaults.standard.set(key, forKey: "webToken")
        }
        subscribe()
        NotificationCenter.default.addObserver(forName: NSApplication.willTerminateNotification, object: nil, queue: .main) { [weak self] _ in
            self?.stopServer(reason: "The app quit.")
        }
        DispatchQueue.global(qos: .utility).async {
            let name = ProcessInfo.processInfo.hostName
            DispatchQueue.main.async { self.networkName = name.isEmpty ? nil : name }
        }
    }

    private static func makeKey() -> String {
        SymmetricKey(size: .bits256).withUnsafeBytes { bytes in bytes.map { String(format: "%02x", $0) }.joined() }
    }

    // MARK: Server life

    /// Start the server when Settings, --web or A6K_WEB=1 turn it on.
    func startIfEnabled() {
        if active { startServer() }
    }

    /// Camera › Open Web Interface and Settings › Open in Browser: start the server if needed, then open the link.
    func openInBrowser() {
        if server == nil {
            sessionOverride = true
            openWhenReady = true
            startServer()
        } else if running {
            open()
        } else {
            openWhenReady = true
        }
    }

    private func open() {
        guard let url = URL(string: localLink) else { return }
        NSWorkspace.shared.open(url)
    }

    func copyLink() {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(lan ? networkLink : localLink, forType: .string)
    }

    /// Settings › New Access Key: a new key, and every client is disconnected.
    func newAccessKey() {
        key = Self.makeKey()
        UserDefaults.standard.set(key, forKey: "webToken")
        if server != nil { restart(reason: "The access key changed. Open the new link from the app's Settings › Web.") }
    }

    /// Settings › Port. Returns false for a port outside 1024…65535.
    @discardableResult
    func setPort(_ value: Int) -> Bool {
        guard (1024...65535).contains(value) else { return false }
        guard value != port else { return true }
        port = value
        UserDefaults.standard.set(value, forKey: "webPort")
        if server != nil, portOverride == nil { restart(reason: "The server moved to another port.") }
        return true
    }

    private func apply() {
        if active { startServer() } else { stopServer(reason: "The web interface was turned off.") }
    }

    private func restart(reason: String) {
        stopServer(reason: reason)
        startServer()           // waits until the old listener has released the port
    }

    private func startServer() {
        guard server == nil else { return }
        // A server that is still closing holds the port; start once it has let go.
        guard stopping == 0 else { startAfterStop = true; return }
        let fm = FileManager.default
        // Uploads of an earlier app run are never needed again. Only at the first start of this run: a restart
        // (port, LAN, new key) must not delete folders a card inject or NAND import is still reading.
        if !cleanedUploads {
            cleanedUploads = true
            for item in (try? fm.contentsOfDirectory(at: uploads, includingPropertiesForKeys: nil)) ?? [] {
                try? fm.removeItem(at: item)
            }
        }
        try? fm.createDirectory(at: uploads, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        let resources = Bundle.main.resourceURL ?? URL(fileURLWithPath: ".")
        let webRoot = ProcessInfo.processInfo.environment["A6K_WEB_ROOT"].map { URL(fileURLWithPath: $0, isDirectory: true) }
            ?? resources.appendingPathComponent("Web", isDirectory: true)
        let configuration = WebServer.Configuration(port: UInt16(effectivePort), lan: lan, key: key, webRoot: webRoot,
                                                    imageFolders: [resources, webRoot.deletingLastPathComponent()],
                                                    uploads: uploads)
        let server = WebServer(configuration: configuration)
        server.delegate = self
        self.server = server
        problem = nil
        let port = effectivePort
        server.start { [weak self, weak server] error in
            guard let self, let server, self.server === server else { return }
            if let error {
                self.problem = "Could not open port \(port): \(error.localizedDescription)"
                self.openWhenReady = false
                self.stopServer(reason: "The server stopped.")
            } else {
                self.running = true
                if self.openWhenReady { self.openWhenReady = false; self.open() }
            }
        }
    }

    private func stopServer(reason: String) {
        guard let server else { return }
        startAfterStop = false
        stopping += 1
        server.stop(reason: reason) { [weak self] in
            guard let self else { return }
            self.stopping -= 1
            guard self.stopping == 0, self.startAfterStop else { return }
            self.startAfterStop = false
            if self.active { self.startServer() }
        }
        self.server = nil
        running = false
        let hadClients = !clients.isEmpty
        let hadStudio = clients.values.contains { $0.studioTelemetry }
        clients.removeAll()
        clientCount = 0
        if hadStudio { camera.setTelemetry("web-studio", active: false) }
        if hadClients { camera.setTelemetry("web", active: false) }
    }

    // MARK: WebServerDelegate

    func webServer(_ server: WebServer, opened client: UUID) {
        guard server === self.server else { return }
        clients[client] = Client()
        clientCount = clients.count
        if clients.count == 1 { camera.setTelemetry("web", active: true) }
    }

    func webServer(_ server: WebServer, closed client: UUID) {
        guard server === self.server, let state = clients.removeValue(forKey: client) else { return }
        clientCount = clients.count
        if state.studioTelemetry, !clients.values.contains(where: { $0.studioTelemetry }) {
            camera.setTelemetry("web-studio", active: false)
        }
        if clients.isEmpty { camera.setTelemetry("web", active: false) }
    }

    func webServer(_ server: WebServer, client: UUID, received text: String) {
        guard server === self.server, clients[client] != nil,
              let message = (try? JSONSerialization.jsonObject(with: Data(text.utf8))) as? [String: Any] else { return }
        switch message["t"] as? String {
        case "hello": hello(client)
        case "act": act(client, message)
        default: break
        }
    }

    func webServer(_ server: WebServer, download kind: String, query: [String: String],
                   reply: @escaping (WebServer.Download?) -> Void) {
        guard server === self.server else { reply(nil); return }
        switch kind {
        case "screenshot":
            guard camera.powerOn, let image = camera.lcdImage()?.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
                reply(nil)
                return
            }
            let formatter = DateFormatter()
            formatter.dateFormat = "yyyy-MM-dd 'at' HH.mm.ss"
            let name = "LCD \(formatter.string(from: Date())).png"
            encoder.async {
                let png = Self.encode(image, type: UTType.png, quality: nil)
                reply(png.map { WebServer.Download(data: $0, filename: name, contentType: "image/png") })
            }
        case "card":
            guard let card = camera.cardURL, let path = query["path"], !path.isEmpty else { reply(nil); return }
            DispatchQueue.global(qos: .userInitiated).async {
                guard let volume = try? SDCardVolume(image: card),
                      let item = volume.entries.first(where: { $0.path == path && $0.kind == .file }),
                      let data = try? volume.read(item) else { reply(nil); return }
                reply(WebServer.Download(data: data, filename: item.name, contentType: WebServer.contentType(item.name)))
            }
        case "studio":
            guard let path = query["path"], let file = camera.nandStudio.exportFile(at: path) else { reply(nil); return }
            DispatchQueue.global(qos: .userInitiated).async {
                guard let data = try? file.read() else { reply(nil); return }
                reply(WebServer.Download(data: data, filename: file.name, contentType: "application/octet-stream"))
            }
        default:
            reply(nil)
        }
    }

    // MARK: Hello

    private static let sliceNames = ["camera", "inspector", "shell", "apps", "push", "studio"]

    private func hello(_ id: UUID) {
        guard let client = clients[id], let server else { return }
        // Bring the other clients' log stream up to date first, so the backlog and the stream do not overlap.
        flushLogs()
        client.ready = true
        client.sent.removeAll()
        for name in Self.sliceNames {
            guard let json = encodeSlice(name) else { continue }
            client.sent[name] = json
            server.send(stateMessage(name, json), to: id)
        }
        send(["t": "logreset", "lines": camera.inspector.lines.map(Self.line)], to: [id])
        let terminal = camera.shell.terminal
        send(["t": "term", "lines": terminal.completed, "cur": terminal.currentLine, "col": terminal.column, "clr": true], to: [id])
        if let latestFrame {
            server.sendFrame(latestFrame, to: id)
        } else if let image = camera.frame?.cgImage(forProposedRect: nil, context: nil, hints: nil) {
            encodeFrame(image, frameGeneration)
        }
    }

    // MARK: Change tracking

    private func subscribe() {
        camera.objectWillChange.sink { [weak self] _ in self?.markDirty(["camera"]) }.store(in: &subscriptions)
        camera.inspector.objectWillChange.sink { [weak self] _ in
            self?.logsDirty = true
            self?.markDirty(["inspector", "camera"])
        }.store(in: &subscriptions)
        camera.shell.objectWillChange.sink { [weak self] _ in self?.markDirty(["shell"]) }.store(in: &subscriptions)
        camera.apps.objectWillChange.sink { [weak self] _ in self?.markDirty(["apps"]) }.store(in: &subscriptions)
        camera.nandStudio.objectWillChange.sink { [weak self] _ in self?.markDirty(["studio"]) }.store(in: &subscriptions)
        objectWillChange.sink { [weak self] _ in self?.markDirty(["camera"]) }.store(in: &subscriptions)
        camera.$frame.sink { [weak self] image in self?.frameChanged(image) }.store(in: &subscriptions)
        terminalListener = camera.shell.terminal.addListener { [weak self] lines, current, column, cleared in
            guard let self else { return }
            let ready = self.readyClients
            guard !ready.isEmpty else { return }
            self.send(["t": "term", "lines": lines, "cur": current, "col": column, "clr": cleared], to: ready)
        }
    }

    /// objectWillChange fires before the change: the flush runs later on the main queue, at most every 66 ms.
    private func markDirty(_ slices: [String]) {
        guard Thread.isMainThread else {
            DispatchQueue.main.async { self.markDirty(slices) }
            return
        }
        guard clients.values.contains(where: \.ready) else { return }
        dirty.formUnion(slices)
        scheduleFlush()
    }

    private func scheduleFlush() {
        guard !flushScheduled else { return }
        flushScheduled = true
        let wait = max(0, lastFlush + 0.066 - ProcessInfo.processInfo.systemUptime)
        DispatchQueue.main.asyncAfter(deadline: .now() + wait) { [weak self] in self?.flush() }
    }

    private func flush() {
        flushScheduled = false
        lastFlush = ProcessInfo.processInfo.systemUptime
        let names = dirty
        dirty.removeAll()
        guard let server else { return }
        for name in Self.sliceNames where names.contains(name) {
            guard let json = encodeSlice(name) else { continue }
            var message: String?
            for (id, client) in clients where client.ready && client.sent[name] != json {
                client.sent[name] = json
                if message == nil { message = stateMessage(name, json) }
                server.send(message!, to: id)
            }
        }
        if logsDirty || forceLogReset { flushLogs() }
    }

    /// New inspector lines since the last send, or the whole list after a clear or a trim.
    private func flushLogs() {
        logsDirty = false
        let lines = camera.inspector.lines
        var reset = forceLogReset
        forceLogReset = false
        var fresh = lines[lines.endIndex...]
        if !reset {
            if let last = lastLineID {
                if let index = lines.lastIndex(where: { $0.id == last }), index + 1 >= lastLineCount {
                    fresh = lines[(index + 1)...]
                } else { reset = true }
            } else if lastLineCount == 0 {
                fresh = lines[...]
            } else { reset = true }
        }
        lastLineID = lines.last?.id
        lastLineCount = lines.count
        let ready = readyClients
        guard !ready.isEmpty else { return }
        if reset {
            send(["t": "logreset", "lines": lines.map(Self.line)], to: ready)
        } else if !fresh.isEmpty {
            send(["t": "log", "lines": fresh.map(Self.line)], to: ready)
        }
    }

    private static func line(_ line: InspectorLine) -> [String: Any] {
        ["i": line.id.uuidString, "s": line.source, "m": line.message, "l": line.level]
    }

    private func stateMessage(_ name: String, _ json: Data) -> String {
        "{\"k\":\"\(name)\",\"s\":" + String(decoding: json, as: UTF8.self) + ",\"t\":\"state\"}"
    }

    private func send(_ object: [String: Any], to ids: [UUID]) {
        guard let server, !ids.isEmpty, let data = Self.json(object) else { return }
        let text = String(decoding: data, as: UTF8.self)
        for id in ids { server.send(text, to: id) }
    }

    private static func json(_ object: Any) -> Data? {
        guard JSONSerialization.isValidJSONObject(object) else { return nil }
        return try? JSONSerialization.data(withJSONObject: object, options: [.sortedKeys, .withoutEscapingSlashes])
    }

    // MARK: LCD frames

    private func frameChanged(_ image: NSImage?) {
        frameGeneration += 1
        latestFrame = nil
        guard let image, !readyClients.isEmpty,
              let cgImage = image.cgImage(forProposedRect: nil, context: nil, hints: nil) else { return }
        encodeFrame(cgImage, frameGeneration)
    }

    /// JPEG off the main thread; while one is being encoded only the newest waiting frame is kept.
    private func encodeFrame(_ image: CGImage, _ generation: Int) {
        guard !encoding else { waitingImage = (image, generation); return }
        encoding = true
        encoder.async { [weak self] in
            let jpeg = Self.encode(image, type: UTType.jpeg, quality: 0.9)
            DispatchQueue.main.async {
                guard let self else { return }
                self.encoding = false
                if let jpeg, generation == self.frameGeneration, let server = self.server {
                    var payload = Data([1])
                    payload.append(jpeg)
                    self.latestFrame = payload
                    for id in self.readyClients { server.sendFrame(payload, to: id) }
                }
                if let next = self.waitingImage {
                    self.waitingImage = nil
                    if next.generation == self.frameGeneration { self.encodeFrame(next.image, next.generation) }
                }
            }
        }
    }

    private static func encode(_ image: CGImage, type: UTType, quality: Double?) -> Data? {
        let data = NSMutableData()
        guard let destination = CGImageDestinationCreateWithData(data, type.identifier as CFString, 1, nil) else { return nil }
        let options = quality.map { [kCGImageDestinationLossyCompressionQuality: $0] as CFDictionary }
        CGImageDestinationAddImage(destination, image, options)
        guard CGImageDestinationFinalize(destination) else { return nil }
        return data as Data
    }

    // MARK: Slices

    private func encodeSlice(_ name: String) -> Data? {
        let slice: [String: Any]
        switch name {
        case "camera": slice = cameraSlice()
        case "inspector": slice = inspectorSlice()
        case "shell": slice = ["connected": camera.shell.connected, "busy": Self.value(camera.shell.busy)]
        case "apps":
            let apps = camera.apps
            slice = ["packages": apps.packages.map { ["id": $0.id, "path": $0.path, "system": $0.system] },
                     "status": apps.status, "working": apps.working, "progress": Self.number(apps.progress)]
        case "push": slice = ["status": Self.value(pushStatus), "progress": Self.number(pushProgress)]
        case "studio": slice = studioSlice()
        default: return nil
        }
        return Self.json(slice)
    }

    private static func value<T>(_ value: T?) -> Any { value.map { $0 as Any } ?? NSNull() }
    private static func number(_ value: Double?) -> Any { value.map(number) ?? NSNull() }
    private static func number(_ value: Double) -> Any { value.isFinite ? value : NSNull() }

    private static let isoDate = ISO8601DateFormatter()

    private func cameraSlice() -> [String: Any] {
        let c = camera
        return [
            "status": c.status, "powerOn": c.powerOn, "ready": c.ready, "starting": c.starting, "idleSleep": c.idleSleep,
            "importing": c.inspector.importing,
            "mode": c.mode, "modes": c.modes.map { [$0.0, $0.1] as [Any] },
            "angle": c.angle.rawValue, "dialRotation": Self.number(c.dialRotation),
            "wheelRotation": Self.number(c.wheelRotation), "modeRotation": Self.number(c.modeRotation),
            "collarPreview": Self.number(c.collarPreview), "pressed": c.pressed.sorted(),
            "focusLocked": c.focusLocked, "focusHeld": c.focusHeld, "viewfinderOnly": c.viewfinderOnly,
            "shortcutsVisible": c.shortcutsVisible,
            "controlNotice": Self.value(c.controlNotice), "sequenceRunning": Self.value(c.sequenceRunning),
            "hasFrame": c.frame != nil,
            "lcdRate": c.lcdRate.rawValue, "lcdScaling": c.lcdScaling.rawValue, "gpuThreads": c.gpuThreads,
            "speaker": c.speaker, "keepAwake": c.keepAwake, "lens": c.virtualLensAttached, "freeze": c.freezeOnGuestFault,
            "mmioTrace": c.mmioTrace, "serialConsole": c.serialConsole,
            "bootMode": c.bootMode == .updater ? "updater" : "normal",
            "gdbTCPPort": Self.value(c.gdbTCPPort), "gdbSocketPath": c.gdbSocketPath,
            "card": Self.value(c.cardURL?.lastPathComponent), "cardImages": cardImages(), "cardError": Self.value(c.cardError),
            "inputPhotoName": Self.value(c.inputPhotoName), "inputPhotoError": Self.value(c.inputPhotoError),
            "folder": c.folder.path,
            "checkpoints": c.checkpoints.map { ["id": $0.id, "name": $0.name, "date": Self.isoDate.string(from: $0.date),
                                                 "card": Self.value($0.card)] },
            "sequences": TestSequence.all.map { ["name": $0.name, "steps": $0.steps.count] },
            "web": ["lan": lan, "port": effectivePort],
        ]
    }

    /// Raw SD images in the data folder (refreshed at most every 2 s, and after card actions).
    private func cardImages() -> [String] {
        let now = ProcessInfo.processInfo.systemUptime
        if now - cardImagesTime > 2 {
            cardImagesTime = now
            let names = (try? FileManager.default.contentsOfDirectory(atPath: camera.folder.path)) ?? []
            cardImagesCache = names.filter { !$0.hasPrefix(".") && ($0 as NSString).pathExtension.lowercased() == "img" }
                .sorted { $0.localizedStandardCompare($1) == .orderedAscending }
        }
        return cardImagesCache
    }

    private static func hex(_ bytes: Data) -> String {
        bytes.prefix(24).map { String(format: "%02X", $0) }.joined(separator: " ") + (bytes.count > 24 ? " …" : "")
    }

    private func inspectorSlice() -> [String: Any] {
        let inspector = camera.inspector
        let s = inspector.sample
        let gpu: Any = s.gpu.map { ["busy": Self.number($0.busy), "draws": Self.number($0.draws),
                                    "megapixels": Self.number($0.megapixels), "lists": Self.number($0.lists),
                                    "fills": Self.number($0.fills)] } ?? NSNull()
        let sample: [String: Any] = [
            "state": s.state, "hostCPU": Self.number(s.hostCPU), "residentBytes": s.residentBytes,
            "cores": s.cores.map { ["id": $0.id, "utilization": Self.number($0.utilization)] },
            "gpu": gpu, "mmio": s.mmio.map { ["name": $0.name, "rate": Self.number($0.rate)] },
            "lcd": s.lcd, "lcdFPS": Self.number(s.lcdFPS), "nandReads": s.nandReads, "nandWrites": s.nandWrites,
            "nandLast": s.nandLast, "sdActivity": s.sdActivity,
        ]
        return [
            "sample": sample, "bootMilestone": inspector.bootMilestone, "bootFault": Self.value(inspector.bootFault),
            "imageStatus": inspector.imageStatus, "importing": inspector.importing,
            "firmwareChecks": inspector.firmwareChecks.map { ["name": $0.name, "detail": $0.detail, "result": $0.result.rawValue] },
            "partitions": inspector.partitions.map(Self.partition),
            "backupStatus": inspector.backupStatus,
            "changes": inspector.changes.map { ["property": $0.property, "previous": Self.hex($0.previous),
                                                "current": Self.hex($0.current)] },
            "dfeStatus": inspector.dfeStatus,
        ]
    }

    private static func partition(_ partition: FirmwarePartition) -> [String: Any] {
        ["number": partition.number, "name": partition.name, "offset": partition.offset, "capacity": partition.capacity]
    }

    private func studioSlice() -> [String: Any] {
        let studio = camera.nandStudio
        let changed = { (item: NANDItem) in studio.changedFiles.contains("\(studio.partition):\(item.path)") }
        let current: Any = studio.current.map { item -> [String: Any] in
            let replaceable = item.kind == .file && (item.lengthOffset != nil || studio.filesystem.hasSuffix("cramfs")) &&
                NANDStudio.allowedFirmware.contains(studio.partition)
            return ["path": item.path, "name": item.name, "kind": item.kind.rawValue, "size": item.size, "uid": item.uid,
                    "gid": item.gid, "mode": item.mode, "canReplace": replaceable, "changed": changed(item)]
        } ?? NSNull()
        let backup: Any = studio.backup.map { ["count": $0.properties.count, "region": $0.region, "protectionID": $0.protectionID] }
            ?? NSNull()
        let filtered = studio.filteredProperties
        let document = studio.backup
        let properties = filtered.prefix(2000).map { property -> [String: Any] in
            let value = document?.value(property)?.prefix(8).map { String(format: "%02X", $0) }.joined(separator: " ")
            return ["id": property.id, "idLabel": property.idLabel, "label": property.label, "attr": property.attr,
                    "size": property.range?.count ?? 0, "value": value ?? "—"]
        }
        return [
            "base": Self.value(studio.base?.lastPathComponent), "partitions": studio.partitions.map(Self.partition),
            "partition": studio.partition, "location": studio.location, "selected": Self.value(studio.selected),
            "filesystem": studio.filesystem, "message": studio.message, "busy": studio.busy, "preview": studio.preview,
            "pane": studio.pane.rawValue, "asHex": studio.asHex,
            "children": studio.children.map { ["path": $0.path, "name": $0.name, "kind": $0.kind.rawValue, "size": $0.size,
                                               "changed": changed($0)] },
            "current": current, "stagedCount": studio.staged.count,
            "firmwareCanApply": studio.firmwareCanApply, "virtualSettingsCanApply": studio.virtualSettingsCanApply,
            "findings": studio.findings.map { ["title": $0.title, "detail": $0.detail, "result": $0.result.rawValue] },
            "shellLines": studio.shellLines, "propertySearch": studio.propertySearch, "modifiedOnly": studio.modifiedOnly,
            "selectedProperty": Self.value(studio.selectedProperty), "hexEdit": studio.hexEdit,
            "backup": backup, "properties": properties, "propertiesTotal": filtered.count,
        ]
    }

    // MARK: Actions

    private struct Params {
        let raw: [String: Any]

        func has(_ key: String) -> Bool { raw[key] != nil && !(raw[key] is NSNull) }
        func string(_ key: String) throws -> String {
            guard let value = raw[key] as? String else { throw EmulatorError(message: "Missing parameter \(key).") }
            return value
        }
        func optionalString(_ key: String) -> String? { raw[key] as? String }
        func bool(_ key: String) throws -> Bool {
            guard let value = raw[key] as? Bool else { throw EmulatorError(message: "Missing parameter \(key).") }
            return value
        }
        func double(_ key: String) throws -> Double {
            guard let value = (raw[key] as? NSNumber)?.doubleValue, value.isFinite else {
                throw EmulatorError(message: "Missing parameter \(key).")
            }
            return value
        }
        func optionalDouble(_ key: String) -> Double? {
            (raw[key] as? NSNumber).map(\.doubleValue).flatMap { $0.isFinite ? $0 : nil }
        }
        func int(_ key: String) throws -> Int {
            let value = try double(key)
            guard value.rounded() == value, abs(value) < 1e9 else { throw EmulatorError(message: "Parameter \(key) must be a whole number.") }
            return Int(value)
        }
        func optionalInt(_ key: String) -> Int? {
            optionalDouble(key).flatMap { $0.rounded() == $0 && abs($0) < 1e9 ? Int($0) : nil }
        }
    }

    private func act(_ client: UUID, _ message: [String: Any]) {
        let id = message["id"] ?? NSNull()
        let name = message["a"] as? String ?? ""
        let params = Params(raw: message["p"] as? [String: Any] ?? [:])
        let reply = { [weak self] (result: Result<Any?, Error>) in
            guard let self else { return }
            switch result {
            case .success(let value): self.send(["t": "ack", "id": id, "ok": true, "r": value ?? NSNull()], to: [client])
            case .failure(let error): self.send(["t": "ack", "id": id, "ok": false, "e": error.localizedDescription], to: [client])
            }
        }
        if name == "mon.run" {
            guard let line = params.optionalString("line") else {
                reply(.failure(EmulatorError(message: "Missing parameter line.")))
                return
            }
            camera.monitor(line) { text in reply(.success(["text": text])) }
            return
        }
        do { reply(.success(try perform(name, params, client: client))) }
        catch {
            // An action that failed before it took over its upload leaves the folder behind: remove it.
            // (studio.open keeps its folder only when the dump opened, so it is covered as well.)
            if let session = params.optionalString("session"), let uuid = UUID(uuidString: session),
               uuid.uuidString != studioSession?.lastPathComponent {
                removeSession(uploads.appendingPathComponent(uuid.uuidString, isDirectory: true))
            }
            reply(.failure(error))
        }
    }

    private static let codePattern = try! NSRegularExpression(pattern: "^[a-z0-9_-]{1,24}$")

    // swiftlint:disable:next cyclomatic_complexity function_body_length
    private func perform(_ name: String, _ p: Params, client: UUID) throws -> Any? {
        let c = camera
        let studio = c.nandStudio
        switch name {
        // Camera body
        case "cam.tap":
            let code = try p.string("code")
            guard Self.codePattern.firstMatch(in: code, range: NSRange(code.startIndex..., in: code)) != nil else {
                throw EmulatorError(message: "Unknown control \(code).")
            }
            c.tap(code, duration: min(5, max(0.05, p.optionalDouble("duration") ?? 0.30)))
        case "cam.wheel":
            c.turnWheel(try p.int("ticks"), top: (p.raw["top"] as? Bool) ?? false)
        case "cam.dial":
            c.turnControlDial(clockwise: try p.bool("clockwise"))
        case "cam.mode":
            c.setMode(try p.int("value"))
        case "cam.stepMode":
            c.stepMode(try p.int("step"))
        case "cam.power":
            if let on = p.raw["on"] as? Bool { c.setPower(on) } else { c.wakeOrToggle() }
        case "cam.collar":
            c.collarPreview = p.optionalDouble("value")
        case "cam.rotarySuppress":
            c.rotaryClickSuppressedUntil = ProcessInfo.processInfo.systemUptime + 0.15
        case "cam.focusBegin": c.beginFocusPress()
        case "cam.focusEnd": c.endFocusPress()
        case "cam.focusToggle": c.toggleFocusLock()
        case "cam.focusKey": c.setKeyboardFocus(try p.bool("down"))
        case "cam.release": c.releaseTransientControls()
        case "cam.notice": c.controlNotice = p.optionalString("text")

        // View
        case "view.angle":
            guard let angle = CameraAngle(rawValue: try p.string("angle")) else { throw EmulatorError(message: "Unknown view.") }
            c.angle = angle
        case "view.viewfinder": c.viewfinderOnly = try p.bool("on")
        case "view.shortcuts": c.shortcutsVisible = try p.bool("on")

        // Engine
        case "eng.start":
            let navigate = p.optionalString("navigate")
            guard navigate == nil || navigate == "m" || navigate == "p" else { throw EmulatorError(message: "Unknown boot target.") }
            if let mode = p.optionalString("bootMode") { c.bootMode = try Self.bootMode(mode) }
            c.start(thenNavigate: navigate)
        case "eng.softReset": c.softReset()
        case "eng.step": c.stepCPU()
        case "eng.pause": c.setPaused(try p.bool("on"))
        case "eng.powerCut":
            guard c.ready, !c.starting, !c.inspector.importing else { throw EmulatorError(message: "The engine is not running.") }
            c.cutVirtualPower()
        case "eng.gdb":
            if p.has("port") {
                let port = p.optionalInt("port").flatMap { (1024...65535).contains($0) ? $0 : nil } ?? 1234
                c.setGDB(tcpPort: port)
            } else { c.setGDB(tcpPort: nil) }

        // Settings
        case "set.mmioTrace": c.mmioTrace = try p.bool("on")
        case "set.keepAwake": c.keepAwake = try p.bool("on")
        case "set.speaker": c.speaker = try p.bool("on")
        case "set.lens": c.virtualLensAttached = try p.bool("on")
        case "set.freeze": c.freezeOnGuestFault = try p.bool("on")
        case "set.serialConsole": c.serialConsole = try p.bool("on")
        case "set.bootMode": c.bootMode = try Self.bootMode(try p.string("value"))
        case "set.lcdRate":
            guard let rate = LCDRate(rawValue: try p.int("value")) else { throw EmulatorError(message: "Unknown refresh rate.") }
            c.lcdRate = rate
        case "set.lcdScaling":
            guard let scaling = LCDScaling(rawValue: try p.int("value")) else { throw EmulatorError(message: "Unknown scaling.") }
            c.lcdScaling = scaling
        case "set.gpuThreads":
            c.gpuThreads = min(8, max(1, try p.int("value")))

        // Test sequences
        case "seq.run":
            let wanted = try p.string("name")
            guard let sequence = TestSequence.all.first(where: { $0.name == wanted }) else {
                throw EmulatorError(message: "Unknown sequence \(wanted).")
            }
            c.run(sequence)
        case "seq.stop": c.stopSequence()

        // Checkpoints
        case "cp.save":
            let name = (p.optionalString("name") ?? "").trimmingCharacters(in: .whitespaces)
            c.saveCheckpoint(named: name.isEmpty ? Checkpoint.defaultName() : name)
        case "cp.restore":
            c.restoreCheckpoint(try checkpoint(p), confirmed: true)
        case "cp.delete":
            c.deleteCheckpoint(try checkpoint(p))
        case "cp.reload":
            c.reloadCheckpoints()

        // Card
        case "card.create":
            cardImagesTime = -.infinity
            c.createCard()
        case "card.insert":
            let wanted = try p.string("name")
            cardImagesTime = -.infinity
            guard cardImages().contains(wanted) else { throw EmulatorError(message: "\(wanted) is not a card image in the data folder.") }
            do { try c.insertCard(named: wanted) } catch { c.cardError = error.localizedDescription }
        case "card.eject":
            c.ejectCard()
        case "card.list":
            return try cardListing(p.optionalString("path") ?? "")
        case "card.inject":
            guard c.cardURL != nil else { throw EmulatorError(message: "No card inserted.") }
            guard !c.starting, !c.inspector.importing else { throw EmulatorError(message: "The camera is busy.") }
            let folder = try sessionFolder(p)
            let items = sessionItems(folder)
            guard !items.isEmpty else { throw EmulatorError(message: "The upload is empty.") }
            let directory = (p.optionalString("directory") ?? "").split(separator: "/").map(String.init)
                .filter { !$0.isEmpty && $0 != "." && $0 != ".." }.joined(separator: "/")
            c.injectFiles(items, into: directory) { [weak self] in self?.removeSession(folder) }

        // Live-view photo
        case "photo.set":
            let folder = try sessionFolder(p)
            let file = try singleFile(folder)
            guard !c.starting, !c.inspector.importing else { removeSession(folder); throw EmulatorError(message: "The camera is busy.") }
            c.useInputPhoto(file)
            removeSession(folder)
        case "photo.clear":
            c.setInputPhoto(nil)

        // Apps
        case "apps.refresh": c.apps.refresh(c.shell)
        case "apps.launch": c.apps.launch(try package(p), c.shell)
        case "apps.stop": c.apps.stop(try package(p), c.shell)
        case "apps.uninstall":
            let package = try package(p)
            guard !package.system else { throw EmulatorError(message: "System packages cannot be uninstalled.") }
            c.apps.uninstall(package, c.shell, confirmed: true)
        case "apps.install":
            let folder = try sessionFolder(p)
            defer { removeSession(folder) }
            guard let apk = allFiles(folder).first(where: { $0.pathExtension.lowercased() == "apk" }) else {
                throw EmulatorError(message: "The upload has no .apk file.")
            }
            c.apps.install(apk, c.shell)

        // NAND
        case "nand.import":
            let folder = try sessionFolder(p)
            let file = try singleFile(folder)
            c.importNAND(from: file) { [weak self] in self?.removeSession(folder) }
        case "nand.reset":
            c.resetVirtualNAND()
        case "nand.canApplyPartitions":
            // Native choosePartitions checks this before it opens the panel.
            guard c.logicalSnapshot != nil else {
                c.inspector.imageStatus = "Import a full logical NAND dump before applying individual partitions."
                return false
            }
            return true
        case "nand.partitions":
            let folder = try sessionFolder(p)
            let items = sessionItems(folder)
            let source = items.count == 1 ? items[0] : folder
            c.applyPartitions(from: source) { [weak self] in self?.removeSession(folder) }
        case "nand.push":
            guard pushProgress == nil else { throw EmulatorError(message: "A push is already running.") }
            guard c.shell.connected, c.powerOn else { throw EmulatorError(message: "The guest shell is not connected.") }
            let folder = try sessionFolder(p)
            defer { removeSession(folder) }
            let file = try singleFile(folder)
            let data = try Data(contentsOf: file)
            push(data, name: file.lastPathComponent)

        // Shell
        case "shell.type": c.shell.type(Data(try p.string("text").utf8))
        case "shell.jobControl":
            guard c.shell.connected, c.shell.busy == nil else { throw EmulatorError(message: "The shell is not available.") }
            c.shell.type(Data("exec busybox getty -n -l /bin/ash 115200 ttyAM1\r".utf8))
        case "shell.interrupt": c.shell.type(Data([3]))
        case "shell.clear": c.shell.terminal.clear()

        // Logs
        case "logs.clear":
            guard let sources = p.raw["sources"] as? [String] else { throw EmulatorError(message: "Missing parameter sources.") }
            c.inspector.lines.removeAll { sources.contains($0.source) }
            forceLogReset = true
            scheduleFlush()

        // NAND Studio
        case "studio.openImported":
            guard c.openImportedNANDInStudio(choosing: false) else {
                throw EmulatorError(message: "No logical NAND dump has been imported. Open a dump file instead.")
            }
            releaseStudioSession()
        case "studio.open":
            let folder = try sessionFolder(p)
            let file = try singleFile(folder)
            studio.open(file)
            if studio.base == file {
                releaseStudioSession()
                studioSession = folder
            } else { removeSession(folder) }
        case "studio.load": studio.load(try p.int("partition"))
        case "studio.navigate":
            let path = try p.string("path")
            guard let item = studio.entries.first(where: { $0.path == path }) else { throw EmulatorError(message: "No such folder.") }
            studio.navigate(item)
        case "studio.up": studio.up()
        case "studio.revert": studio.revertSelected()
        case "studio.discard": studio.discard()
        case "studio.select":
            studio.selected = p.optionalString("path")
            studio.updatePreview()
        case "studio.hex":
            studio.asHex = try p.bool("on")
            studio.updatePreview()
        case "studio.pane":
            guard let pane = NANDStudio.Pane(rawValue: try p.string("name")) else { throw EmulatorError(message: "Unknown pane.") }
            studio.pane = pane
        case "studio.replace":
            let folder = try sessionFolder(p)
            defer { removeSession(folder) }
            studio.patchSelected(from: try singleFile(folder))
        case "studio.drop":
            let folder = try sessionFolder(p)
            defer { removeSession(folder) }
            _ = studio.acceptDrop(allFiles(folder))
        case "studio.command":
            studio.command = try p.string("text")
            studio.submitCommand(panels: false)
        case "studio.propSearch": studio.propertySearch = try p.string("text")
        case "studio.modifiedOnly": studio.modifiedOnly = try p.bool("on")
        case "studio.propSelect":
            let value = p.optionalDouble("id")
            guard value.map({ $0 >= 0 && $0 <= Double(UInt32.max) && $0.rounded() == $0 }) ?? true else {
                throw EmulatorError(message: "Unknown property.")
            }
            studio.selectedProperty = value.map { UInt32($0) }
            studio.propertySelectionChanged()
        case "studio.hexEdit": studio.hexEdit = try p.string("text")
        case "studio.propStage": studio.editProperty(revert: false)
        case "studio.propRevert": studio.editProperty(revert: true)
        case "studio.apply": c.applyStudio(virtualSettings: try p.bool("virtual"))
        case "studio.telemetry":
            let on = try p.bool("on")
            clients[client]?.studioTelemetry = on
            c.setTelemetry("web-studio", active: clients.values.contains { $0.studioTelemetry })

        default:
            throw EmulatorError(message: "Unknown action \(name).")
        }
        return nil
    }

    private static func bootMode(_ value: String) throws -> Camera.BootMode {
        switch value {
        case "normal": return .normal
        case "updater": return .updater
        default: throw EmulatorError(message: "Unknown boot mode.")
        }
    }

    private func checkpoint(_ p: Params) throws -> Checkpoint {
        let id = try p.string("id")
        guard let checkpoint = camera.checkpoints.first(where: { $0.id == id }) else {
            throw EmulatorError(message: "The checkpoint no longer exists.")
        }
        return checkpoint
    }

    private func package(_ p: Params) throws -> AppManager.Package {
        let id = try p.string("id")
        guard let package = camera.apps.packages.first(where: { $0.id == id }) else {
            throw EmulatorError(message: "\(id) is not in the package list.")
        }
        return package
    }

    private func cardListing(_ path: String) throws -> [String: Any] {
        guard let url = camera.cardURL else { throw EmulatorError(message: "Insert a card to browse it.") }
        let volume: SDCardVolume
        do { volume = try SDCardVolume(image: url) } catch {
            throw EmulatorError(message: "The image has no FAT volume this browser can read, or the camera is writing it. Refresh to try again.")
        }
        let directory = path == "/" ? "" : path
        return ["entries": volume.children(of: directory).map {
            ["path": $0.path, "name": $0.name, "kind": $0.kind.rawValue, "size": $0.size] as [String: Any]
        }]
    }

    /// NAND tab › Push File to Guest…, as in ToolsDock.pushBinary.
    private func push(_ data: Data, name: String) {
        let target = "/android/a6k/" + name.replacingOccurrences(of: " ", with: "_")
        pushProgress = 0
        pushStatus = "Uploading \(name)…"
        camera.shell.push(data, to: target, executable: true, title: "Uploading \(name)",
                          progress: { [weak self] in self?.pushProgress = $0 }) { [weak self] result in
            guard let self else { return }
            self.pushProgress = nil
            switch result {
            case .success: self.pushStatus = "\(target) is in place (\(data.count.formatted()) bytes, MD5 checked)."
            case .failure(let error): self.pushStatus = error.localizedDescription
            }
        }
    }

    // MARK: Upload sessions

    private func sessionFolder(_ p: Params) throws -> URL {
        guard let uuid = UUID(uuidString: try p.string("session")) else { throw EmulatorError(message: "Unknown upload.") }
        let folder = uploads.appendingPathComponent(uuid.uuidString, isDirectory: true)
        var directory: ObjCBool = false
        guard FileManager.default.fileExists(atPath: folder.path, isDirectory: &directory), directory.boolValue else {
            throw EmulatorError(message: "The upload is missing. Choose the file again.")
        }
        return folder
    }

    /// Top-level items of an upload (finished files and folders only).
    private func sessionItems(_ folder: URL) -> [URL] {
        ((try? FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)) ?? [])
            .filter { !$0.lastPathComponent.hasPrefix(".") }
            .sorted { $0.lastPathComponent.localizedStandardCompare($1.lastPathComponent) == .orderedAscending }
    }

    /// Every regular file of an upload, in path order.
    private func allFiles(_ folder: URL) -> [URL] {
        let enumerator = FileManager.default.enumerator(at: folder, includingPropertiesForKeys: [.isRegularFileKey],
                                                        options: [.skipsHiddenFiles])
        var files: [URL] = []
        while let url = enumerator?.nextObject() as? URL {
            if (try? url.resourceValues(forKeys: [.isRegularFileKey]))?.isRegularFile == true { files.append(url) }
        }
        return files.sorted { $0.path < $1.path }
    }

    private func singleFile(_ folder: URL) throws -> URL {
        guard let file = allFiles(folder).first else { throw EmulatorError(message: "The upload is empty.") }
        return file
    }

    private func removeSession(_ folder: URL) {
        guard folder.deletingLastPathComponent().standardizedFileURL == uploads.standardizedFileURL else { return }
        try? FileManager.default.removeItem(at: folder)
    }

    private func releaseStudioSession() {
        if let studioSession { removeSession(studioSession) }
        studioSession = nil
    }
}

// MARK: Settings › Web

struct WebSettings: View {
    @ObservedObject var web: WebBridge
    @State private var portText = ""
    @State private var portError: String?

    var body: some View {
        Form {
            Section("Web interface") {
                Toggle("Web interface", isOn: $web.enabled)
                LabeledContent("Port") {
                    TextField("8611", text: $portText)
                        .multilineTextAlignment(.trailing).frame(width: 80)
                        .onSubmit(commitPort)
                        .disabled(web.portOverride != nil)
                }
                Toggle("Allow other devices on this network", isOn: $web.lan)
                Text(web.lan
                     ? "Any device on this network that has the link can use the camera, type into its root shell and send QEMU monitor commands, which run programs as you. The connection is plain HTTP: anyone who can watch the network traffic sees the access key and everything you do. Use it only on a network you trust and turn it off when you do not need it."
                     : "Only this Mac can open the page. The page controls the camera, its root shell and the QEMU monitor.")
                    .font(.caption).foregroundStyle(web.lan ? Color.orange : Color.secondary)
                if let portError { Text(portError).font(.caption).foregroundStyle(.red) }
                if web.launchOverride || web.portOverride != nil {
                    Text([web.launchOverride ? "--web or A6K_WEB=1 turns the server on for this run." : nil,
                          web.portOverride.map { "A6K_WEB_PORT sets port \($0) for this run." }]
                        .compactMap { $0 }.joined(separator: " "))
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
            Section("Link") {
                LabeledContent("Status", value: status)
                Text(web.lan ? web.networkLink : web.localLink)
                    .font(.system(size: 11, design: .monospaced)).textSelection(.enabled)
                    .lineLimit(2).truncationMode(.middle)
                HStack {
                    Button("Copy Link") { web.copyLink() }
                    Button("Open in Browser") { web.openInBrowser() }
                    Spacer()
                    Button("New Access Key") { web.newAccessKey() }
                }
                Text("The link carries the access key. A browser that opened it once stays signed in; New Access Key signs every browser out.")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
        .formStyle(.grouped)
        .onAppear { portText = String(web.effectivePort) }
    }

    private var status: String {
        if web.running {
            let clients = web.clientCount == 1 ? "1 browser" : "\(web.clientCount) browsers"
            return "Running on \(web.lan ? "all interfaces" : "127.0.0.1"):\(web.effectivePort) · \(clients)"
        }
        if let problem = web.problem { return problem }
        return web.active ? "Starting…" : "Off"
    }

    private func commitPort() {
        let value = Int(portText.trimmingCharacters(in: .whitespaces))
        if let value, web.setPort(value) {
            portError = nil
            portText = String(web.effectivePort)
        } else {
            portError = "Choose a port between 1024 and 65535."
            portText = String(web.port)
        }
    }
}
