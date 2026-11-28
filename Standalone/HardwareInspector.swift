import AppKit
import Darwin
import SwiftUI

struct CPUReading: Identifiable {
    let id: Int
    let utilization: Double?
}

struct GPUReading {
    var busy = 0.0          // share of host time the GPU worker spent in jobs
    var draws = 0.0         // per second
    var megapixels = 0.0    // shaded, per second
    var lists = 0.0         // P3D command lists per second
    var fills = 0.0         // PSC fills and PPF jobs per second
}

struct MMIOReading: Identifiable {
    let name: String
    let rate: Double
    var id: String { name }
}

struct InspectorSample {
    var gpu: GPUReading?
    var mmio: [MMIOReading] = []
    var cores: [CPUReading] = []
    var hostCPU: Double?
    var residentBytes: UInt64 = 0
    var state = "Connecting"
    var lcd = "Waiting"
    var lcdFPS = 0.0
    var nandReads = 0
    var nandWrites = 0
    var nandLast = "No transactions observed"
    var sdActivity = "No card attached"
}

struct InspectorLine: Identifiable {
    let id = UUID()
    let source: String
    let message: String
    var severity: String? = nil

    var level: String {
        if let severity { return severity }
        let line = message.lowercased()
        if ["error", "fail", "panic", "fatal"].contains(where: line.contains) { return "Errors" }
        if ["warn", "timeout"].contains(where: line.contains) { return "Warnings" }
        return "Info"
    }
}

struct BackupChange: Identifiable {
    let id: UInt32
    let previous: Data
    let current: Data
    var property: String { String(format: "0x%08X", id) }

    static func properties(in data: Data) -> [UInt32: Data]? {
        guard data.count >= 0x100, data.word(at: 0) == 0x82ec0000,
              let format = String(data: data[12..<15], encoding: .ascii), ["BK2", "BK4"].contains(format) else {
            return nil
        }
        let subsystems = Int(data.word(at: 0x10))
        let properties = Int(data.word(at: 0x14))
        let payload = Int(data.word(at: 0x18))
        let size = Int(data.word(at: 0x1c))
        let entrySize = format == "BK4" ? 6 : 5
        let table = 0x100 + 6 * subsystems
        guard (1...4096).contains(subsystems), (1...100_000).contains(properties),
              table + entrySize * properties <= payload, payload + size <= data.count else { return nil }
        var result: [UInt32: Data] = [:]
        for subsystem in 0..<subsystems {
            let offset = 0x100 + 6 * subsystem
            let count = Int(data.word(at: offset, bytes: 2))
            let first = Int(data.word(at: offset + 2))
            guard first + count <= properties else { continue }
            for index in 0..<count {
                let pointer = data.word(at: table + (first + index + 1) * entrySize - 4)
                let length = Int(pointer >> 24)
                let start = Int(pointer & 0xffffff)
                guard length > 0, length < 255, start >= payload, start + length <= payload + size else { continue }
                result[UInt32(subsystem << 16 | index)] = data[start..<(start + length)]
            }
        }
        return result
    }
}

final class InspectorModel: ObservableObject {
    @Published var sample = InspectorSample()
    @Published var lines: [InspectorLine] = []
    @Published var changes: [BackupChange] = []
    @Published var backupStatus = "Waiting for guest Backup.bin"
    @Published var dfeStatus = "Waiting for a DFE memory sample"
    @Published var search = ""
    @Published var source = "All"
    @Published var level = "All"
    @Published var firmwareChecks: [FirmwareCheck] = []
    @Published var partitions: [FirmwarePartition] = []
    @Published var imageStatus = "Bundled clean NAND snapshot"
    @Published var importing = false
    @Published var bootMilestone = "Waiting for boot"
    @Published var bootFault: String?

    var filteredLines: [InspectorLine] {
        lines.filter { line in
            (source == "All" || line.source == source) &&
            (level == "All" || line.level == level) &&
            (search.isEmpty || line.message.localizedCaseInsensitiveContains(search))
        }
    }

    func append(_ incoming: [InspectorLine]) {
        guard !incoming.isEmpty else { return }
        lines.append(contentsOf: incoming)
        if lines.count > 6000 { lines.removeFirst(lines.count - 5000) }
    }

    func export() {
        let picker = NSSavePanel()
        picker.nameFieldStringValue = "A6K-inspector.log"
        guard picker.runModal() == .OK, let url = picker.url else { return }
        do {
            try filteredLines.map { "[\($0.source)] \($0.message)" }.joined(separator: "\n")
                .write(to: url, atomically: true, encoding: .utf8)
        } catch {
            imageStatus = error.localizedDescription
        }
    }
}

struct ProcessTelemetry {
    private var previous: [String: UInt64] = [:]
    private var last: TimeInterval?
    private static let taskTimeScale: Double = {
        var timebase = mach_timebase_info_data_t()
        guard mach_timebase_info(&timebase) == KERN_SUCCESS, timebase.denom != 0 else { return 1 }
        return Double(timebase.numer) / Double(timebase.denom)
    }()

    mutating func sample(pid: Int32, cpuIDs: [Int]) -> (Double?, UInt64, [CPUReading]) {
        let now = ProcessInfo.processInfo.systemUptime
        let elapsed = last.map { now - $0 } ?? 0
        last = now
        var times: [String: UInt64] = [:]
        var task = proc_taskinfo()
        let taskSize = Int32(MemoryLayout<proc_taskinfo>.size)
        let gotTask = proc_pidinfo(pid, PROC_PIDTASKINFO, 0, &task, taskSize) == taskSize
        if gotTask { times["process"] = task.pti_total_user + task.pti_total_system }
        var threadIDs = [UInt64](repeating: 0, count: 128)
        let size = threadIDs.withUnsafeMutableBytes { bytes in
            proc_pidinfo(pid, PROC_PIDLISTTHREADS, 0, bytes.baseAddress, Int32(bytes.count))
        }
        for id in threadIDs.prefix(max(0, Int(size) / MemoryLayout<UInt64>.size)) {
            var info = proc_threadinfo()
            let length = Int32(MemoryLayout<proc_threadinfo>.size)
            let result = proc_pidinfo(pid, PROC_PIDTHREADID64INFO, id, &info, length)
            guard result == length || proc_pidinfo(pid, PROC_PIDTHREADINFO, id, &info, length) == length else { continue }
            let name = withUnsafeBytes(of: &info.pth_name) {
                String(decoding: $0.prefix(while: { $0 != 0 }), as: UTF8.self)
            }
            times[name] = info.pth_user_time + info.pth_system_time
        }
        let old = previous
        previous = times
        func utilization(_ name: String) -> Double? {
            guard elapsed > 0, let first = old[name], let second = times[name], second >= first else { return nil }
            return Double(second - first) / (elapsed * 10_000_000)
        }
        // libproc reports task totals in Mach ticks and thread totals in nanoseconds.
        let processCPU = utilization("process").map { $0 * Self.taskTimeScale }
        return (processCPU, gotTask ? task.pti_resident_size : 0,
                cpuIDs.map { CPUReading(id: $0, utilization: utilization("CPU \($0)/TCG")) })
    }
}

struct InspectorWindow: View {
    @ObservedObject var camera: Camera
    @ObservedObject var inspector: InspectorModel

    var body: some View {
        TabView {
            storage.tabItem { Label("NAND & SD", systemImage: "internaldrive") }
            backup.tabItem { Label("NVRAM", systemImage: "memorychip") }
            firmware.tabItem { Label("Firmware", systemImage: "shippingbox") }
            NANDStudioPanel(camera: camera, studio: camera.nandStudio)
                .tabItem { Label("Filesystem", systemImage: "folder") }
        }
        .padding(16)
        .frame(minWidth: 720, minHeight: 510)
        .onAppear { camera.setTelemetry("nand-studio", active: true) }
        .onDisappear { camera.setTelemetry("nand-studio", active: false) }
    }

    private var storage: some View {
        Form {
            Section("Physical NAND") {
                LabeledContent("Read transactions", value: inspector.sample.nandReads.formatted())
                LabeledContent("Write transactions", value: inspector.sample.nandWrites.formatted())
                LabeledContent("Last access", value: inspector.sample.nandLast)
                Text("The MUMIN translation layer remaps logical partitions. QEMU reports physical blocks and pages here.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section("Virtual SD") { Text(inspector.sample.sdActivity) }
            Section("Imported logical partition map") {
                if inspector.partitions.isEmpty { Text("Import a logical NAND dump to see partition boundaries.") }
                ForEach(inspector.partitions) { partition in
                    LabeledContent(partition.name, value: String(format: "0x%08llX · %llu bytes", partition.offset, partition.capacity))
                }
            }
        }.formStyle(.grouped)
    }

    private var backup: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(inspector.backupStatus).foregroundStyle(.secondary)
            Table(inspector.changes) {
                TableColumn("Property ID", value: \.property)
                TableColumn("Previous") { Text(hex($0.previous)).textSelection(.enabled) }
                TableColumn("Current") { Text(hex($0.current)).textSelection(.enabled) }
            }.font(.system(.caption, design: .monospaced))
            Text("Read-only samples of fixed-size properties in the guest’s Backup.bin RAM copy.")
                .font(.caption).foregroundStyle(.secondary)
        }.padding(12)
    }

    private func hex(_ bytes: Data) -> String {
        bytes.prefix(24).map { String(format: "%02X", $0) }.joined(separator: " ") + (bytes.count > 24 ? " …" : "")
    }

    private var firmware: some View {
        Form {
            Section("Boot mode") {
                Picker("On next boot", selection: $camera.bootMode) {
                    ForEach(Camera.BootMode.allCases, id: \.self) { Text($0.rawValue) }
                }
                Button("Restart into Selected Mode") { camera.start() }.disabled(camera.starting || inspector.importing)
                Toggle("Route guest console to UART 2 on next boot", isOn: $camera.serialConsole)
            }
            Section("Private virtual NAND") {
                Text(inspector.imageStatus).textSelection(.enabled)
                HStack {
                    Button("Import NAND…") { camera.chooseNAND() }
                    Button("Apply Partitions…") { camera.choosePartitions() }
                    Button("Reset Virtual NAND to Clean Snapshot") { camera.resetVirtualNAND() }
                }.disabled(camera.starting || inspector.importing)
                Text("Partition updates use an imported logical NAND as their base. Writes go to a local working copy.")
                    .font(.caption).foregroundStyle(.secondary)
                ForEach(inspector.firmwareChecks) { check in
                    LabeledContent(check.name, value: "\(check.result.rawValue) · \(check.detail)")
                }
            }
        }.formStyle(.grouped)
    }
}
