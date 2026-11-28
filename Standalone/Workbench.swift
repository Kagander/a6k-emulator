import AppKit
import SwiftUI

/// Shared look of the workbench: a dark bench with instrument-style readouts around the camera.
enum Bench {
    static let background = Color(red: 0.068, green: 0.079, blue: 0.095)
    static let panel = Color(red: 0.088, green: 0.100, blue: 0.118)
    static let well = Color(red: 0.052, green: 0.060, blue: 0.073)
    static let hairline = Color.white.opacity(0.08)
    static let readout = Font.system(size: 11, design: .monospaced)
    static let label = Font.system(size: 11)
}

struct BenchSection<Content: View>: View {
    let title: String
    var trailing: String? = nil
    @ViewBuilder var content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack {
                Text(title).font(.system(size: 11, weight: .semibold)).foregroundStyle(.secondary)
                Spacer()
                if let trailing { Text(trailing).font(Bench.readout).foregroundStyle(.tertiary) }
            }
            content
        }
        .padding(.horizontal, 12).padding(.vertical, 10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .overlay(alignment: .bottom) { Bench.hairline.frame(height: 1) }
    }
}

struct Readout: View {
    let label: String
    let value: String
    var tint: Color = .primary

    var body: some View {
        HStack(alignment: .firstTextBaseline) {
            Text(label).font(Bench.label).foregroundStyle(.secondary)
            Spacer(minLength: 8)
            Text(value).font(Bench.readout).foregroundStyle(tint).lineLimit(1).truncationMode(.middle)
                .textSelection(.enabled)
        }
    }
}

struct Meter: View {
    let label: String
    /// 0...1, or nil when the engine has no reading.
    let value: Double?
    var detail: String? = nil

    var body: some View {
        HStack(spacing: 8) {
            Text(label).font(Bench.label).foregroundStyle(.secondary).frame(width: 46, alignment: .leading)
            GeometryReader { geometry in
                ZStack(alignment: .leading) {
                    Capsule().fill(Color.white.opacity(0.07))
                    Capsule().fill(Color.orange.opacity(0.85))
                        .frame(width: max(0, geometry.size.width * min(1, max(0, value ?? 0))))
                }
            }.frame(height: 5)
            Text(detail ?? value.map { String(format: "%3.0f%%", $0 * 100) } ?? "N/A")
                .font(Bench.readout).foregroundStyle(value == nil ? .tertiary : .primary)
                .frame(width: 44, alignment: .trailing)
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(label)
        .accessibilityValue(detail ?? value.map { "\(Int($0 * 100)) percent" } ?? "Not available")
    }
}

struct BenchEmpty: View {
    let title: String
    let detail: String

    var body: some View {
        VStack(spacing: 6) {
            Text(title).font(.system(size: 13, weight: .medium))
            Text(detail).font(.system(size: 11)).foregroundStyle(.secondary).multilineTextAlignment(.center)
        }.padding(20).frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

/// Divider that resizes the dock next to it.
private struct DockHandle: View {
    @Binding var size: Double
    let range: ClosedRange<Double>
    /// +1 when dragging right/down grows the dock, -1 when it shrinks it.
    let direction: Double
    let vertical: Bool
    @State private var start: Double?

    var body: some View {
        Bench.hairline
            .frame(width: vertical ? 1 : nil, height: vertical ? nil : 1)
            .overlay {
                Color.clear.frame(width: vertical ? 9 : nil, height: vertical ? nil : 9).contentShape(.rect)
                    .onHover { inside in
                        if inside { (vertical ? NSCursor.resizeLeftRight : NSCursor.resizeUpDown).push() } else { NSCursor.pop() }
                    }
                    .gesture(DragGesture(minimumDistance: 1, coordinateSpace: .global)
                        .onChanged { drag in
                            let origin = start ?? size
                            start = origin
                            let delta = vertical ? drag.translation.width : drag.translation.height
                            size = min(range.upperBound, max(range.lowerBound, origin + delta * direction))
                        }
                        .onEnded { _ in start = nil })
            }
            .zIndex(5)
    }
}

struct WorkbenchView: View {
    @ObservedObject var camera: Camera
    @AppStorage("dock.tools") private var showTools = true
    @AppStorage("dock.inspector") private var showInspector = true
    @AppStorage("dock.console") private var showConsole = true
    @AppStorage("dock.tools.width") private var toolsWidth = 320.0
    @AppStorage("dock.inspector.width") private var inspectorWidth = 290.0
    @AppStorage("dock.console.height") private var consoleHeight = 230.0

    var body: some View {
        VStack(spacing: 0) {
            BenchToolbar(camera: camera, showTools: $showTools, showInspector: $showInspector, showConsole: $showConsole)
            Bench.hairline.frame(height: 1)
            HStack(spacing: 0) {
                if showTools {
                    ToolsDock(camera: camera, inspector: camera.inspector, shell: camera.shell, apps: camera.apps)
                        .frame(width: toolsWidth)
                    DockHandle(size: $toolsWidth, range: 290...480, direction: 1, vertical: true)
                }
                VStack(spacing: 0) {
                    CameraBody(camera: camera).padding(.horizontal, 18).padding(.top, 14).padding(.bottom, 6)
                    CameraBar(camera: camera)
                }.frame(minWidth: 420, maxWidth: .infinity, maxHeight: .infinity)
                if showInspector {
                    DockHandle(size: $inspectorWidth, range: 250...420, direction: -1, vertical: true)
                    InspectorDock(camera: camera, inspector: camera.inspector)
                        .frame(width: inspectorWidth)
                }
            }
            if showConsole {
                DockHandle(size: $consoleHeight, range: 130...520, direction: -1, vertical: false)
                ConsoleStrip(camera: camera, inspector: camera.inspector, shell: camera.shell)
                    .frame(height: consoleHeight)
            }
        }
        .background(Bench.background)
        .preferredColorScheme(.dark)
        .frame(minWidth: 1040, minHeight: 660)
        .onAppear {
            camera.setTelemetry("workbench", active: showInspector || showConsole)
            camera.reloadCheckpoints()
        }
        .onChange(of: showInspector || showConsole) { _, active in camera.setTelemetry("workbench", active: active) }
        .onReceive(NotificationCenter.default.publisher(for: NSWindow.didResignKeyNotification)) { notification in
            if (notification.object as? NSWindow)?.title == AppInfo.name { camera.releaseTransientControls() }
        }
    }
}

/// Machine controls along the top: power, boot, checkpoints, camera view, status and dock switches.
private struct BenchToolbar: View {
    @ObservedObject var camera: Camera
    @Binding var showTools: Bool
    @Binding var showInspector: Bool
    @Binding var showConsole: Bool

    private var statusColor: Color {
        camera.status == "Running" ? .green : (camera.status == "Off" ? .gray : .orange)
    }

    var body: some View {
        HStack(spacing: 8) {
            dockToggle("sidebar.left", "Tools dock · ⌥⌘T", $showTools)
            Divider().frame(height: 18)
            Button { camera.wakeOrToggle() } label: {
                Label("Power", systemImage: "power").foregroundStyle(camera.powerOn ? Color.orange : Color.primary)
            }
            .accessibilityValue(camera.powerOn ? "On" : "Off").help("Power · O")
            .disabled(camera.starting || camera.inspector.importing)
            Button { camera.start() } label: { Label("Restart", systemImage: "arrow.clockwise") }
                .help("Cold restart of the engine · ⌘R").disabled(camera.starting)
            Menu {
                Section("Reset without restarting the engine") {
                    Button(camera.idleSleep ? "Wake Up" : "Warm Reset") { camera.softReset() }.disabled(!camera.ready)
                }
                Section("Cold boot into") {
                    Button("Shooting Screen") { camera.bootMode = .normal; camera.start() }
                    Button("Menu") { camera.bootMode = .normal; camera.start(thenNavigate: "m") }
                    Button("Playback") { camera.bootMode = .normal; camera.start(thenNavigate: "p") }
                    Button("Firmware Updater") { camera.bootMode = .updater; camera.start() }
                }
            } label: { Label("Boot", systemImage: "bolt.horizontal") }
                .menuStyle(.button).fixedSize().disabled(camera.starting || camera.inspector.importing)
                .help("Warm reset, wake-up and boot modes")
            Menu {
                Button("Save Checkpoint") { camera.saveCheckpoint(named: Checkpoint.defaultName()) }
                if !camera.checkpoints.isEmpty {
                    Section("Restore") {
                        ForEach(camera.checkpoints.prefix(8)) { checkpoint in
                            Button(checkpoint.name) { camera.restoreCheckpoint(checkpoint) }
                        }
                    }
                }
            } label: { Label("Checkpoint", systemImage: "clock.arrow.circlepath") }
                .menuStyle(.button).fixedSize().disabled(camera.starting || camera.inspector.importing)
                .help("Save or restore the NAND and card · ⇧⌘S")

            Spacer(minLength: 8)
            Picker("Camera view", selection: $camera.angle) {
                ForEach(CameraAngle.allCases, id: \.self) { Text($0.rawValue).tag($0) }
            }.pickerStyle(.segmented).labelsHidden().frame(width: 190).help("Camera view · ⌘1 ⌘2 ⌘3")
            Spacer(minLength: 8)

            HStack(spacing: 6) {
                Circle().fill(statusColor).frame(width: 7, height: 7)
                Text(camera.idleSleep ? "Power save" : camera.status)
                    .font(.system(size: 12)).foregroundStyle(.secondary).lineLimit(1)
            }.help(camera.idleSleep ? "Press Menu, Playback or the shutter to wake the camera" : camera.status)
            Text(camera.gdbTCPPort.map { "GDB :\($0)" } ?? "GDB socket")
                .font(Bench.readout).foregroundStyle(camera.ready ? Color.primary : Color.secondary)
                .padding(.horizontal, 7).padding(.vertical, 3)
                .background(Color.white.opacity(0.07), in: Capsule())
                .help(camera.gdbTCPPort.map { "target remote 127.0.0.1:\($0)" } ?? "target remote \(camera.gdbSocketPath)")
            Divider().frame(height: 18)
            dockToggle("rectangle.bottomthird.inset.filled", "Console · ⌘`", $showConsole)
            dockToggle("sidebar.right", "Inspector dock · ⌥⌘I", $showInspector)
            SettingsLink { Image(systemName: "gearshape") }.help("Settings · ⌘,")
        }
        .buttonStyle(.bordered).controlSize(.regular)
        .padding(.horizontal, 12).frame(height: 46)
        .background(Bench.panel)
    }

    private func dockToggle(_ icon: String, _ help: String, _ binding: Binding<Bool>) -> some View {
        Button { binding.wrappedValue.toggle() } label: {
            Image(systemName: icon).foregroundStyle(binding.wrappedValue ? Color.orange : Color.secondary)
        }
        .help(help).accessibilityLabel(help).accessibilityValue(binding.wrappedValue ? "Shown" : "Hidden")
    }
}

/// Controls that belong to the camera itself, directly under the render.
private struct CameraBar: View {
    @ObservedObject var camera: Camera

    var body: some View {
        HStack(spacing: 8) {
            FocusPill(camera: camera)
            Button { camera.tap("spc", duration: 0.6) } label: { Label("Shutter", systemImage: "camera.shutter.button") }
                .disabled(!camera.ready || (!camera.powerOn && !camera.idleSleep)).help("Shutter · Space")
            Button { camera.viewfinderOnly.toggle() } label: {
                Text("EVF").foregroundStyle(camera.viewfinderOnly ? Color.orange : Color.primary)
            }.accessibilityValue(camera.viewfinderOnly ? "On" : "Off").help("Viewfinder-only display · V")
            Button { camera.saveScreenshot() } label: { Label("Screenshot", systemImage: "camera.viewfinder") }
                .disabled(!camera.powerOn || camera.frame == nil).help("Save the LCD to Pictures · ⌘S")
            Button { camera.shortcutsVisible.toggle() } label: { Image(systemName: "keyboard") }
                .tint(camera.shortcutsVisible ? .orange : nil)
                .accessibilityLabel("Show keycaps").accessibilityValue(camera.shortcutsVisible ? "Shown" : "Hidden")
                .help("Show keyboard keys on the camera · ? or ⌘/")
            Spacer(minLength: 8)
            Text(camera.controlNotice ?? camera.sequenceRunning.map { "Running “\($0)”" } ?? "Camera firmware 3.21")
                .font(Bench.readout)
                .foregroundStyle(camera.controlNotice == nil && camera.sequenceRunning == nil ? Color.secondary : Color.orange)
                .lineLimit(1).truncationMode(.middle)
        }
        .buttonStyle(.bordered).controlSize(.regular)
        .padding(.horizontal, 18).padding(.bottom, 12).padding(.top, 4)
    }
}
