import AppKit
import SwiftUI

/// Right dock: live telemetry of the engine and the controls that stand in for hardware.
struct InspectorDock: View {
    @ObservedObject var camera: Camera
    @ObservedObject var inspector: InspectorModel
    @State private var gdbPort = "1234"
    @State private var sequence = TestSequence.all[0]
    @State private var lensAtBoot: Bool?

    private var sample: InspectorSample { inspector.sample }
    private var paused: Bool { sample.state == "paused" || sample.state == "debug" || sample.state == "Frozen" }

    var body: some View {
        ScrollView {
            VStack(spacing: 0) {
                execution
                cpu
                gpu
                power
                mmio
                debugger
                hardware
                sequences
                storage
            }
        }
        .background(Bench.panel)
        .controlSize(.small)
    }

    private var execution: some View {
        BenchSection(title: "Execution", trailing: camera.powerOn ? sample.state : "off") {
            Readout(label: "Boot", value: inspector.bootMilestone)
            if let fault = inspector.bootFault {
                Text(fault).font(Bench.readout).foregroundStyle(.red).textSelection(.enabled)
            }
            HStack(spacing: 6) {
                if paused { Button("Resume") { camera.setPaused(false) }.disabled(!camera.ready) }
                else { Button("Pause") { camera.setPaused(true) }.disabled(!camera.ready || !camera.powerOn) }
                Button("Step") { camera.stepCPU() }.disabled(!camera.ready || !paused || camera.gdbTCPPort != nil)
                    .help("Run one instruction on CPU 0 (needs the GDB stub on the private socket)")
                Button("Warm Reset") { camera.softReset() }.disabled(!camera.ready)
            }
        }
    }

    private var cpu: some View {
        BenchSection(title: "CPU", trailing: sample.hostCPU.map { String(format: "engine %.0f%%", $0) }) {
            if sample.cores.isEmpty {
                Meter(label: "vCPU", value: nil)
            }
            ForEach(sample.cores) { core in
                Meter(label: "vCPU \(core.id)", value: core.utilization.map { $0 / 100 })
            }
            Readout(label: "Engine memory",
                    value: sample.residentBytes == 0 ? "N/A"
                        : ByteCountFormatter.string(fromByteCount: Int64(sample.residentBytes), countStyle: .memory))
            Text("Host time of the four Cortex-A5 threads. Guest instruction rate is not measured.")
                .font(.system(size: 10)).foregroundStyle(.tertiary)
        }
    }

    private var gpu: some View {
        let reading = camera.powerOn ? sample.gpu : nil
        func rate(_ value: Double?, _ format: String) -> String { value.map { String(format: format, $0) } ?? "N/A" }
        return BenchSection(title: "GPU", trailing: "\(camera.gpuThreads) shader threads") {
            Meter(label: "Busy", value: reading?.busy)
            Readout(label: "Draw calls", value: rate(reading?.draws, "%.0f /s"))
            Readout(label: "Shaded pixels", value: rate(reading?.megapixels, "%.2f Mpx/s"))
            Readout(label: "Command lists", value: rate(reading?.lists, "%.0f /s"))
            Readout(label: "Fills and blits", value: rate(reading?.fills, "%.0f /s"))
            Readout(label: "LCD updates", value: camera.powerOn ? String(format: "%.1f fps", sample.lcdFPS) : "N/A")
        }
    }

    private var power: some View {
        BenchSection(title: "Power and clocks") {
            Readout(label: "Power", value: camera.idleSleep ? "Power save (warm off)" : (camera.powerOn ? "On" : "Off"),
                    tint: camera.powerOn ? .primary : .secondary)
            Readout(label: "Boot mode", value: camera.bootMode == .updater ? "Firmware updater" : "Normal")
            Readout(label: "Mode dial", value: camera.modes.first { $0.0 == camera.mode }?.1 ?? "—")
            Readout(label: "LCD", value: camera.powerOn ? sample.lcd : "N/A")
            Readout(label: "Clock tree", value: "N/A", tint: .secondary)
            Readout(label: "Battery", value: "N/A", tint: .secondary)
            Text("The engine has no clock-tree or battery model yet, so the firmware sees a fixed supply.")
                .font(.system(size: 10)).foregroundStyle(.tertiary)
        }
    }

    private var mmio: some View {
        BenchSection(title: "MMIO activity") {
            Toggle("Trace device registers", isOn: $camera.mmioTrace)
            if camera.mmioTrace {
                if sample.mmio.isEmpty {
                    Text("No device events in the last second.").font(Bench.label).foregroundStyle(.secondary)
                }
                ForEach(sample.mmio.prefix(10)) { event in
                    Readout(label: event.name, value: String(format: "%.0f /s", event.rate))
                }
                Text("Counts the engine's cxd_*, dmp_* and a6k_* trace events. Tracing slows the guest and fills the trace log.")
                    .font(.system(size: 10)).foregroundStyle(.tertiary)
            } else {
                Readout(label: "NAND", value: "\(sample.nandReads) rd · \(sample.nandWrites) wr")
            }
        }
    }

    private var debugger: some View {
        let command = camera.gdbTCPPort.map { "target remote 127.0.0.1:\($0)" } ?? "target remote \(camera.gdbSocketPath)"
        return BenchSection(title: "Debugger", trailing: camera.ready ? "listening" : "off") {
            HStack(spacing: 6) {
                Text(command).font(Bench.readout).lineLimit(1).truncationMode(.middle).textSelection(.enabled)
                Spacer(minLength: 4)
                Button { NSPasteboard.general.clearContents(); NSPasteboard.general.setString(command, forType: .string) } label: {
                    Image(systemName: "doc.on.doc")
                }.help("Copy the GDB command").accessibilityLabel("Copy the GDB command")
            }
            HStack(spacing: 6) {
                Toggle("TCP port", isOn: Binding(
                    get: { camera.gdbTCPPort != nil },
                    set: { camera.setGDB(tcpPort: $0 ? (Int(gdbPort).flatMap { (1024...65535).contains($0) ? $0 : nil } ?? 1234) : nil) }))
                    .disabled(!camera.ready)
                TextField("1234", text: $gdbPort).frame(width: 60).disabled(camera.gdbTCPPort != nil)
            }
            Toggle("Freeze on panic or segfault", isOn: $camera.freezeOnGuestFault)
        }
    }

    private var hardware: some View {
        BenchSection(title: "Hardware") {
            Toggle("E-mount kit lens attached", isOn: $camera.virtualLensAttached)
                .onChange(of: camera.virtualLensAttached) { old, _ in if lensAtBoot == nil { lensAtBoot = old } }
            if let lensAtBoot, lensAtBoot != camera.virtualLensAttached {
                HStack {
                    Text("Takes effect at the next start.").font(Bench.label).foregroundStyle(.orange)
                    Spacer()
                    Button("Restart") { self.lensAtBoot = nil; camera.start() }.disabled(camera.starting)
                }
            }
            Toggle("Eye at the viewfinder", isOn: $camera.viewfinderOnly)
            Toggle("Speaker", isOn: $camera.speaker)
                .help("The camera's beeps through the Mac's sound output. Needs Setup › Audio signals On in the camera.")
            Toggle("Keep awake", isOn: $camera.keepAwake)
                .help("Presses the flash pop-up button every 30 s, which holds off the camera's power save")
            HStack {
                Text("Battery").font(Bench.label).foregroundStyle(.secondary)
                Slider(value: .constant(1.0)).disabled(true)
                Text("N/A").font(Bench.readout).foregroundStyle(.tertiary)
            }.help("The engine has no battery model yet")
            Button("Cut Power…", role: .destructive) { camera.confirmVirtualPowerCut() }
                .disabled(!camera.ready || camera.starting || camera.inspector.importing)
                .help("Stop the engine without a guest shutdown")
        }
    }

    private var sequences: some View {
        BenchSection(title: "Test sequences") {
            Picker("Sequence", selection: $sequence) {
                ForEach(TestSequence.all) { Text($0.name).tag($0) }
            }.labelsHidden()
            HStack {
                if camera.sequenceRunning != nil {
                    Button("Stop") { camera.stopSequence() }
                    ProgressView().controlSize(.small)
                } else {
                    Button("Run") { camera.run(sequence) }.disabled(!camera.ready || !camera.powerOn)
                }
                Spacer()
                Text("\(sequence.steps.count) steps").font(Bench.readout).foregroundStyle(.tertiary)
            }
        }
    }

    private var storage: some View {
        BenchSection(title: "Storage activity") {
            Readout(label: "NAND reads", value: sample.nandReads.formatted())
            Readout(label: "NAND writes", value: sample.nandWrites.formatted())
            Readout(label: "Last NAND access", value: sample.nandLast)
            Readout(label: "Card", value: sample.sdActivity)
            Readout(label: "NVRAM", value: "\(inspector.changes.count) properties changed")
        }
    }
}
