import AppKit
import ImageIO
import UniformTypeIdentifiers
import SwiftUI

enum AppInfo {
    static let name = "A6K Emulator"
    static let dataFolder = "A6K Emulator"
    /// Names used before the app was renamed; their data is moved on first launch.
    static let legacyDataFolder = "Alpha 6000 Emulator"
    static let legacyDefaults = "local.sonya6000.emulator"

    /// Move the data folder and settings of the old app name (call before Camera is created).
    static func migrateLegacyData() {
        let fm = FileManager.default
        let base = fm.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        let current = base.appendingPathComponent(dataFolder, isDirectory: true)
        let legacy = base.appendingPathComponent(legacyDataFolder, isDirectory: true)
        if !fm.fileExists(atPath: current.path), fm.fileExists(atPath: legacy.path) {
            try? fm.moveItem(at: legacy, to: current)
        }
        let defaults = UserDefaults.standard
        if defaults.object(forKey: "migratedLegacySettings") == nil {
            if let old = defaults.persistentDomain(forName: legacyDefaults) {
                for key in ["sdImage", "lcdRate", "inputPhotoName", "cleanNAND", "logicalNAND"] {
                    if let value = old[key], defaults.object(forKey: key) == nil { defaults.set(value, forKey: key) }
                }
            }
            defaults.set(true, forKey: "migratedLegacySettings")
        }
        // A card inside the old data folder moved with it.
        if let card = defaults.string(forKey: "sdImage"), card.hasPrefix(legacy.path + "/") {
            defaults.set(current.path + card.dropFirst(legacy.path.count), forKey: "sdImage")
        }
    }
}

/// How the 640x480 LCD frame is scaled up in the window.
enum LCDScaling: Int, CaseIterable {
    case smooth = 0
    case sharp = 1

    var label: String { self == .smooth ? "Smooth" : "Sharp pixels" }
    var interpolation: Image.Interpolation { self == .smooth ? .medium : .none }
}

struct EmulatorError: LocalizedError {
    let message: String
    var errorDescription: String? { message }
}

private final class QMP {
    let process = Process()
    private let input = Pipe()
    private let output = Pipe()
    private var buffer = Data()

    init(binary: URL, arguments: [String], log: FileHandle, environment: [String: String] = [:]) throws {
        process.executableURL = binary
        process.arguments = arguments + ["-qmp", "stdio"]
        if !environment.isEmpty {
            process.environment = ProcessInfo.processInfo.environment.merging(environment) { $1 }
        }
        process.standardInput = input
        process.standardOutput = output
        process.standardError = log
        try process.run()
        do {
            _ = try read()
            _ = try send("qmp_capabilities")
        } catch {
            if process.isRunning { process.terminate() }
            throw error
        }
    }

    private func read() throws -> [String: Any] {
        while true {
            if let newline = buffer.firstIndex(of: 10) {
                let line = Data(buffer[..<newline])
                buffer.removeSubrange(...newline)
                if let message = try? JSONSerialization.jsonObject(with: line) as? [String: Any] {
                    return message
                }
            } else {
                let handle = output.fileHandleForReading
                var descriptor = pollfd(fd: handle.fileDescriptor, events: Int16(POLLIN), revents: 0)
                guard poll(&descriptor, 1, 8000) > 0 else {
                    throw EmulatorError(message: "The emulator stopped responding.")
                }
                let chunk = handle.availableData
                guard !chunk.isEmpty else { throw EmulatorError(message: "The emulator stopped. See Emulator.log in its data folder.") }
                buffer.append(chunk)
            }
        }
    }

    @discardableResult
    func send(_ command: String, _ arguments: [String: Any] = [:]) throws -> Any? {
        var message = try JSONSerialization.data(withJSONObject: ["execute": command, "arguments": arguments])
        message.append(10)
        try input.fileHandleForWriting.write(contentsOf: message)
        while true {
            let response = try read()
            if let error = response["error"] as? [String: Any] {
                throw EmulatorError(message: error["desc"] as? String ?? "The emulator rejected the command.")
            }
            if let result = response["return"] { return result }
        }
    }
}

enum LCDRate: Int, CaseIterable {
    case low = 4
    case balanced = 8
    case smooth = 15

    var label: String {
        switch self {
        case .low: return "Low overhead (4 fps)"
        case .balanced: return "Balanced (8 fps)"
        case .smooth: return "Smooth (15 fps)"
        }
    }
}

final class Camera: ObservableObject {
    enum BootMode: String, CaseIterable {
        case normal = "Normal Boot"
        case updater = "Firmware Updater Mode"
    }

    let inspector = InspectorModel()
    let nandStudio = NANDStudio()
    @Published private(set) var inputPhotoName = UserDefaults.standard.string(forKey: "inputPhotoName")
    @Published private(set) var inputPhotoError: String?
    private var inputPhotoFile: URL { folder.appendingPathComponent("Live View.pgm") }
    /// Colour copy of the chosen photo, cropped to the sensor's 3:2. QEMU's still codec renders shots from it.
    private var stillPhotoFile: URL { folder.appendingPathComponent("Still.ppm") }

    func chooseInputPhoto() {
        let picker = NSOpenPanel()
        picker.allowedContentTypes = [.image]
        guard picker.runModal() == .OK, let url = picker.url else { return }
        useInputPhoto(url)
    }

    /// Make the photo at `url` the live-view input (and the colour source of stills), then restart.
    func useInputPhoto(_ url: URL) {
        do {
            guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
                  let image = CGImageSourceCreateThumbnailAtIndex(source, 0, [
                    kCGImageSourceCreateThumbnailFromImageAlways: true,
                    kCGImageSourceCreateThumbnailWithTransform: true,
                    kCGImageSourceThumbnailMaxPixelSize: 2048
                  ] as CFDictionary) else { throw EmulatorError(message: "Could not read this photo.") }
            let width = 1024, height = 516
            guard let canvas = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8,
                                         bytesPerRow: width, space: CGColorSpaceCreateDeviceGray(),
                                         bitmapInfo: CGImageAlphaInfo.none.rawValue), let pixels = canvas.data
            else { throw EmulatorError(message: "Could not prepare the live-view image.") }
            // QEMU displays the plane on a 16:9 panel. Fit the original photo within it.
            let ratio = Double(image.width) / Double(image.height)
            let w = Double(width) * min(1, ratio / (16.0 / 9))
            let h = Double(height) * min(1, (16.0 / 9) / ratio)
            canvas.draw(image, in: CGRect(x: (Double(width)-w)/2, y: (Double(height)-h)/2, width: w, height: h))
            var data = Data("P5\n1024 516\n255\n".utf8)
            data.append(pixels.assumingMemoryBound(to: UInt8.self), count: width * height)
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try data.write(to: inputPhotoFile, options: .atomic)
            try Self.stillSource(from: image).write(to: stillPhotoFile, options: .atomic)
            setInputPhoto(url.lastPathComponent)
        } catch { inputPhotoError = error.localizedDescription }
    }

    /// A 1536x1024 binary PPM with the photo filling the 3:2 frame.
    private static func stillSource(from image: CGImage) throws -> Data {
        let width = 1536, height = 1024
        guard let canvas = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8,
                                     bytesPerRow: width * 4, space: CGColorSpaceCreateDeviceRGB(),
                                     bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue), let pixels = canvas.data
        else { throw EmulatorError(message: "Could not prepare the still image.") }
        let scale = max(Double(width) / Double(image.width), Double(height) / Double(image.height))
        let w = Double(image.width) * scale, h = Double(image.height) * scale
        canvas.draw(image, in: CGRect(x: (Double(width) - w) / 2, y: (Double(height) - h) / 2, width: w, height: h))
        let rgba = pixels.assumingMemoryBound(to: UInt8.self)
        var data = Data("P6\n\(width) \(height)\n255\n".utf8)
        data.reserveCapacity(data.count + width * height * 3)
        for i in 0..<(width * height) { data.append(rgba + i * 4, count: 3) }
        return data
    }

    /// The current LCD frame at the panel's 16:9 shape (the 640x480 frame has wide pixels).
    func lcdImage() -> NSImage? {
        guard let frame, let source = frame.cgImage(forProposedRect: nil, context: nil, hints: nil),
              let context = CGContext(data: nil, width: 1280, height: 720, bitsPerComponent: 8, bytesPerRow: 0,
                                      space: CGColorSpaceCreateDeviceRGB(),
                                      bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return nil }
        context.interpolationQuality = .high
        context.draw(source, in: CGRect(x: 0, y: 0, width: 1280, height: 720))
        return context.makeImage().map { NSImage(cgImage: $0, size: NSSize(width: 1280, height: 720)) }
    }

    /// Save the LCD to ~/Pictures/A6K Emulator as a PNG.
    func saveScreenshot() {
        guard powerOn, let image = lcdImage(), let tiff = image.tiffRepresentation,
              let png = NSBitmapImageRep(data: tiff)?.representation(using: .png, properties: [:]) else {
            controlNotice = "Nothing on the LCD to save."
            return
        }
        let formatter = DateFormatter()
        formatter.dateFormat = "yyyy-MM-dd 'at' HH.mm.ss"
        let folder = FileManager.default.urls(for: .picturesDirectory, in: .userDomainMask)[0]
            .appendingPathComponent(AppInfo.name, isDirectory: true)
        let url = folder.appendingPathComponent("LCD \(formatter.string(from: Date())).png")
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
            try png.write(to: url, options: .atomic)
            controlNotice = "Saved \(url.lastPathComponent) to Pictures › \(AppInfo.name)"
        } catch { controlNotice = "Could not save the screenshot: \(error.localizedDescription)" }
    }

    func copyScreenshot() {
        guard powerOn, let image = lcdImage() else { controlNotice = "Nothing on the LCD to copy."; return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.writeObjects([image])
        controlNotice = "Copied the LCD image."
    }

    func setInputPhoto(_ name: String?) {
        inputPhotoName = name
        UserDefaults.standard.set(name, forKey: "inputPhotoName")
        inputPhotoError = nil
        if powerOn { start() }
    }

    @Published var virtualLensAttached = false
    @Published var freezeOnGuestFault = true {
        didSet {
            let enabled = freezeOnGuestFault
            queue.async { self.monitorGuestFaults = enabled }
        }
    }
    private var monitorGuestFaults = true
    private var faultFrozen = false
    private var hasBootFrame = false
    private var nextFaultSample = DispatchTime.now()
    @Published var bootMode = BootMode.normal
    /// Root shell on UART2 (kernel console=ttyAM1); applies on the next start.
    @Published var serialConsole = UserDefaults.standard.object(forKey: "guestShell") as? Bool ?? true {
        didSet { UserDefaults.standard.set(serialConsole, forKey: "guestShell") }
    }
    /// Presses the (unconnected) flash pop-up button every 30 s so the firmware's idle power save never starts.
    @Published var keepAwake = UserDefaults.standard.bool(forKey: "keepAwake") {
        didSet {
            UserDefaults.standard.set(keepAwake, forKey: "keepAwake")
            let on = keepAwake
            queue.async { self.holdAwake = on; self.nextAwakePress = .now() + .seconds(5) }
        }
    }
    private var holdAwake = UserDefaults.standard.bool(forKey: "keepAwake")
    private var nextAwakePress = DispatchTime.now() + .seconds(20)
    let shell = GuestShell()
    let apps = AppManager()
    /// The web interface (server and bridge). It runs when Settings › Web, --web or A6K_WEB=1 turns it on.
    private(set) lazy var web = WebBridge(camera: self)
    /// The app's one camera, for events that arrive outside the view tree (files opened with the app).
    static weak var current: Camera?
    @Published var checkpoints: [Checkpoint] = []
    @Published var sequenceRunning: String?
    @Published var mmioTrace = false {
        didSet { let on = mmioTrace; queue.async { self.applyTrace(on) } }
    }
    /// TCP port of the GDB stub while it is offered on TCP instead of the private socket.
    @Published var gdbTCPPort: Int?
    @Published private(set) var gdbSocketPath = ""
    private var gdbGeneration = 0
    private var telemetryClients: Set<String> = []
    private var gpuCounters: [String: UInt64] = [:]
    private var lastAndroidKey: UInt64 = 0
    private var sequenceToken = UUID()
    @Published var frame: NSImage?
    @Published var status = "Starting"
    @Published var ready = false
    @Published var mode = 3
    @Published var angle: CameraAngle = .rear {
        didSet { controlNotice = nil; hoveredPhysicalControl = "" }
    }
    @Published var controlNotice: String?
    @Published private(set) var dialRotation = 0.0
    @Published private(set) var wheelRotation = 0.0
    @Published private(set) var modeRotation = -73.0
    private static let modeDetents: [Int: Double] = [1: -2, 2: -42, 3: -73, 5: -104, 4: -144,
                                                     6: -179, 7: 142, 10: 106, 8: 70, 11: 28]
    @Published private(set) var powerOn = true
    @Published private(set) var idleSleep = false
    @Published private(set) var focusLocked = false
    @Published private(set) var focusHeld = false
    @Published var viewfinderOnly = false
    @Published var shortcutsVisible = false
    @Published var collarPreview: Double?
    @Published var hoveredPhysicalControl = ""
    var rotaryClickSuppressedUntil = 0.0
    var allowsRotaryClick: Bool { ProcessInfo.processInfo.systemUptime >= rotaryClickSuppressedUntil }
    @Published private(set) var pressed: Set<String> = []
    private var focusPressStarted: TimeInterval?
    private var keyboardFocus = false
    private var focusInput = false
    private var guestFocusDown = false
    // Access these alongside QMP and its framebuffer on the emulation queue.
    private static let blackPanel = Data("P6\n640 480\n255\n".utf8) + Data(count: 640 * 480 * 3)
    private var pendingNavigation = UUID()
    private var pressedTokens: [String: UUID] = [:]
    private var shutdownRequested = false
    let modes: [(Int, String)] = [(1,"Intelligent Auto"), (2,"Superior Auto"), (3,"P"), (4,"S"), (5,"A"), (6,"M"), (7,"MR"), (8,"Sweep Panorama"), (10,"Movie"), (11,"SCN")]
    @Published var lcdRate = LCDRate(rawValue: UserDefaults.standard.integer(forKey: "lcdRate")) ?? .balanced {
        didSet {
            UserDefaults.standard.set(lcdRate.rawValue, forKey: "lcdRate")
            let rate = lcdRate
            queue.async { self.scheduleRefresh(rate) }
        }
    }
    @Published var lcdScaling = LCDScaling(rawValue: UserDefaults.standard.integer(forKey: "lcdScaling")) ?? .smooth {
        didSet { UserDefaults.standard.set(lcdScaling.rawValue, forKey: "lcdScaling") }
    }
    /// Host threads that shade large GPU draws (QEMU A6K_GPU_THREADS); applies on the next start.
    @Published var gpuThreads = UserDefaults.standard.object(forKey: "gpuThreads") as? Int ?? 4 {
        didSet { UserDefaults.standard.set(gpuThreads, forKey: "gpuThreads") }
    }
    /// Camera speaker through the Mac's sound output. The engine always opens CoreAudio; off mutes the
    /// engine's speaker output at once (QOM /machine/audio muted) while the camera keeps running its sounds.
    @Published var speaker = UserDefaults.standard.object(forKey: "speaker") as? Bool ?? true {
        didSet {
            UserDefaults.standard.set(speaker, forKey: "speaker")
            let muted = !speaker
            queue.async { self.applySpeaker(muted: muted) }
        }
    }

    /// Call on the emulation queue.
    private func applySpeaker(muted: Bool) {
        guard let qmp else { return }
        do {
            try qmp.send("qom-set", ["path": "/machine/audio", "property": "muted", "value": muted])
            if inspectorActive { logInspector("Input", "speaker · \(muted ? "muted" : "on")") }
        } catch { logInspector("Engine", error.localizedDescription) }
    }
    @Published private(set) var cardURL = UserDefaults.standard.string(forKey: "sdImage").map {
        URL(fileURLWithPath: $0)
    }
    @Published var cardError: String?
    @Published private(set) var starting = false
    let folder: URL
    private let queue = DispatchQueue(label: "camera.emulator")
    private let temp = URL(fileURLWithPath: "/tmp", isDirectory: true).appendingPathComponent("A6K-\(UUID().uuidString)", isDirectory: true)
    private let resources = Bundle.main.resourceURL!
    private var qmp: QMP?
    private var timer: DispatchSourceTimer?
    private var fullRateUntil = DispatchTime.now()
    private var lastDisplayPoll = DispatchTime.now()
    private var lastFrame: Data?
    private var lastStatus = ""
    private var displayDeadline: DispatchTime?
    private var displayPhase = "Booting"
    private var canRetryDisplay = true
    private var displayFailure: String?
    private var activeBootMode = BootMode.normal
    private var inspectorActive = false
    private var readings = InspectorSample()
    private var processTelemetry = ProcessTelemetry()
    private var nextTelemetry = DispatchTime.now()
    private var nextBackup = DispatchTime.now()
    private var renderedFrames = 0
    private var lastSampleTime = DispatchTime.now()
    private var logOffsets: [String: UInt64] = [:]
    private var memoryLogBytes: [String: Data] = [:]
    private var seenMemoryLines: [String: Set<String>] = [:]
    private var backupProperties: [UInt32: Data]?
    private var cpuIDs: [Int] = []
    private var cleanSnapshot: URL {
        let selected = UserDefaults.standard.string(forKey: "cleanNAND")
        return selected.map { snapshots.appendingPathComponent($0) } ?? resources.appendingPathComponent("camera.nand")
    }
    var logicalSnapshot: URL? {
        UserDefaults.standard.string(forKey: "logicalNAND").map { snapshots.appendingPathComponent($0) }
    }
    private var snapshots: URL { folder.appendingPathComponent("Snapshots", isDirectory: true) }
    private var engine: URL { resources.appendingPathComponent("Engine", isDirectory: true) }
    private var workingNAND: URL { folder.appendingPathComponent("camera.nand") }
    private var debuggerSocket: URL {
        temp.appendingPathComponent(gdbGeneration == 0 ? "guest.sock" : "guest\(gdbGeneration).sock")
    }
    private var shellSocket: URL { temp.appendingPathComponent("shell.sock") }
    var checkpointFolder: URL { folder.appendingPathComponent("Checkpoints", isDirectory: true) }
    var started = false

    init() {
        signal(SIGPIPE, SIG_IGN)
        defer { Camera.current = self }
        // A6K_DATA_DIR keeps a development build away from the user's camera.
        if let override = ProcessInfo.processInfo.environment["A6K_DATA_DIR"], !override.isEmpty {
            folder = URL(fileURLWithPath: override, isDirectory: true)
        } else {
            folder = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
                .appendingPathComponent(AppInfo.dataFolder, isDirectory: true)
        }
        NotificationCenter.default.addObserver(forName: NSApplication.willTerminateNotification, object: nil, queue: nil) { [weak self] _ in
            self?.queue.sync { self?.stop() }
        }
    }

    func start(recovering: Bool = false, thenNavigate: String? = nil) {
        guard !starting, !inspector.importing else { return }
        starting = true
        controlNotice = nil
        powerOn = true
        idleSleep = false
        resetFocus()
        status = recovering ? "Recovering display" : "Starting"
        ready = false
        frame = nil
        gdbTCPPort = nil
        let traceEvents = mmioTrace
        let mode = mode
        let rate = lcdRate
        let threads = gpuThreads
        let sound = speaker
        let card = cardURL
        let selectedBoot = bootMode
        let serial = serialConsole
        let photo = inputPhotoName == nil ? nil : inputPhotoFile.path
        // Photos chosen before colour stills existed only have the grayscale live-view copy.
        let still = inputPhotoName == nil ? nil
            : FileManager.default.fileExists(atPath: stillPhotoFile.path) ? stillPhotoFile.path : inputPhotoFile.path
        let lens = virtualLensAttached
        let freeze = freezeOnGuestFault
        inspector.bootMilestone = "Bootloader"
        inspector.bootFault = nil
        queue.async { [self] in
            self.stop()
            self.gdbGeneration = 0
            self.pendingNavigation = UUID()
            self.shutdownRequested = false
            self.activeBootMode = selectedBoot
            self.monitorGuestFaults = freeze
            self.faultFrozen = false
            self.nextFaultSample = .now()
            do {
                let fm = FileManager.default
                try fm.createDirectory(at: self.folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
                try fm.createDirectory(at: self.temp, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
                let nand = self.workingNAND
                let fresh = !fm.fileExists(atPath: nand.path)
                if fresh { try self.installWorkingCopy(from: self.cleanSnapshot, retainPrevious: false) }
                let log = self.folder.appendingPathComponent("Emulator.log")
                if !fm.fileExists(atPath: log.path) { fm.createFile(atPath: log.path, contents: nil) }
                let handle = try FileHandle(forWritingTo: log)
                try handle.truncate(atOffset: 0)
                let assets = self.engine
                let file = { (name: String) in assets.appendingPathComponent(name).path }
                let loader: String
                switch (selectedBoot, thenNavigate) {
                case (.updater, _): loader = "loader-updater.cpio"
                case (.normal, "p"): loader = "loader-playback.cpio"
                case (.normal, "m"): loader = "loader-menu.cpio"
                default: loader = "loader-normal.cpio"
                }
                var machine = "sony-a6000,submicro=on,warm-resume=off,mode-dial=\(mode),nand=\(nand.path),loader=\(file(loader)),submicro-frames=\(file("submicro_frames.bin")),preload=\(file("handoff_80021000.bin"))@0x80021000"
                if fresh { machine += ",rtc-lost=on" }
                if serial { machine += ",console=ttyAM1" }
                if lens { machine += ",lens=ekit" }
                machine += ",audiodev=snd0"
                let uart = self.temp.appendingPathComponent("uart.log").path
                let trace = self.temp.appendingPathComponent("nand.log").path
                var arguments = ["-M", machine, "-name", "a6k,debug-threads=on", "-m", "1G", "-kernel", file("vmlinux.bin"),
                                 "-L", file("bios"), "-display", "none", "-monitor", "none", "-nic", "none",
                                 "-serial", "null", "-serial", "null",
                                 "-serial", serial ? "unix:\(self.shellSocket.path),server=on,wait=off" : "file:\(uart)",
                                 "-D", trace, "-gdb", "unix:\(self.debuggerSocket.path),server=on,wait=off",
                                 "-audiodev", "coreaudio,id=snd0"]
                if let card {
                    let path = card.path.replacingOccurrences(of: ",", with: ",,")
                    arguments += ["-drive", "if=sd,format=raw,file=\(path)"]
                }
                if let photo, selectedBoot == .normal, FileManager.default.fileExists(atPath: photo) {
                    arguments += ["-global", "cxd90014-aif.lv-source=file:" + photo]
                    if let still { arguments += ["-global", "cxd90014-sa.still-source=file:" + still] }
                }
                self.qmp = try QMP(binary: assets.appendingPathComponent("qemu-system-arm"), arguments: arguments, log: handle,
                                   environment: ["A6K_GPU_THREADS": String(threads)])
                if !sound { self.applySpeaker(muted: true) }
                // The shell client reads all the time, so the UART never backs up into the guest.
                if serial { self.shell.connect(to: self.shellSocket.path) }
                self.canRetryDisplay = !recovering
                if selectedBoot == .normal { self.waitForDisplay(recovering ? "Recovering display" : "Booting") }
                if self.inspectorActive { self.toggleNANDTrace(true) }
                if traceEvents { self.applyTrace(true) }
                let gdbPath = self.debuggerSocket.path
                DispatchQueue.main.async { self.ready = true; self.starting = false; self.gdbSocketPath = gdbPath }
                let timer = DispatchSource.makeTimerSource(queue: self.queue)
                timer.setEventHandler { [weak self] in self?.refresh() }
                self.timer = timer
                self.scheduleRefresh(rate)
                timer.resume()
            } catch {
                self.stop()
                DispatchQueue.main.async {
                    self.powerOn = false
                    self.status = error.localizedDescription
                    self.starting = false
                }
            }
        }
    }

    private func scheduleRefresh(_ rate: LCDRate) {
        timer?.schedule(deadline: .now(), repeating: .milliseconds(1000 / rate.rawValue), leeway: .milliseconds(20))
    }

    func createCard() {
        let path = folder.appendingPathComponent("Virtual SD 4 GB.img")
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            if !FileManager.default.fileExists(atPath: path.path) {
                try SDCardTemplate.create(at: path, from: resources.appendingPathComponent("sd-template.json"))
            }
            try insertCard(path)
        } catch {
            cardError = error.localizedDescription
        }
    }

    func chooseCard() {
        let picker = NSOpenPanel()
        picker.title = "Choose a raw SD card image"
        picker.prompt = "Insert and Restart"
        picker.canChooseDirectories = false
        if picker.runModal() == .OK, let url = picker.url {
            do { try insertCard(url) } catch { cardError = error.localizedDescription }
        }
    }

    /// Insert a card image from the data folder by file name (the web interface's card list).
    func insertCard(named name: String) throws {
        guard !name.isEmpty, !name.contains("/"), !name.hasPrefix(".") else {
            throw EmulatorError(message: "Choose a card image from the data folder.")
        }
        try insertCard(folder.appendingPathComponent(name))
    }

    func insertCard(_ url: URL) throws {
        let metadata = try url.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey, .isWritableKey])
        guard metadata.isRegularFile == true, metadata.isWritable == true,
              let size = metadata.fileSize, size >= 16 * 1024 * 1024,
              size <= 32 * 1024 * 1024 * 1024, size.nonzeroBitCount == 1 else {
            throw EmulatorError(message: "Choose a writable raw SD image between 16 MB and 32 GB, with a power-of-two size.")
        }
        cardURL = url
        UserDefaults.standard.set(url.path, forKey: "sdImage")
        start()
    }

    func ejectCard() {
        cardURL = nil
        UserDefaults.standard.removeObject(forKey: "sdImage")
        start()
    }

    private func stop() {
        timer?.cancel()
        timer = nil
        shell.disconnect()
        gpuCounters.removeAll()
        lastAndroidKey = 0
        if let qmp, qmp.process.isRunning {
            do { try qmp.send("quit") }
            catch { if qmp.process.isRunning { qmp.process.terminate() } }
            qmp.process.waitUntilExit()
        }
        qmp = nil
        guestFocusDown = false
        lastFrame = nil
        hasBootFrame = false
        lastStatus = ""
        displayDeadline = nil
        displayFailure = nil
        readings = InspectorSample()
        processTelemetry = ProcessTelemetry()
        nextTelemetry = .now()
        nextBackup = .now()
        renderedFrames = 0
        lastSampleTime = .now()
        logOffsets.removeAll()
        memoryLogBytes.removeAll()
        seenMemoryLines.removeAll()
        backupProperties = nil
        cpuIDs.removeAll()
        try? FileManager.default.removeItem(at: temp)
    }

    private func waitForDisplay(_ phase: String) {
        displayPhase = phase
        displayDeadline = .now() + .seconds(45)
        displayFailure = nil
    }

    private func publishStatus(_ value: String) {
        guard value != lastStatus else { return }
        lastStatus = value
        DispatchQueue.main.async {
            if self.powerOn || value == "Off" { self.status = value }
        }
    }

    private func checkDisplayDeadline() {
        guard let deadline = displayDeadline, DispatchTime.now() >= deadline else { return }
        displayDeadline = nil
        if monitorGuestFaults, !canRetryDisplay, let qmp {
            freezeGuest(qmp, reason: "Display watchdog timed out before a readable frame.")
            return
        }
        if canRetryDisplay {
            canRetryDisplay = false
            displayFailure = "Recovering display"
            publishStatus("Recovering display")
            DispatchQueue.main.async {
                if self.powerOn { self.start(recovering: true) }
            }
        } else {
            let message = "LCD did not start. Use Restart to try again."
            displayFailure = message
            publishStatus(message)
        }
    }

    private func refresh() {
        guard let qmp, !shutdownRequested else { return }
        do {
            let vm = try qmp.send("query-status") as? [String: Any]
            let state = vm?["status"] as? String
            defer {
                if inspectorActive, DispatchTime.now() >= nextTelemetry {
                    sampleInspector(state: state ?? "unknown", qmp: qmp)
                } else if !inspectorActive, monitorGuestFaults, DispatchTime.now() >= nextFaultSample {
                    nextFaultSample = .now() + .seconds(2)
                    inspectBoot(memoryLog(qmp, source: "Kernel", address: 0x834e0000, size: 0x20000), qmp)
                }
            }
            if (state == "paused" || state == "debug"), displayDeadline != nil { displayDeadline = nil }
            if state == "suspended" {
                displayDeadline = nil
                displayFailure = nil
                lastFrame = nil
                if lastStatus != "Off" {
                    lastStatus = "Off"
                    shell.abortJobs("The camera went into power save.")
                    DispatchQueue.main.async {
                        guard !self.starting else { return }
                        self.powerOn = false
                        self.idleSleep = true
                        self.status = "Off"
                        self.frame = nil
                        self.resetFocus()
                    }
                }
                return
            }
            if state == "prelaunch", displayPhase == "Waking", displayDeadline != nil {
                try qmp.send("cont")
            }
            let now = DispatchTime.now()
            if holdAwake, state == "running", activeBootMode == .normal, hasBootFrame, now >= nextAwakePress {
                nextAwakePress = now + .seconds(30)
                _ = try? qmp.send("input-send-event", ["events": [
                    ["type": "key", "data": ["down": true, "key": ["type": "qcode", "data": "h"]]]]])
                queue.asyncAfter(deadline: .now() + 0.12) { [weak self] in
                    guard let self, self.qmp === qmp else { return }
                    _ = try? qmp.send("input-send-event", ["events": [
                        ["type": "key", "data": ["down": false, "key": ["type": "qcode", "data": "h"]]]]])
                }
            }
            // On a static screen keep sampling at 4 Hz. Input and any changed
            // frame immediately restore the user-selected refresh rate.
            if displayDeadline == nil, displayFailure == nil, state == "running",
               now > fullRateUntil, now < lastDisplayPoll + .milliseconds(235) {
                return
            }
            lastDisplayPoll = now
            let snapshot = temp.appendingPathComponent("lcd.ppm")
            try qmp.send("screendump", ["filename": snapshot.path, "format": "ppm"])
            let data = try Data(contentsOf: snapshot)
            if data != lastFrame, let image = Self.decodePPM(data) {
                fullRateUntil = max(fullRateUntil, now + .milliseconds(180))
                lastFrame = data
                renderedFrames += 1
                readings.lcd = "\(Int(image.size.width)) × \(Int(image.size.height)) framebuffer · 16:9 panel"
                if (displayDeadline != nil || displayFailure != nil),
                   let payload = data.prefix(80).indices.filter({ data[$0] == 10 }).prefix(3).last,
                   data[(payload + 1)...].contains(where: { $0 > 12 }) {
                    displayDeadline = nil
                    displayFailure = nil
                    hasBootFrame = true
                }
                DispatchQueue.main.async {
                    if self.powerOn { self.frame = image }
                }
            }
            let running = activeBootMode == .updater ? "Updater Mode" : "Running"
            if state == "running", hasBootFrame, activeBootMode == .normal, !faultFrozen {
                DispatchQueue.main.async {
                    if self.inspector.bootMilestone != "Ready" { self.inspector.bootMilestone = "Ready" }
                }
            }
            publishStatus(displayFailure ?? (displayDeadline != nil ? displayPhase : (state == "running" ? running : "Paused")))
            checkDisplayDeadline()
        } catch {
            if !qmp.process.isRunning {
                timer?.cancel()
                DispatchQueue.main.async {
                    self.ready = false
                    self.powerOn = false
                    self.frame = nil
                    self.status = error.localizedDescription
                }
            } else {
                checkDisplayDeadline()
            }
        }
    }

    /// Returns true when a 24-bit PPM framebuffer contains only grayscale/black pixels (no colored OSD).
    private func sdWrites(_ session: QMP) -> UInt64? {
        guard let devices = try? session.send("query-blockstats") as? [[String: Any]] else { return nil }
        return devices.compactMap { ($0["stats"] as? [String: Any])?["wr_operations"] as? UInt64 }.reduce(0, +)
    }

    private static func decodePPM(_ data: Data) -> NSImage? {
        let header = data.prefix(80).indices.filter { data[$0] == 10 }.prefix(3)
        let newlines = Array(header)
        guard newlines.count == 3,
              String(decoding: data[..<newlines[0]], as: UTF8.self) == "P6",
              String(decoding: data[(newlines[1] + 1)..<newlines[2]], as: UTF8.self) == "255" else { return nil }
        let dimensions = String(decoding: data[(newlines[0] + 1)..<newlines[1]], as: UTF8.self)
            .split(separator: " ").compactMap { Int($0) }
        guard dimensions.count == 2 else { return nil }
        let width = dimensions[0], height = dimensions[1], start = newlines[2] + 1
        guard (1...4096).contains(width), (1...4096).contains(height),
              data.count - start == width * height * 3,
              let provider = CGDataProvider(data: Data(data[start...]) as CFData),
              let image = CGImage(width: width, height: height, bitsPerComponent: 8, bitsPerPixel: 24,
                                  bytesPerRow: width * 3, space: CGColorSpaceCreateDeviceRGB(),
                                  bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.none.rawValue),
                                  provider: provider, decode: nil, shouldInterpolate: false,
                                  intent: .defaultIntent) else { return nil }
        return NSImage(cgImage: image, size: NSSize(width: width, height: height))
    }

    private func key(_ key: String, down: Bool) throws {
        fullRateUntil = .now() + .seconds(2)
        guard let qmp else { return }
        try qmp.send("input-send-event", ["events": [
            ["type": "key", "data": ["down": down, "key": ["type": "qcode", "data": key]]]
        ]])
        if inspectorActive { logInspector("Input", "\(down ? "down" : "up") · qcode \(key)") }
    }

    private func pulse(_ code: String, duration: Double) {
        let token = UUID()
        pressedTokens[code] = token
        pressed.insert(code)
        DispatchQueue.main.asyncAfter(deadline: .now() + duration) {
            guard self.pressedTokens[code] == token else { return }
            self.pressedTokens.removeValue(forKey: code)
            self.pressed.remove(code)
        }
    }

    func tap(_ code: String, duration: Double = 0.30) {
        if code == "r" {
            // The firmware starts recording, but the video resize and encoder
            // hardware is not modeled: recording never stops, the other
            // buttons go dead and the camera shuts itself down.
            controlNotice = "Movie recording is not modeled by the emulator yet."
            return
        }
        if idleSleep, ["m", "p", "spc"].contains(code) {
            start(thenNavigate: code)
            return
        }
        guard powerOn, ready else { return }
        let navigating = code == "m" || code == "p"
        if navigating { resetFocus() }
        pulse(code, duration: duration)
        queue.async {
            guard let session = self.qmp, !self.shutdownRequested else { return }
            let request = UUID()
            self.pendingNavigation = request
            if navigating, self.activeBootMode == .normal {
                let writes = self.sdWrites(session)
                self.queue.asyncAfter(deadline: .now() + 8) {
                    guard self.qmp === session, self.pendingNavigation == request,
                          !self.shutdownRequested, !self.faultFrozen, self.lastStatus == "Running",
                          let panel = self.lastFrame,
                          writes == nil || self.sdWrites(session) == writes else { return }
                    // Only a black panel counts: the shooting screen is monochrome, so an
                    // unchanged or gray panel after a shutter press is not a stall.
                    let stalled = panel == Self.blackPanel
                    guard stalled else { return }
                    DispatchQueue.main.async {
                        guard self.powerOn, self.ready else { return }
                        self.start(thenNavigate: code)
                    }
                }
            }
            try? self.key(code, down: true)
            self.queue.asyncAfter(deadline: .now() + duration) {
                guard self.qmp === session, !self.shutdownRequested else { return }
                try? self.key(code, down: false)
                if code == "spc", self.guestFocusDown { try? self.key("s", down: true) }
            }
        }
    }

    func turnWheel(_ ticks: Int, top: Bool = false) {
        guard ticks != 0, powerOn, ready else { return }
        if top { dialRotation += Double(ticks * 14) }
        else { wheelRotation += Double(ticks * 12) }
        // The rear wheel and the top control dial are separate counters in
        // the engine (TPU channels 0 and 1): [ ] turn the wheel, , . the dial.
        let code = top ? (ticks > 0 ? "dot" : "comma") : (ticks > 0 ? "bracket_right" : "bracket_left")
        pulse(top ? (ticks > 0 ? "control-cw" : "control-ccw") : code, duration: 0.18)
        queue.async {
            guard !self.shutdownRequested else { return }
            self.pendingNavigation = UUID()
            for _ in 0..<min(abs(ticks), 12) {
                try? self.key(code, down: true)
                try? self.key(code, down: false)
            }
        }
    }

    func turnControlDial(clockwise: Bool) {
        turnWheel(clockwise ? 1 : -1, top: true)
    }

    func beginFocusPress() {
        if idleSleep { setPower(true); return }
        guard powerOn, ready, focusPressStarted == nil else { return }
        focusPressStarted = ProcessInfo.processInfo.systemUptime
        updateFocus()
    }

    func endFocusPress() {
        guard let started = focusPressStarted else { return }
        focusPressStarted = nil
        if ProcessInfo.processInfo.systemUptime - started < 0.24 {
            focusLocked.toggle()
        }
        updateFocus()
    }

    func toggleFocusLock() {
        if idleSleep { setPower(true); return }
        guard powerOn, ready else { return }
        focusLocked.toggle()
        updateFocus()
    }

    func setKeyboardFocus(_ down: Bool) {
        if idleSleep, down { setPower(true); return }
        keyboardFocus = down && powerOn && ready
        updateFocus()
    }

    func releaseTransientControls() {
        keyboardFocus = false
        focusPressStarted = nil
        collarPreview = nil
        updateFocus()
    }

    private func resetFocus() {
        focusLocked = false
        keyboardFocus = false
        focusPressStarted = nil
        updateFocus()
    }

    private func updateFocus() {
        focusHeld = focusLocked || keyboardFocus || focusPressStarted != nil
        guard focusInput != focusHeld else { return }
        focusInput = focusHeld
        let down = focusHeld
        queue.async {
            guard self.qmp != nil, !self.shutdownRequested else { return }
            self.guestFocusDown = down
            try? self.key("s", down: down)
        }
    }

    func setMode(_ value: Int) {
        guard let target = Self.modeDetents[value] else { return }
        let difference = (target - modeRotation).truncatingRemainder(dividingBy: 360)
        modeRotation += difference > 180 ? difference - 360 : (difference < -180 ? difference + 360 : difference)
        mode = value
        queue.async {
            guard let qmp = self.qmp else { return }
            do {
                try qmp.send("qom-set", ["path": "/machine", "property": "mode-dial", "value": String(value)])
                if self.inspectorActive { self.logInspector("Input", "mode-dial · \(value)") }
            } catch { self.logInspector("Engine", error.localizedDescription) }
        }
    }

    func stepMode(_ step: Int) {
        guard let i = modes.firstIndex(where: { $0.0 == mode }) else { return }
        let offset = (i + step % modes.count + modes.count) % modes.count
        setMode(modes[offset].0)
    }

    /// Power lever off, wait for the firmware to finish, then stop the engine. Call on the emulation queue.
    private func gracefulStop() {
        shutdownRequested = true
        displayDeadline = nil
        if let session = qmp,
           let vm = try? session.send("query-status") as? [String: Any],
           vm["status"] as? String == "running" {
            try? key("o", down: true)
            try? key("o", down: false)
            let limit = DispatchTime.now() + .seconds(5)
            while session.process.isRunning, DispatchTime.now() < limit {
                if (try? session.send("query-status") as? [String: Any])?["status"] as? String == "suspended" { break }
                Thread.sleep(forTimeInterval: 0.12)
            }
        }
        stop()
    }

    func wakeOrToggle() {
        setPower(!powerOn)
    }

    func setPower(_ on: Bool) {
        guard powerOn != on, !starting, !inspector.importing else { return }
        if on {
            start()
            return
        }

        powerOn = false
        idleSleep = false
        status = "Off"
        frame = nil
        resetFocus()
        queue.async {
            self.gracefulStop()
            DispatchQueue.main.async {
                guard !self.powerOn else { return }
                self.ready = false
                self.inspector.sample.state = "Off"
            }
        }
    }

}

/// Every keyboard shortcut of the camera window, for the reference window and Settings.
struct ShortcutList: View {
    static let groups: [(String, [(String, String)])] = [
        ("Camera body", [
            ("O", "Power on / off"),
            ("S (hold)", "Shutter half-press (focus)"),
            ("Space", "Shutter full press"),
            ("M", "MENU"), ("F", "Fn"), ("A", "AEL"), ("C", "C1"),
            ("P", "Playback"), ("⌫", "Delete / C2"), ("H", "Flash pop-up"),
            ("R", "MOVIE (recording is not emulated)"),
            ("V", "Viewfinder-only display"),
        ]),
        ("Wheel and dials", [
            ("← ↑ → ↓", "Control wheel directions"),
            ("Return", "Centre button (OK)"),
            ("[  ]", "Turn the control wheel"),
            (",  .", "Turn the top control dial"),
            ("Page Up / Down", "Turn the mode dial"),
        ]),
        ("Window", [
            ("⌘1  ⌘2  ⌘3", "Rear, Top and LCD view"),
            ("⌘S", "Save an LCD screenshot"),
            ("⇧⌘C", "Copy the LCD image"),
            ("⌘R", "Restart the camera"),
            ("⌥⌘T  ⌥⌘I  ⌘`", "Tools dock, inspector dock, console"),
            ("⇧⌘S", "Save a checkpoint"),
            ("?  or  ⌘/", "Show keys on the camera"),
            ("⌘,", "Settings"),
        ]),
    ]

    var body: some View {
        Form {
            ForEach(Self.groups, id: \.0) { group in
                Section(group.0) {
                    ForEach(group.1, id: \.1) { item in
                        LabeledContent(item.1) {
                            Text(item.0).font(.system(size: 12, weight: .semibold, design: .monospaced))
                        }
                    }
                }
            }
        }.formStyle(.grouped)
    }
}

struct CameraSettings: View {
    @ObservedObject var camera: Camera

    var body: some View {
        TabView {
            general.tabItem { Label("General", systemImage: "camera") }
            display.tabItem { Label("Display", systemImage: "display") }
            engine.tabItem { Label("Engine", systemImage: "cpu") }
            WebSettings(web: camera.web).tabItem { Label("Web", systemImage: "globe") }
            ShortcutList().tabItem { Label("Controls", systemImage: "keyboard") }
        }.frame(width: 560, height: 440)
    }

    private var general: some View {
        Form {
            Section("Virtual SD card") {
                LabeledContent("Card") {
                    Text(camera.cardURL?.lastPathComponent ?? "No card")
                        .lineLimit(1).truncationMode(.middle)
                }
                HStack {
                    Button("Insert 4 GB Card") { camera.createCard() }
                    Button("Choose Image…") { camera.chooseCard() }
                    Button("Eject") { camera.ejectCard() }.disabled(camera.cardURL == nil)
                    Spacer()
                    Button("Show in Finder") {
                        if let card = camera.cardURL { NSWorkspace.shared.activateFileViewerSelecting([card]) }
                    }.disabled(camera.cardURL == nil)
                }.disabled(camera.starting)
                Text("Insert or eject restarts the camera. The 4 GB card is blank on first use and keeps its contents when ejected. Chosen images are writable by the camera.")
                    .font(.caption).foregroundStyle(.secondary)
                if let error = camera.cardError {
                    Text(error).font(.caption).foregroundStyle(.red)
                }
            }
            Section("Live-view input") {
                LabeledContent("Photo", value: camera.inputPhotoName ?? "None")
                HStack {
                    Button("Choose Photo…") { camera.chooseInputPhoto() }
                    Button("Clear") { camera.setInputPhoto(nil) }.disabled(camera.inputPhotoName == nil)
                }.disabled(camera.starting || camera.inspector.importing)
                Text(camera.inputPhotoError ?? "The emulator has no image sensor. Live view shows this photo in grayscale and photos you take are made from it in colour; without one they show colour bars. Changing it restarts the camera.")
                    .font(.caption).foregroundStyle(camera.inputPhotoError == nil ? Color.secondary : Color.red)
            }
        }.formStyle(.grouped)
    }

    private var display: some View {
        Form {
            Section("LCD") {
                Picker("Refresh rate", selection: $camera.lcdRate) {
                    ForEach(LCDRate.allCases, id: \.self) { rate in
                        Text(rate.label).tag(rate)
                    }
                }
                Picker("Scaling", selection: $camera.lcdScaling) {
                    ForEach(LCDScaling.allCases, id: \.self) { scaling in
                        Text(scaling.label).tag(scaling)
                    }
                }
                Text("The refresh rate is how often the window copies the camera's 640×480 LCD. Lower rates use less Mac CPU; the camera itself runs at the same speed.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section("Screenshots") {
                HStack {
                    Button("Save LCD Screenshot") { camera.saveScreenshot() }
                    Button("Copy LCD Image") { camera.copyScreenshot() }
                    Spacer()
                    Button("Open Folder") {
                        let folder = FileManager.default.urls(for: .picturesDirectory, in: .userDomainMask)[0]
                            .appendingPathComponent(AppInfo.name, isDirectory: true)
                        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
                        NSWorkspace.shared.open(folder)
                    }
                }.disabled(!camera.powerOn || camera.frame == nil)
                Text("Screenshots are saved at 1280×720, the panel's 16:9 shape.")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }.formStyle(.grouped)
    }

    private var engine: some View {
        Form {
            Section("Emulation") {
                LabeledContent("Engine", value: "QEMU · ARM software emulation")
                LabeledContent("GPU threads") {
                    Stepper("\(camera.gpuThreads)", value: $camera.gpuThreads, in: 1...8)
                }
                Text("Host threads that draw large GPU jobs such as Android app screens. Applies the next time the camera starts.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section("Sound") {
                Toggle("Camera speaker", isOn: $camera.speaker)
                Text("Plays the camera's own beeps (focus lock, self-timer, menu warnings) through the Mac's sound output. Turn on Setup › Audio signals on the camera. Also in the workbench's Hardware section; takes effect at once.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section("Guest shell") {
                Toggle("Root shell on UART 2", isOn: $camera.serialConsole)
                Text("Starts the camera with console=ttyAM1, which gives the firmware's own root shell to the console's Shell tab. Off uses the stock kernel command line. Applies the next time the camera starts.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section("Data") {
                LabeledContent("Folder") {
                    Text(camera.folder.path).lineLimit(1).truncationMode(.head)
                }
                HStack {
                    Button("Show Emulator Data") { NSWorkspace.shared.open(camera.folder) }
                    Spacer()
                    Button("Restart Camera") { camera.start() }.disabled(camera.starting)
                }
                Text("The folder holds the working NAND, its snapshots, virtual SD cards and the engine log. The NAND tab of the tools dock can reset the NAND or import a dump.")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }.formStyle(.grouped)
    }
}

struct EmulatorCommands: Commands {
    @ObservedObject var camera: Camera
    @Environment(\.openWindow) private var openWindow
    @AppStorage("dock.tools") private var showTools = true
    @AppStorage("dock.inspector") private var showInspector = true
    @AppStorage("dock.console") private var showConsole = true

    var body: some Commands {
        CommandGroup(after: .appInfo) {
            Button("Show Emulator Data") { NSWorkspace.shared.open(camera.folder) }
        }
        CommandMenu("Camera") {
            Button(camera.powerOn ? "Power Off" : "Power On") { camera.wakeOrToggle() }
                .keyboardShortcut("o", modifiers: [.command, .shift])
                .disabled(camera.starting || camera.inspector.importing)
            Button("Restart") { camera.start() }
                .keyboardShortcut("r")
                .disabled(camera.starting)
            Divider()
            Button("Save LCD Screenshot") { camera.saveScreenshot() }
                .keyboardShortcut("s")
                .disabled(!camera.powerOn || camera.frame == nil)
            Button("Copy LCD Image") { camera.copyScreenshot() }
                .keyboardShortcut("c", modifiers: [.command, .shift])
                .disabled(!camera.powerOn || camera.frame == nil)
            Divider()
            Button("Save Checkpoint") { camera.saveCheckpoint(named: Checkpoint.defaultName()) }
                .keyboardShortcut("s", modifiers: [.command, .shift])
                .disabled(camera.starting || camera.inspector.importing)
            Button("NAND Studio") { openWindow(id: "nand-studio") }
            Button("Open Web Interface") { camera.web.openInBrowser() }
        }
        CommandGroup(before: .toolbar) {
            Button("Rear View") { camera.angle = .rear }.keyboardShortcut("1")
            Button("Top View") { camera.angle = .top }.keyboardShortcut("2")
            Button("LCD View") { camera.angle = .lcd }.keyboardShortcut("3")
            Divider()
            Toggle("Tools Dock", isOn: $showTools).keyboardShortcut("t", modifiers: [.command, .option])
            Toggle("Inspector Dock", isOn: $showInspector).keyboardShortcut("i", modifiers: [.command, .option])
            Toggle("Console", isOn: $showConsole).keyboardShortcut("`", modifiers: [.command])
            Divider()
            Toggle("Viewfinder Only", isOn: $camera.viewfinderOnly)
            Toggle("Show Keys on Camera", isOn: $camera.shortcutsVisible)
                .keyboardShortcut("/", modifiers: [.command])
            Divider()
        }
        CommandGroup(replacing: .help) {
            Button("Keyboard Shortcuts") { openWindow(id: "shortcuts") }
        }
    }
}

/// An .apk opened with the app (Dock drop, Open With, `open -a`) is installed into the guest.
final class EmulatorDelegate: NSObject, NSApplicationDelegate {
    func application(_ application: NSApplication, open urls: [URL]) {
        guard let camera = Camera.current,
              let apk = urls.first(where: { $0.pathExtension.lowercased() == "apk" }) else { return }
        camera.apps.install(apk, camera.shell)
    }
}

@main
struct A6KEmulator: App {
    @NSApplicationDelegateAdaptor(EmulatorDelegate.self) private var delegate
    @StateObject private var camera: Camera

    init() {
        AppInfo.migrateLegacyData()
        let camera = Camera()
        _camera = StateObject(wrappedValue: camera)
        // The web interface does not wait for a window: it starts with the app when it is turned on.
        camera.web.startIfEnabled()
    }

    var body: some Scene {
        Window(AppInfo.name, id: "camera") {
            WorkbenchView(camera: camera).onAppear {
                guard !camera.started else { return }
                camera.started = true
                camera.start()
                NSEvent.addLocalMonitorForEvents(matching: [.keyDown, .keyUp]) { event in
                    guard event.window?.title == AppInfo.name,
                          event.window?.isKeyWindow == true else { return event }
                    // Typing in the shell, the monitor or a text field is not camera input.
                    if event.window?.firstResponder is NSTextView { return event }
                    let modifiers = event.modifierFlags.intersection([.command, .control, .option])
                    let character = event.charactersIgnoringModifiers?.lowercased() ?? ""
                    let questionMark = modifiers.isEmpty &&
                        (event.characters == "?" || character == "?" ||
                         (event.keyCode == 44 && event.modifierFlags.contains(.shift)))
                    if questionMark {
                        if event.type == .keyDown && !event.isARepeat { camera.shortcutsVisible.toggle() }
                        return nil
                    }
                    guard modifiers.isEmpty else { return event }
                    if character == "s" {
                        if !event.isARepeat { camera.setKeyboardFocus(event.type == .keyDown) }
                        return nil
                    }
                    if character == "v" {
                        if event.type == .keyDown && !event.isARepeat { camera.viewfinderOnly.toggle() }
                        return nil
                    }
                    let keycodes: [UInt16: String] = [123: "left", 124: "right", 125: "down", 126: "up",
                                                       36: "ret", 51: "backspace", 117: "delete", 49: "spc"]
                    let letters: [String: String] = ["m":"m", "a":"a", "f":"f", "p":"p", "c":"c",
                                                     "r":"r", "s":"s", "h":"h", "[":"bracket_left", "]":"bracket_right",
                                                     ",":"comma", ".":"dot"]
                    if event.keyCode == 116 || event.keyCode == 121 {
                        if event.type == .keyDown && !event.isARepeat { camera.stepMode(event.keyCode == 116 ? 1 : -1) }
                    } else if event.charactersIgnoringModifiers?.lowercased() == "o" {
                        if event.type == .keyDown && !event.isARepeat { camera.wakeOrToggle() }
                    } else if let code = keycodes[event.keyCode] ?? letters[event.charactersIgnoringModifiers?.lowercased() ?? ""] {
                        if event.type == .keyDown && !event.isARepeat {
                            if code == "bracket_left" || code == "bracket_right" {
                                camera.turnWheel(code == "bracket_right" ? 1 : -1)
                            } else if code == "comma" || code == "dot" {
                                camera.turnControlDial(clockwise: code == "dot")
                            } else { camera.tap(code, duration: code == "spc" ? 0.6 : 0.30) }
                        }
                    } else { return event }
                    return nil
                }
            }
        }.defaultSize(width: 1500, height: 940)
        .commands { EmulatorCommands(camera: camera) }
        Window("NAND Studio", id: "nand-studio") {
            InspectorWindow(camera: camera, inspector: camera.inspector)
        }.defaultSize(width: 790, height: 650)
        Window("Keyboard Shortcuts", id: "shortcuts") {
            ShortcutList().frame(minWidth: 420, minHeight: 520)
        }.defaultSize(width: 460, height: 640)
        Settings {
            CameraSettings(camera: camera)
        }
    }
}

extension Camera {
    /// Telemetry runs while any panel that shows it is on screen.
    func setTelemetry(_ client: String, active: Bool) {
        queue.async {
            if active { self.telemetryClients.insert(client) } else { self.telemetryClients.remove(client) }
            let any = !self.telemetryClients.isEmpty
            guard any != self.inspectorActive else { return }
            DispatchQueue.main.async { self.setInspectorActive(any) }
        }
    }

    private func setInspectorActive(_ active: Bool) {
        queue.async {
            self.inspectorActive = active
            self.toggleNANDTrace(active)
            if active {
                self.nextTelemetry = .now()
                if let logical = self.logicalSnapshot, let partitions = try? FirmwareWorkspace.partitions(in: logical) {
                    DispatchQueue.main.async { self.inspector.partitions = partitions }
                }
            }
        }
    }

    private func toggleNANDTrace(_ active: Bool) {
        _ = try? qmp?.send("trace-event-set-state", ["name": "cxd_nand_op", "enable": active])
    }

    private func logInspector(_ source: String, _ message: String) {
        let line = InspectorLine(source: source, message: message)
        DispatchQueue.main.async { self.inspector.append([line]) }
    }

    func setPaused(_ paused: Bool) {
        queue.async {
            do {
                try self.qmp?.send(paused ? "stop" : "cont")
                if paused { self.displayDeadline = nil }
                else if self.faultFrozen { self.faultFrozen = false; self.displayFailure = nil }
            } catch { self.logInspector("Engine", error.localizedDescription) }
        }
    }

    func stepCPU() {
        queue.async {
            do {
                guard let qmp = self.qmp,
                      let state = (try qmp.send("query-status") as? [String: Any])?["status"] as? String,
                      ["paused", "debug"].contains(state) else { return }
                try GuestDebugger.stepCPU0(socketPath: self.debuggerSocket.path)
                self.logInspector("Engine", "CPU 0 completed one instruction.")
            } catch { self.logInspector("Engine", error.localizedDescription) }
        }
    }

    func softReset() {
        queue.async {
            do {
                guard let qmp = self.qmp else { return }
                let state = (try qmp.send("query-status") as? [String: Any])?["status"] as? String
                if state == "suspended" { try qmp.send("system_wakeup") }
                else { try qmp.send("system_reset") }
                if state == "paused" || state == "debug" { try qmp.send("cont") }
                self.lastAndroidKey = 0
                if self.activeBootMode == .normal {
                    self.canRetryDisplay = true
                    self.lastFrame = nil
                    self.waitForDisplay("Waking")
                }
            } catch { self.logInspector("Engine", error.localizedDescription) }
        }
    }

    private func tail(_ url: URL) -> [String] {
        guard let handle = try? FileHandle(forReadingFrom: url) else { return [] }
        defer { try? handle.close() }
        let key = url.path
        guard let size = try? handle.seekToEnd(), size > logOffsets[key, default: 0] else { return [] }
        let start = max(logOffsets[key, default: 0], size > 131_072 ? size - 131_072 : 0)
        do {
            try handle.seek(toOffset: start)
            guard let data = try handle.read(upToCount: Int(size - start)), let end = data.lastIndex(of: 10) else { return [] }
            logOffsets[key] = start + UInt64(end) + 1
            return String(decoding: data[...end], as: UTF8.self).split(whereSeparator: \.isNewline).map(String.init)
        } catch { return [] }
    }

    private func sampleInspector(state: String, qmp: QMP) {
        let now = DispatchTime.now()
        nextTelemetry = now + .seconds(1)
        if cpuIDs.isEmpty {
            let cpu = try? qmp.send("query-cpus-fast") as? [[String: Any]]
            cpuIDs = cpu?.compactMap { $0["cpu-index"] as? Int }.sorted() ?? []
        }
        let (cpu, resident, cores) = processTelemetry.sample(pid: qmp.process.processIdentifier, cpuIDs: cpuIDs)
        readings.hostCPU = cpu
        readings.residentBytes = resident
        readings.cores = cores
        readings.state = activeBootMode == .updater && state == "running" ? "Updater Mode" : state
        let seconds = Double(now.uptimeNanoseconds - lastSampleTime.uptimeNanoseconds) / 1e9
        readings.lcdFPS = seconds > 0 ? Double(renderedFrames) / seconds : 0
        readings.gpu = sampleGPU(qmp, seconds: seconds)
        lastSampleTime = now
        renderedFrames = 0
        var events: [String: Int] = [:]
        for line in tail(temp.appendingPathComponent("nand.log")) {
            if let name = line.range(of: #"\b(cxd|dmp|a6k)_[a-z0-9_]+"#, options: .regularExpression) {
                events[String(line[name]), default: 0] += 1
            }
            guard let event = line.range(of: "cxd_nand_op ") else { continue }
            let detail = String(line[event.upperBound...])
            if detail.hasPrefix("read ") { readings.nandReads += 1 }
            else if detail.hasPrefix("write ") { readings.nandWrites += 1 }
            else { continue }
            readings.nandLast = detail
        }
        if let devices = try? qmp.send("query-blockstats") as? [[String: Any]],
           let sd = devices.first(where: { ($0["device"] as? String)?.hasPrefix("sd") == true }),
           let stats = sd["stats"] as? [String: Any] {
            readings.sdActivity = "\(stats["rd_operations"] ?? 0) reads · \(stats["wr_operations"] ?? 0) writes"
        } else {
            readings.sdActivity = "No SD block statistics"
        }
        var lines = tail(folder.appendingPathComponent("Emulator.log")).map { InspectorLine(source: "Engine", message: $0) }
        lines += tail(temp.appendingPathComponent("uart.log")).map { InspectorLine(source: "UART", message: $0) }
        lines += memoryLog(qmp, source: "Kernel", address: 0x834e0000, size: 0x20000)
        lines += androidLog(qmp)
        readings.mmio = events.map { MMIOReading(name: $0.key, rate: seconds > 0 ? Double($0.value) / seconds : 0) }
            .sorted { $0.rate > $1.rate }
        let dfe = memoryLog(qmp, source: "DFE", address: 0x0102d000, size: 0x1000)
        lines += dfe
        inspectBoot(lines, qmp)
        if now >= nextBackup {
            nextBackup = now + .seconds(2)
            sampleBackup(qmp)
        }
        let sample = readings
        let hasDFE = seenMemoryLines["DFE"]?.isEmpty == false
        DispatchQueue.main.async {
            self.inspector.sample = sample
            self.inspector.dfeStatus = hasDFE ? "Text observed at DFE probe 0x0102D000." : "DFE probe 0x0102D000 has no readable text in this guest."
            self.inspector.append(lines)
        }
    }

    private func readMemory(_ qmp: QMP, address: Int, size: Int) -> Data? {
        let url = temp.appendingPathComponent("memory-sample")
        defer { try? FileManager.default.removeItem(at: url) }
        do {
            try qmp.send("pmemsave", ["val": address, "size": size, "filename": url.path])
            return try Data(contentsOf: url)
        } catch { return nil }
    }

    private func memoryLog(_ qmp: QMP, source: String, address: Int, size: Int) -> [InspectorLine] {
        guard let bytes = readMemory(qmp, address: address, size: size),
              memoryLogBytes[source] != bytes else { return [] }
        memoryLogBytes[source] = bytes
        let decoded = String(decoding: bytes, as: UTF8.self)
        let text = decoded.split(whereSeparator: { $0.isNewline || $0 == "\0" }).map(String.init)
            .filter { line in line.count >= 8 && line.utf8.allSatisfy { $0 == 9 || (32...126).contains($0) } }
        var keep = Set<String>()
        var incoming: [InspectorLine] = []
        let old = seenMemoryLines[source, default: []]
        for line in text {
            if keep.insert(line).inserted && !old.contains(line) {
                incoming.append(InspectorLine(source: source, message: line))
            }
        }
        seenMemoryLines[source] = keep
        return Array(incoming.suffix(500))
    }

    private func sampleBackup(_ qmp: QMP) {
        guard let header = readMemory(qmp, address: 0x82ec0000, size: 0x100), header.count >= 0x20 else { return }
        let total = Int(header.word(at: 0x18)) + Int(header.word(at: 0x1c))
        guard (0x100...0x1000000).contains(total),
              let data = readMemory(qmp, address: 0x82ec0000, size: total),
              let current = BackupChange.properties(in: data) else { return }
        let changes = current.keys.sorted().compactMap { key -> BackupChange? in
            guard let before = backupProperties?[key], let after = current[key], before != after else { return nil }
            return BackupChange(id: key, previous: before, current: after)
        }
        backupProperties = current
        DispatchQueue.main.async {
            self.inspector.backupStatus = "\(current.count.formatted()) fixed-size properties sampled · \(changes.count) changed since last sample"
            if !changes.isEmpty {
                var recent = Dictionary(uniqueKeysWithValues: self.inspector.changes.map { ($0.id, $0) })
                for change in changes { recent[change.id] = change }
                self.inspector.changes = recent.values.sorted { $0.id < $1.id }
            }
        }
    }

    func chooseNAND() {
        let picker = NSOpenPanel()
        picker.title = "Import a camera NAND image"
        picker.prompt = "Import and Restart"
        guard picker.runModal() == .OK, let source = picker.url else { return }
        importNAND(from: source)
    }

    /// Import a NAND image (logical dump or QEMU image) as the new clean snapshot and restart.
    /// `then` runs on the main thread when the import has finished or failed.
    func importNAND(from source: URL, then: (() -> Void)? = nil) {
        runImageTask("Importing NAND", then: then) {
            let size = try FirmwareWorkspace.size(of: source)
            let token = UUID().uuidString
            let clean = self.snapshots.appendingPathComponent("\(token).nand")
            var logical: URL?
            var partitions: [FirmwarePartition] = []
            do {
                if size == FirmwareWorkspace.logicalSize {
                    partitions = try FirmwareWorkspace.partitions(in: source)
                    let copy = self.snapshots.appendingPathComponent("\(token).logical.nand")
                    logical = copy
                    try FirmwareWorkspace.clone(source, to: copy)
                    try self.provision(copy, to: clean)
                } else if size == FirmwareWorkspace.physicalSize {
                    try FirmwareWorkspace.clone(source, to: clean)
                } else {
                    throw EmulatorError(message: "Expected a 483 MiB logical dump or a 513 MiB QEMU NAND image.")
                }
                try self.replaceWorkingNAND(from: clean)
            } catch {
                if let logical { try? FileManager.default.removeItem(at: logical) }
                try? FileManager.default.removeItem(at: clean)
                throw error
            }
            UserDefaults.standard.set(clean.lastPathComponent, forKey: "cleanNAND")
            UserDefaults.standard.set(logical?.lastPathComponent, forKey: "logicalNAND")
            let map = partitions
            DispatchQueue.main.async {
                self.inspector.partitions = map
                self.inspector.firmwareChecks = []
            }
            return "Imported clean snapshot: \(source.lastPathComponent)"
        }
    }

    func choosePartitions() {
        guard logicalSnapshot != nil else {
            inspector.imageStatus = "Import a full logical NAND dump before applying individual partitions."
            return
        }
        let picker = NSOpenPanel()
        picker.title = "Choose a partition image or unpacked fwtool folder"
        picker.canChooseDirectories = true
        picker.prompt = "Validate and Apply"
        guard picker.runModal() == .OK, let source = picker.url else { return }
        applyPartitions(from: source)
    }

    /// Validate a partition image or an unpacked firmware folder and write it into a copy of the imported NAND.
    /// `then` runs on the main thread when the work has finished or failed (or at once when nothing started).
    func applyPartitions(from source: URL, then: (() -> Void)? = nil) {
        guard let baseline = logicalSnapshot else {
            inspector.imageStatus = "Import a full logical NAND dump before applying individual partitions."
            then?()
            return
        }
        runImageTask("Validating partition images", then: then) {
            let input = try FirmwareWorkspace.inspect(source)
            DispatchQueue.main.async { self.inspector.firmwareChecks = input.checks }
            try FirmwareWorkspace.validateFirmwareContainers(input)
            let temporary = self.snapshots.appendingPathComponent("working-\(UUID().uuidString).nand")
            let provisioned = self.snapshots.appendingPathComponent("prepared-\(UUID().uuidString).nand")
            defer {
                try? FileManager.default.removeItem(at: temporary)
                try? FileManager.default.removeItem(at: provisioned)
            }
            try FirmwareWorkspace.clone(baseline, to: temporary)
            try FirmwareWorkspace.apply(input, to: temporary)
            try self.provision(temporary, to: provisioned)
            try self.replaceWorkingNAND(from: provisioned)
            return "Applied \(input.files.count) partition image(s) to a new working NAND"
        }
    }

    func resetVirtualNAND() {
        runImageTask("Restoring clean snapshot") {
            try self.replaceWorkingNAND(from: self.cleanSnapshot)
            DispatchQueue.main.async { self.inspector.firmwareChecks = [] }
            return "Restored clean NAND. The previous working image was retained in Snapshots."
        }
    }

    private func runImageTask(_ title: String, then: (() -> Void)? = nil, _ operation: @escaping () throws -> String) {
        guard !starting, !inspector.importing else { then?(); return }
        inspector.importing = true
        inspector.imageStatus = title + "…"
        queue.async {
            do {
                try FileManager.default.createDirectory(at: self.snapshots, withIntermediateDirectories: true,
                                                        attributes: [.posixPermissions: 0o700])
                let message = try operation()
                DispatchQueue.main.async {
                    self.inspector.importing = false
                    self.inspector.imageStatus = message
                    self.start()
                    then?()
                }
            } catch {
                let needsRestart = self.qmp == nil
                DispatchQueue.main.async {
                    self.inspector.importing = false
                    self.inspector.imageStatus = error.localizedDescription
                    if needsRestart { self.start() }
                    then?()
                }
            }
        }
    }

    private func provision(_ source: URL, to destination: URL) throws {
        let runDir = snapshots.appendingPathComponent("provision-\(UUID().uuidString)")
        let fm = FileManager.default
        try fm.createDirectory(at: runDir, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        defer { try? fm.removeItem(at: runDir) }
        let console = runDir.appendingPathComponent("uart.log")
        let process = Process()
        process.executableURL = engine.appendingPathComponent("qemu-system-arm")
        let escape = { (url: URL) in url.path.replacingOccurrences(of: ",", with: ",,") }
        process.arguments = [
            "-M", "sony-a6000,debug-console=on,nand=\(escape(destination)),provision=\(escape(source)),audiodev=snd0",
            "-audiodev", "none,id=snd0",
            "-m", "1G", "-kernel", engine.appendingPathComponent("vmlinux.bin").path,
            "-initrd", engine.appendingPathComponent("prov.cpio").path, "-L", engine.appendingPathComponent("bios").path,
            "-display", "none", "-monitor", "none", "-nic", "none", "-serial", "null", "-serial", "null", "-serial", "file:\(console.path)"
        ]
        process.standardOutput = FileHandle.nullDevice
        let errors = runDir.appendingPathComponent("engine.log")
        fm.createFile(atPath: errors.path, contents: nil)
        let errorLog = try FileHandle(forWritingTo: errors)
        defer { try? errorLog.close() }
        process.standardError = errorLog
        try process.run()
        defer {
            if process.isRunning { process.terminate() }
            process.waitUntilExit()
        }
        let deadline = DispatchTime.now() + .seconds(180)
        while process.isRunning && DispatchTime.now() < deadline {
            if let log = try? String(contentsOf: console, encoding: .utf8) {
                if log.contains("a6k-provision: OK") { return }
                if log.contains("a6k-provision: /dev/nflasha missing") { break }
            }
            Thread.sleep(forTimeInterval: 0.4)
        }
        let detail = (try? String(contentsOf: errors, encoding: .utf8))?.split(whereSeparator: \.isNewline).last
        throw EmulatorError(message: detail.map { "NAND provisioning failed: \($0)" } ?? "NAND provisioning did not complete.")
    }

    private func replaceWorkingNAND(from source: URL) throws {
        stop()
        try installWorkingCopy(from: source, retainPrevious: true)
    }

    private func installWorkingCopy(from source: URL, retainPrevious: Bool) throws {
        let fm = FileManager.default
        let staged = folder.appendingPathComponent(".nand-\(UUID().uuidString).partial")
        defer { try? fm.removeItem(at: staged) }
        try FirmwareWorkspace.clone(source, to: staged)
        if retainPrevious, fm.fileExists(atPath: workingNAND.path) {
            let prior = snapshots.appendingPathComponent("previous-\(UUID().uuidString).nand")
            try FirmwareWorkspace.clone(workingNAND, to: prior)
        }
        guard rename(staged.path, workingNAND.path) == 0 else {
            throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
        }
    }
}

extension Camera {
    private func inspectBoot(_ lines: [InspectorLine], _ qmp: QMP) {
        if !faultFrozen, monitorGuestFaults, let fault = lines.last(where: {
            let message = $0.message.lowercased()
            return message.contains("kernel panic - not syncing") || message.contains("segfault at ") ||
                message.contains("unhandled fault:") || message.contains("watchdog detected hard lockup")
        }) {
            freezeGuest(qmp, reason: fault.message)
        }
        guard !faultFrozen else { return }
        let text = lines.map(\.message).joined(separator: "\n").lowercased()
        let milestone: String?
        if text.contains("boot_completed") || text.contains("zygote") || text.contains("system_server") {
            milestone = "Android userspace observed"
        } else if text.contains("av-cam") || text.contains("liro") {
            milestone = "AV subsystem activity observed"
        } else if text.contains("linux version") || text.contains("kernel command line") {
            milestone = "Linux kernel"
        } else { milestone = nil }
        if let milestone {
            DispatchQueue.main.async {
                let ranking = ["Bootloader", "Linux kernel", "AV subsystem activity observed", "Android userspace observed", "Ready"]
                let current = ranking.firstIndex(of: self.inspector.bootMilestone) ?? 0
                if let index = ranking.firstIndex(of: milestone), index > current { self.inspector.bootMilestone = milestone }
            }
        }
    }

    private func freezeGuest(_ qmp: QMP, reason: String) {
        guard !faultFrozen else { return }
        do {
            try qmp.send("stop")
            faultFrozen = true
            displayDeadline = nil
            displayFailure = "Frozen for diagnostics"
            publishStatus("Frozen for diagnostics")
            logInspector("Engine", reason)
            DispatchQueue.main.async {
                self.inspector.bootFault = reason
                self.inspector.bootMilestone = "Frozen"
                self.inspector.sample.state = "Frozen"
            }
        } catch { logInspector("Engine", error.localizedDescription) }
    }

    /// Open the imported logical NAND in NAND Studio. Without one, `choosing` asks for a dump with a panel;
    /// otherwise nothing happens and the result is false.
    @discardableResult
    func openImportedNANDInStudio(choosing: Bool = true) -> Bool {
        guard let logicalSnapshot else {
            if choosing { nandStudio.choose() }
            return false
        }
        nandStudio.open(logicalSnapshot)
        return true
    }

    func applyStudio(virtualSettings: Bool) {
        guard let base = nandStudio.base, !nandStudio.busy else { return }
        let payloads = nandStudio.staged
        guard virtualSettings ? Set(payloads.keys) == [2] :
            (!payloads.isEmpty && Set(payloads.keys).isSubset(of: NANDStudio.allowedFirmware)) else { return }
        runImageTask("Validating virtual NAND overlay") {
            let job = self.snapshots.appendingPathComponent("studio-\(UUID().uuidString)")
            let fm = FileManager.default
            try fm.createDirectory(at: job, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
            defer { try? fm.removeItem(at: job) }
            var manifest = ""
            for (number, data) in payloads.sorted(by: { $0.key < $1.key }) {
                let name = "nflasha\(number)"
                try data.write(to: job.appendingPathComponent(name), options: .atomic)
                manifest += String(format: "0,%08x,%08x,000001a4,0,0,root,root,-1,-1,",
                                   FirmwareWorkspace.crc32(data), data.count) + "dev/\(name),\n"
                if data.prefix(4) == Data("TPZL".utf8) { _ = try TPZL(data) }
            }
            try manifest.write(to: job.appendingPathComponent("part_image.sum"), atomically: true, encoding: .utf8)
            let input = try FirmwareWorkspace.inspect(job)
            guard input.checks.count == payloads.count, input.checks.allSatisfy({ $0.result == .passed }) else {
                throw EmulatorError(message: "The staged partition manifest failed its CRC32 or size check.")
            }
            if !virtualSettings { try FirmwareWorkspace.validateFirmwareContainers(input) }
            let logical = job.appendingPathComponent("overlay.nand")
            let physical = job.appendingPathComponent("provisioned.nand")
            try FirmwareWorkspace.clone(base, to: logical)
            try FirmwareWorkspace.apply(input, to: logical)
            try self.provision(logical, to: physical)
            try self.replaceWorkingNAND(from: physical)
            DispatchQueue.main.async { self.inspector.firmwareChecks = input.checks }
            return "Applied verified emulator-only overlay to the working NAND. The base dump was preserved."
        }
    }

    func confirmVirtualPowerCut() {
        let confirm = NSAlert()
        confirm.messageText = "Cut power to the virtual camera?"
        confirm.informativeText = "QEMU will stop immediately without flushing guest filesystem writes. This can damage the working NAND or virtual SD image."
        confirm.addButton(withTitle: "Cancel")
        confirm.addButton(withTitle: "Cut Virtual Power").hasDestructiveAction = true
        guard confirm.runModal() == .alertSecondButtonReturn else { return }
        cutVirtualPower()
    }

    /// Stop the engine at once, without a guest shutdown (the confirmed body of confirmVirtualPowerCut).
    func cutVirtualPower() {
        powerOn = false
        idleSleep = false
        resetFocus()
        status = "Off"
        ready = false
        frame = nil
        queue.async {
            self.shutdownRequested = true
            if let child = self.qmp?.process, child.isRunning {
                Darwin.kill(child.processIdentifier, SIGKILL)
                child.waitUntilExit()
            }
            self.stop()
            self.logInspector("Engine", "Virtual power cut. No guest shutdown was sent.")
        }
    }
}

struct Checkpoint: Identifiable {
    let id: String
    let name: String
    let date: Date
    let card: String?

    static func defaultName() -> String {
        let formatter = DateFormatter()
        formatter.dateFormat = "yyyy-MM-dd HH.mm.ss"
        return "Checkpoint " + formatter.string(from: Date())
    }
}

enum TestStep {
    case tap(String), wheel(Int), dial(Int), mode(Int), wait(Double)
}

struct TestSequence: Identifiable, Hashable {
    let name: String
    let steps: [TestStep]
    var id: String { name }
    static func == (a: Self, b: Self) -> Bool { a.name == b.name }
    func hash(into hasher: inout Hasher) { hasher.combine(name) }

    static let all: [TestSequence] = [
        .init(name: "Button sweep", steps: [
            .tap("m"), .tap("right"), .tap("right"), .tap("down"), .tap("left"), .tap("m"), .wait(1),
            .tap("f"), .tap("right"), .tap("down"), .tap("f"), .wait(1),
            .tap("up"), .tap("up"), .tap("up"), .wait(1),
            .tap("right"), .tap("down"), .tap("ret"), .wait(1),
            .tap("left"), .tap("down"), .tap("ret"), .wait(1),
            .tap("a"), .tap("c"), .tap("ret"), .tap("backspace"), .tap("ret")]),
        .init(name: "Wheel and dial sweep", steps: [
            .mode(4), .wait(1.5), .wheel(1), .wheel(1), .wheel(1), .wheel(-1), .wheel(-1), .wheel(-1),
            .dial(1), .dial(1), .dial(1), .dial(-1), .dial(-1), .dial(-1), .mode(3)]),
        .init(name: "Mode dial tour", steps: [
            .mode(1), .wait(2), .mode(2), .wait(2), .mode(3), .wait(2), .mode(5), .wait(2), .mode(4), .wait(2),
            .mode(6), .wait(2), .mode(7), .wait(2), .mode(11), .wait(2), .mode(3)]),
        .init(name: "Playback tour", steps: [
            .tap("p"), .wait(3), .tap("right"), .wait(1), .tap("right"), .wait(1), .tap("left"), .wait(1),
            .tap("up"), .wait(1), .tap("up"), .wait(1), .tap("s")]),
        .init(name: "Shoot three frames", steps: [
            .tap("spc"), .wait(5), .tap("spc"), .wait(5), .tap("spc"), .wait(5)]),
    ]
}

// Developer workbench back end: GPU counters, Android log, monitor, debugger, checkpoints, card injection.
extension Camera {
    private func sampleGPU(_ qmp: QMP, seconds: Double) -> GPUReading? {
        var now: [String: UInt64] = [:]
        for name in ["stat-busy-ns", "stat-draws", "stat-pixels", "stat-p3d-lists", "stat-psc-fills", "stat-ppf-jobs"] {
            guard let value = (try? qmp.send("qom-get", ["path": "/machine/gpu", "property": name])) as? NSNumber else {
                return nil      // an engine without the counters
            }
            now[name] = value.uint64Value
        }
        let before = gpuCounters
        gpuCounters = now
        guard seconds > 0, !before.isEmpty else { return GPUReading() }
        func rate(_ name: String) -> Double {
            guard let new = now[name], let old = before[name], new >= old else { return 0 }
            return Double(new - old) / seconds
        }
        return GPUReading(busy: min(1, rate("stat-busy-ns") / 1e9), draws: rate("stat-draws"),
                          megapixels: rate("stat-pixels") / 1e6, lists: rate("stat-p3d-lists"),
                          fills: rate("stat-psc-fills") + rate("stat-ppf-jobs"))
    }

    /// New entries of Android's main log ring (struct logger_entry, then priority, tag and text).
    private func androidLog(_ qmp: QMP) -> [InspectorLine] {
        guard let bytes = readMemory(qmp, address: 0x8345ffc0, size: 0x60040),
              memoryLogBytes["Android"] != bytes else { return [] }
        memoryLogBytes["Android"] = bytes
        var found: [(UInt64, InspectorLine)] = []
        bytes.withUnsafeBytes { (raw: UnsafeRawBufferPointer) in
            let p = raw.bindMemory(to: UInt8.self)
            let count = p.count
            func u16(_ o: Int) -> Int { Int(p[o]) | Int(p[o + 1]) << 8 }
            func u32(_ o: Int) -> UInt64 { UInt64(p[o]) | UInt64(p[o + 1]) << 8 | UInt64(p[o + 2]) << 16 | UInt64(p[o + 3]) << 24 }
            var o = 0
            while o + 24 < count {
                let length = u16(o)
                guard length >= 4, length <= 4076, o + 20 + length <= count,
                      u32(o + 4) < 100_000, u32(o + 8) < 100_000, u32(o + 16) < 1_000_000_000,
                      (2...7).contains(p[o + 20]) else { o += 1; continue }
                let body = o + 21, end = o + 20 + length
                var tagEnd = body
                while tagEnd < end, p[tagEnd] != 0 { tagEnd += 1 }
                guard tagEnd > body, tagEnd < end, tagEnd - body <= 64,
                      (body..<tagEnd).allSatisfy({ (32...126).contains(p[$0]) }) else { o += 1; continue }
                var textEnd = tagEnd + 1
                while textEnd < end, p[textEnd] != 0 { textEnd += 1 }
                let key = u32(o + 12) * 1_000_000_000 + u32(o + 16)
                if key > lastAndroidKey {
                    let tag = String(decoding: UnsafeBufferPointer(rebasing: p[body..<tagEnd]), as: UTF8.self)
                    let text = String(decoding: UnsafeBufferPointer(rebasing: p[(tagEnd + 1)..<textEnd]), as: UTF8.self)
                    let letter = Array("??VDIWEF")[Int(p[o + 20])]
                    let severity = letter == "E" || letter == "F" ? "Errors" : (letter == "W" ? "Warnings" : "Info")
                    let stamp = String(format: "%6llu.%03llu", u32(o + 12), u32(o + 16) / 1_000_000)
                    for line in text.split(whereSeparator: \.isNewline) {
                        found.append((key, InspectorLine(source: "Android", message: "\(stamp) \(letter)/\(tag)(\(u32(o + 4))): \(line)",
                                                         severity: severity)))
                    }
                }
                o = end
            }
        }
        found.sort { $0.0 < $1.0 }
        if let last = found.last { lastAndroidKey = last.0 }
        return found.suffix(800).map(\.1)
    }

    private func applyTrace(_ on: Bool) {
        guard let qmp else { return }
        for pattern in ["cxd_*", "dmp_*", "a6k_*"] {
            _ = try? qmp.send("trace-event-set-state", ["name": pattern, "enable": on])
        }
        if !on, inspectorActive { _ = try? qmp.send("trace-event-set-state", ["name": "cxd_nand_op", "enable": true]) }
    }

    /// One QEMU monitor command. A line starting with { is sent as QMP, anything else as HMP.
    func monitor(_ line: String, reply: @escaping (String) -> Void) {
        queue.async {
            var text: String
            if let qmp = self.qmp {
                do {
                    if line.hasPrefix("{") {
                        guard let object = try JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any],
                              let command = object["execute"] as? String else {
                            throw EmulatorError(message: "A QMP command looks like {\"execute\": \"query-status\"}.")
                        }
                        let result = try qmp.send(command, object["arguments"] as? [String: Any] ?? [:]) ?? NSNull()
                        let data = try JSONSerialization.data(withJSONObject: ["return": result],
                                                              options: [.prettyPrinted, .sortedKeys])
                        text = String(decoding: data, as: UTF8.self)
                    } else {
                        text = try qmp.send("human-monitor-command", ["command-line": line]) as? String ?? ""
                    }
                } catch { text = error.localizedDescription }
            } else { text = "The engine is not running." }
            text = text.replacingOccurrences(of: "\r", with: "")
            DispatchQueue.main.async { reply(text) }
        }
    }

    /// Offer the GDB stub on a local TCP port, or (nil) back on the app's private socket.
    func setGDB(tcpPort: Int?) {
        queue.async {
            guard let qmp = self.qmp else { return }
            let previous = self.gdbGeneration
            let device: String
            if let tcpPort { device = "tcp:127.0.0.1:\(tcpPort)" }
            else {
                self.gdbGeneration += 1
                device = "unix:\(self.debuggerSocket.path),server=on,wait=off"
            }
            // The stub's chardev keeps its name: close the old one first or QEMU refuses the new one.
            _ = try? qmp.send("human-monitor-command", ["command-line": "gdbserver none"])
            let answer = (try? qmp.send("human-monitor-command", ["command-line": "gdbserver \(device)"]) as? String) ?? "no answer"
            let failed = answer.localizedCaseInsensitiveContains("could not") || answer == "no answer"
            if failed { self.gdbGeneration = previous }
            self.logInspector("Engine", failed ? "GDB stub: \(answer.trimmingCharacters(in: .whitespacesAndNewlines))"
                                               : "GDB stub now on \(tcpPort.map { "127.0.0.1:\($0)" } ?? "the private socket")")
            let path = self.debuggerSocket.path
            DispatchQueue.main.async {
                guard !failed else { return }
                self.gdbTCPPort = tcpPort
                self.gdbSocketPath = path
            }
        }
    }

    // MARK: Checkpoints (NAND and card contents; the engine has no machine-state snapshots)

    func reloadCheckpoints() {
        let fm = FileManager.default
        let folders = (try? fm.contentsOfDirectory(at: checkpointFolder, includingPropertiesForKeys: nil)) ?? []
        checkpoints = folders.compactMap { url -> Checkpoint? in
            guard fm.fileExists(atPath: url.appendingPathComponent("camera.nand").path),
                  let data = try? Data(contentsOf: url.appendingPathComponent("info.plist")),
                  let info = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any]
            else { return nil }
            return Checkpoint(id: url.lastPathComponent, name: info["name"] as? String ?? url.lastPathComponent,
                              date: info["date"] as? Date ?? .distantPast, card: info["card"] as? String)
        }.sorted { $0.date > $1.date }
    }

    /// Copy the NAND and the card while the guest is paused. Call on the emulation queue.
    private func writeCheckpoint(named name: String, id: String, card: URL?) throws {
        let fm = FileManager.default
        let staging = checkpointFolder.appendingPathComponent(".staging-\(UUID().uuidString)", isDirectory: true)
        try fm.createDirectory(at: staging, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        do {
            var paused = false
            if let qmp, (try? qmp.send("query-status") as? [String: Any])?["status"] as? String == "running" {
                try qmp.send("stop")
                paused = true
            }
            defer { if paused { _ = try? qmp?.send("cont") } }
            // The engine maps the NAND file; read it through the cache instead of cloning its on-disk blocks.
            try FirmwareWorkspace.copyBytes(workingNAND, to: staging.appendingPathComponent("camera.nand"))
            var info: [String: Any] = ["name": name, "date": Date()]
            if let card, fm.fileExists(atPath: card.path) {
                try FirmwareWorkspace.clone(card, to: staging.appendingPathComponent("card.img"))
                info["card"] = card.lastPathComponent
            }
            try PropertyListSerialization.data(fromPropertyList: info, format: .xml, options: 0)
                .write(to: staging.appendingPathComponent("info.plist"))
        } catch {
            try? fm.removeItem(at: staging)
            throw error
        }
        let target = checkpointFolder.appendingPathComponent(id, isDirectory: true)
        try? fm.removeItem(at: target)
        try fm.moveItem(at: staging, to: target)
    }

    func saveCheckpoint(named name: String) {
        guard !starting, !inspector.importing else { return }
        let card = cardURL
        inspector.importing = true
        inspector.imageStatus = "Saving checkpoint…"
        queue.async {
            let message: String
            do {
                try self.writeCheckpoint(named: name, id: UUID().uuidString, card: card)
                message = "Saved “\(name)”."
            } catch { message = "Checkpoint failed: \(error.localizedDescription)" }
            DispatchQueue.main.async {
                self.inspector.importing = false
                self.inspector.imageStatus = message
                self.controlNotice = message
                self.reloadCheckpoints()
            }
        }
    }

    /// Restore a checkpoint. Unless `confirmed`, an alert asks first.
    func restoreCheckpoint(_ checkpoint: Checkpoint, confirmed: Bool = false) {
        if !confirmed {
            let confirm = NSAlert()
            confirm.messageText = "Restore “\(checkpoint.name)”?"
            confirm.informativeText = "The camera restarts with the NAND" + (checkpoint.card == nil ? "" : " and card") +
                " from this checkpoint. The current state is kept as “Before last restore”."
            confirm.addButton(withTitle: "Restore")
            confirm.addButton(withTitle: "Cancel")
            guard confirm.runModal() == .alertFirstButtonReturn else { return }
        }
        let card = cardURL
        runImageTask("Restoring checkpoint") {
            let fm = FileManager.default
            let source = self.checkpointFolder.appendingPathComponent(checkpoint.id, isDirectory: true)
            if checkpoint.id != "before-restore" {
                try self.writeCheckpoint(named: "Before last restore", id: "before-restore", card: card)
            }
            self.gracefulStop()
            try self.installWorkingCopy(from: source.appendingPathComponent("camera.nand"), retainPrevious: false)
            let savedCard = source.appendingPathComponent("card.img")
            if let card, checkpoint.card == card.lastPathComponent, fm.fileExists(atPath: savedCard.path) {
                let staged = card.deletingLastPathComponent().appendingPathComponent(".card-\(UUID().uuidString).partial")
                try FirmwareWorkspace.clone(savedCard, to: staged)
                guard rename(staged.path, card.path) == 0 else {
                    try? fm.removeItem(at: staged)
                    throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
                }
            }
            DispatchQueue.main.async { self.reloadCheckpoints() }
            return "Restored “\(checkpoint.name)”."
        }
    }

    func deleteCheckpoint(_ checkpoint: Checkpoint) {
        try? FileManager.default.removeItem(at: checkpointFolder.appendingPathComponent(checkpoint.id, isDirectory: true))
        reloadCheckpoints()
    }

    /// Copy host files onto the card: power the camera off, mount the image, copy, unmount, start again.
    /// `then` runs on the main thread when the copy has finished or failed (or at once when nothing started).
    func injectFiles(_ files: [URL], into directory: String, then: (() -> Void)? = nil) {
        guard let card = cardURL, !files.isEmpty else { then?(); return }
        runImageTask("Copying to the card", then: then) {
            self.gracefulStop()
            let mounted = try SDCardVolume.attach(card)
            defer { SDCardVolume.detach(mounted.device) }
            let fm = FileManager.default
            let target = mounted.mountPoint.appendingPathComponent(directory, isDirectory: true)
            try fm.createDirectory(at: target, withIntermediateDirectories: true)
            for file in files {
                let destination = target.appendingPathComponent(file.lastPathComponent)
                if fm.fileExists(atPath: destination.path) { try fm.removeItem(at: destination) }
                try fm.copyItem(at: file, to: destination)
            }
            return "Copied \(files.count) item\(files.count == 1 ? "" : "s") to the card."
        }
    }

    // MARK: Scripted input

    func run(_ sequence: TestSequence) {
        guard powerOn, ready else { return }
        let token = UUID()
        sequenceToken = token
        sequenceRunning = sequence.name
        func step(_ index: Int) {
            guard sequenceToken == token else { return }
            guard index < sequence.steps.count, powerOn, ready else {
                sequenceRunning = nil
                return
            }
            var delay = 1.5      // long enough for the firmware to draw a menu page
            switch sequence.steps[index] {
            case .tap(let code): tap(code, duration: code == "spc" ? 0.6 : 0.3)
            case .wheel(let ticks): turnWheel(ticks); delay = 0.5
            case .dial(let ticks): turnWheel(ticks, top: true); delay = 0.5
            case .mode(let value): setMode(value)
            case .wait(let seconds): delay = seconds
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + delay) { step(index + 1) }
        }
        step(0)
    }

    func stopSequence() {
        sequenceToken = UUID()
        sequenceRunning = nil
    }
}
