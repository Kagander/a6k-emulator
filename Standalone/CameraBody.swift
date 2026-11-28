import AppKit
import SwiftUI

enum CameraAngle: String, CaseIterable {
    case rear = "Rear"
    case top = "Top"
    case lcd = "LCD"

    var dimensions: CGSize {
        switch self {
        case .rear: return CGSize(width: 1686, height: 933)
        case .top: return CGSize(width: 1774, height: 887)
        case .lcd: return CGSize(width: 640, height: 480)
        }
    }

    var photo: NSImage {
        switch self {
        case .rear, .lcd: return Self.rearPhoto
        case .top: return Self.topPhoto
        }
    }

    private static let rearPhoto = load("camera-rear")
    private static let topPhoto = load("camera-top")

    private static func load(_ name: String) -> NSImage {
        NSImage(contentsOf: Bundle.main.url(forResource: name, withExtension: "png")!)!
    }
}

private struct CameraControl {
    let name: String
    let center: CGPoint
    let size: CGSize
    let command: String

    init(_ name: String, _ x: CGFloat, _ y: CGFloat, _ width: CGFloat, _ height: CGFloat, _ command: String) {
        self.name = name
        self.center = CGPoint(x: x, y: y)
        self.size = CGSize(width: width, height: height)
        self.command = command
    }
}

private final class ControlFeedback: ObservableObject {
    @Published var hovered = false
    @Published var flashing = false
    private var timer: DispatchWorkItem?

    func flash() {
        timer?.cancel()
        flashing = true
        let timer = DispatchWorkItem { [weak self] in
            withAnimation(.easeOut(duration: 0.30)) { self?.flashing = false }
        }
        self.timer = timer
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.24, execute: timer)
    }
}

private struct PhysicalPressStyle: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .offset(y: configuration.isPressed ? 1.5 : 0)
            .brightness(configuration.isPressed ? -0.08 : 0)
    }
}

private struct CameraHotspot: View {
    let control: CameraControl
    let scale: CGFloat
    let action: () -> Void
    var keyboardPressed = false
    var showShortcut = false
    var photo: CameraAngle?
    var onHover: (Bool) -> Void = { _ in }
    @StateObject private var feedback = ControlFeedback()
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Button {
            feedback.flash()
            action()
        } label: {
            let accent = Color(red: 1, green: 0.49, blue: 0.12)
            let active = feedback.flashing || keyboardPressed
            let highlighted = active || feedback.hovered
            let shape = Capsule()
            shape.fill(.clear)
                .overlay {
                    if active, let photo {
                        let width = control.size.width * scale, height = control.size.height * scale
                        let canvas = photo.dimensions
                        Image(nsImage: photo.photo).resizable()
                            .frame(width: canvas.width * scale, height: canvas.height * scale)
                            .position(x: (canvas.width / 2 - control.center.x) * scale + width / 2,
                                      y: (canvas.height / 2 - control.center.y) * scale + height / 2)
                            .frame(width: width, height: height)
                            .offset(y: 1.5).brightness(-0.045).clipShape(shape)
                    }
                    shape.fill(RadialGradient(colors: [accent.opacity(active ? 0.68 : 0.27), accent.opacity(0.02)],
                                              center: .center, startRadius: 0, endRadius: control.size.width * scale * 0.6))
                        .overlay { shape.strokeBorder(accent.opacity(active ? 1 : 0.72), lineWidth: active ? 1.9 : 1) }
                        .overlay(alignment: .top) {
                            if active {
                                Capsule().fill(Color(red: 1, green: 0.85, blue: 0.56))
                                    .frame(width: control.size.width * scale * 0.55, height: 2)
                                    .blur(radius: 1).padding(.top, 2)
                            }
                        }
                        .shadow(color: accent.opacity(active ? 0.85 : 0.48), radius: active ? 11 : 5)
                        .opacity(highlighted ? 1 : 0)
                }
                .frame(width: control.size.width * scale, height: control.size.height * scale)
                .contentShape(shape)
                .offset(y: active ? 1.5 : 0)
                .scaleEffect(active ? 0.97 : 1)
                .shadow(color: active ? .black.opacity(0.7) : .clear, radius: 2, y: -1)
        }
        .buttonStyle(PhysicalPressStyle())
        .overlay(alignment: .top) {
            if feedback.hovered || (showShortcut && control.shortcut != nil) {
                HStack(spacing: 5) {
                    if feedback.hovered { Text(control.name) }
                    if let key = control.shortcut { KeyBadge(value: key) }
                }
                .font(.system(size: 11, weight: .medium))
                .padding(.horizontal, 7).padding(.vertical, 4)
                .background(.regularMaterial, in: Capsule())
                .fixedSize().offset(y: -25)
                .transition(.opacity).allowsHitTesting(false)
                .accessibilityHidden(true)
            }
        }
        .onHover { inside in
            withAnimation(reduceMotion ? nil : .easeOut(duration: 0.13)) { feedback.hovered = inside }
            onHover(inside)
        }
        .accessibilityLabel(control.name)
        .help([control.name, control.shortcut].compactMap { $0 }.joined(separator: " · "))
    }
}

private extension CameraControl {
    var shortcut: String? {
        switch command {
        case "m", "f", "a", "h", "r", "p", "c": return command.uppercased()
        case "ret": return "↵"
        case "backspace": return "⌫"
        case "up": return "↑"
        case "down": return "↓"
        case "left": return "←"
        case "right": return "→"
        case "spc": return "Space"
        case "power": return "O"
        case "eye": return "V"
        case "mode": return "PgUp/PgDn"
        case "bracket_left": return "["
        case "bracket_right": return "]"
        case "control-ccw": return ","
        case "control-cw": return "."
        default: return nil
        }
    }
}

private struct KeyBadge: View {
    let value: String
    var body: some View {
        Text(value).font(.system(size: 10, weight: .semibold, design: .monospaced))
            .padding(.horizontal, 4).padding(.vertical, 1)
            .background(.white.opacity(0.12), in: RoundedRectangle(cornerRadius: 3))
    }
}

private struct WheelSector: Shape {
    let direction: Double
    func path(in rect: CGRect) -> Path {
        let center = CGPoint(x: rect.midX, y: rect.midY)
        let outer = rect.width / 2
        let inner = outer * 0.53
        let start = Angle.degrees(direction - 31), end = Angle.degrees(direction + 31)
        var result = Path()
        result.addArc(center: center, radius: outer, startAngle: start, endAngle: end, clockwise: false)
        result.addArc(center: center, radius: inner, startAngle: end, endAngle: start, clockwise: true)
        result.closeSubpath()
        return result
    }
}

struct CameraBody: View {
    @ObservedObject var camera: Camera

    private static let rear: [CameraControl] = [
        .init("Diopter adjustment dial", 490, 210, 106, 106, "diopter"),
        .init("Flash pop-up", 858, 220, 146, 82, "h"),
        .init("MENU", 1047, 219, 139, 77, "m"),
        .init("AEL / exposure lock", 1241, 207, 125, 125, "a"),
        .init("MOVIE / record", 1585, 227, 49, 83, "r"),
        .init("Fn / function menu", 1255, 391, 100, 100, "f"),
        .init("DISP / up", 1348, 511, 79, 47, "up"),
        .init("ISO / right", 1430, 601, 50, 77, "right"),
        .init("Exposure compensation / down", 1348, 681, 77, 45, "down"),
        .init("Drive mode / left", 1264, 601, 50, 77, "left"),
        .init("Turn control wheel left", 1286, 532, 49, 45, "bracket_left"),
        .init("Turn control wheel right", 1408, 532, 49, 45, "bracket_right"),
        .init("Center / OK", 1348, 597, 110, 110, "ret"),
        .init("Playback", 1255, 803, 105, 103, "p"),
        .init("C2 / delete", 1411, 800, 97, 97, "backspace"),
        .init("Eye sensor", 382, 170, 34, 94, "eye"),
        .init("Mode dial", 1233, 71, 201, 84, "mode"),
        .init("Control dial counterclockwise", 1460, 70, 83, 84, "control-ccw"),
        .init("Control dial clockwise", 1543, 70, 83, 84, "control-cw"),
    ]

    private static let top: [CameraControl] = [
        .init("Shutter release", 1346, 225, 112, 112, "spc"),
        .init("ON/OFF power lever", 1331, 327, 117, 49, "power"),
        .init("C1 / custom button", 1528, 218, 81, 81, "c"),
        .init("Mode dial", 1300, 586, 239, 239, "mode"),
        .init("Control dial counterclockwise", 1508, 594, 104, 184, "control-ccw"),
        .init("Control dial clockwise", 1610, 594, 104, 184, "control-cw"),
    ]

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private static let wheelCenter = CGPoint(x: 1348, y: 597)

    private func rotatePhoto(_ angle: CameraAngle, center: CGPoint, diameter: CGFloat,
                             degrees: Double, scale: CGFloat, ringWidth: CGFloat? = nil) -> some View {
        let size = diameter * scale
        let canvas = angle.dimensions
        let image = Image(nsImage: angle.photo).resizable()
            .frame(width: canvas.width * scale, height: canvas.height * scale)
            .position(x: (canvas.width / 2 - center.x) * scale + size / 2,
                      y: (canvas.height / 2 - center.y) * scale + size / 2)
            .frame(width: size, height: size)
        return image
            .mask {
                if let ringWidth { Circle().strokeBorder(lineWidth: ringWidth * scale) }
                else { Circle() }
            }
            .rotationEffect(.degrees(degrees))
            .animation(reduceMotion || camera.collarPreview != nil ? nil : .easeOut(duration: 0.19), value: degrees)
            .position(x: center.x * scale, y: center.y * scale)
            .allowsHitTesting(false)
            .accessibilityHidden(true)
    }

    private func zones(_ angle: CameraAngle) -> [CameraGestureZone] {
        if angle == .top {
            return [
                .init(kind: .power, rect: CGRect(x: 1240, y: 288, width: 204, height: 82)),
                .init(kind: .mode, rect: CGRect(x: 1180, y: 466, width: 240, height: 240)),
                .init(kind: .topDial, rect: CGRect(x: 1449, y: 485, width: 218, height: 218))
            ]
        }
        return [
            .init(kind: .mode, rect: CGRect(x: 1130, y: 21, width: 205, height: 102)),
            .init(kind: .topDial, rect: CGRect(x: 1415, y: 21, width: 174, height: 102)),
            .init(kind: .rearWheel, rect: CGRect(x: 1238, y: 487, width: 220, height: 220), ring: true)
        ]
    }

    var body: some View {
        Group {
            if camera.angle == .lcd { LCDZoom(camera: camera) }
            else { hardware }
        }.animation(reduceMotion ? nil : .easeInOut(duration: 0.23), value: camera.angle)
    }

    private var hardware: some View {
        GeometryReader { geometry in
            let angle = camera.angle
            let photo = angle.dimensions
            let scale = min(geometry.size.width / photo.width, geometry.size.height / photo.height)
            ZStack(alignment: .topLeading) {
                Image(nsImage: angle.photo).resizable()
                    .frame(width: photo.width * scale, height: photo.height * scale)
                    .accessibilityHidden(true)
                if angle == .top {
                    rotatePhoto(.top, center: CGPoint(x: 1558, y: 594), diameter: 206,
                                degrees: camera.dialRotation, scale: scale)
                    rotatePhoto(.top, center: CGPoint(x: 1300, y: 586), diameter: 224,
                                degrees: camera.modeRotation, scale: scale)
                    rotatePhoto(.top, center: CGPoint(x: 1346, y: 225), diameter: 220,
                                degrees: -35 * (camera.collarPreview ?? (camera.powerOn ? 0 : 1)), scale: scale, ringWidth: 53)
                }
                if angle == .rear {
                    rotatePhoto(.rear, center: Self.wheelCenter, diameter: 217,
                                degrees: camera.wheelRotation, scale: scale, ringWidth: 32)
                    CameraDisplay(frame: camera.powerOn && !camera.viewfinderOnly ? camera.frame : nil,
                                  interpolation: camera.lcdScaling.interpolation)
                        .frame(width: 948 * scale, height: 508 * scale)
                        .position(x: 624 * scale, y: 589.5 * scale)
                    if camera.viewfinderOnly, camera.powerOn {
                        CameraDisplay(frame: camera.frame, interpolation: camera.lcdScaling.interpolation)
                            .clipShape(.rect(cornerRadius: 7 * scale))
                            .frame(width: 170 * scale, height: 118 * scale)
                            .position(x: 254 * scale, y: 160 * scale)
                    }
                    if let direction = ["right": 0.0, "down": 90.0, "left": 180.0, "up": 270.0][camera.hoveredPhysicalControl] {
                        WheelSector(direction: direction)
                            .fill(Color.orange.opacity(0.26))
                            .frame(width: 222 * scale, height: 222 * scale)
                            .position(x: Self.wheelCenter.x * scale, y: Self.wheelCenter.y * scale)
                            .allowsHitTesting(false)
                    }
                }
                ForEach(angle == .rear ? Self.rear : Self.top, id: \.name) { control in
                    Group {
                        if control.command == "mode" {
                            ModeDial(camera: camera, control: control, scale: scale)
                        } else {
                            CameraHotspot(control: control, scale: scale, action: { activate(control) },
                                          keyboardPressed: camera.pressed.contains(control.command), showShortcut: camera.shortcutsVisible,
                                          photo: ["power", "control-ccw", "control-cw"].contains(control.command) ? nil : angle,
                                          onHover: { inside in
                                if inside { camera.hoveredPhysicalControl = control.command }
                                else if camera.hoveredPhysicalControl == control.command { camera.hoveredPhysicalControl = "" }
                            })
                        }
                    }
                    .disabled(control.command == "power" ? camera.starting :
                              ((!camera.ready || !camera.powerOn) && control.command != "eye" &&
                               !(camera.idleSleep && ["m", "p", "spc"].contains(control.command))))
                    .position(x: control.center.x * scale, y: control.center.y * scale)
                    .zIndex(camera.hoveredPhysicalControl == control.command ? 2 : 1)
                }
            }
            .frame(width: photo.width * scale, height: photo.height * scale)
            .background { CameraGestureSurface(camera: camera, zones: zones(angle), scale: scale) }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }

    private func activate(_ control: CameraControl) {
        guard camera.allowsRotaryClick else { return }
        camera.controlNotice = nil
        switch control.command {
        case "power": camera.wakeOrToggle()
        case "spc", "s": camera.tap(control.command, duration: 0.6)
        case "control-ccw": camera.turnControlDial(clockwise: false)
        case "control-cw": camera.turnControlDial(clockwise: true)
        case "bracket_left": camera.turnWheel(-1)
        case "bracket_right": camera.turnWheel(1)
        case "eye": camera.viewfinderOnly.toggle()
        case "diopter":
            camera.controlNotice = "\(control.name) is not modeled by the emulator."
        default: camera.tap(control.command)
        }
    }
}

private struct ModeDial: View {
    @ObservedObject var camera: Camera
    let control: CameraControl
    let scale: CGFloat
    @StateObject private var feedback = ControlFeedback()

    var body: some View {
        CameraHotspot(control: control, scale: scale, action: {
            guard camera.allowsRotaryClick else { return }
            camera.controlNotice = nil
            feedback.hovered.toggle()
        }, showShortcut: camera.shortcutsVisible)
        .popover(isPresented: Binding(get: { feedback.hovered }, set: { feedback.hovered = $0 })) {
            VStack(alignment: .leading, spacing: 5) {
                ForEach(camera.modes, id: \.0) { mode in
                    Button {
                        camera.setMode(mode.0)
                        feedback.hovered = false
                    } label: {
                        HStack {
                            Text(mode.1)
                            Spacer()
                            if camera.mode == mode.0 { Image(systemName: "checkmark") }
                        }.padding(5)
                    }.buttonStyle(.plain)
                }
            }.frame(width: 155).padding(10)
        }
    }
}

private struct CameraDisplay: View {
    let frame: NSImage?
    var interpolation: Image.Interpolation = .medium
    var body: some View {
        ZStack {
            Color(red: 0.035, green: 0.037, blue: 0.040)
            if let frame {
                Image(nsImage: frame).resizable().interpolation(interpolation)
            }
        }
        .accessibilityLabel("Live camera display")
    }
}

private struct LCDZoom: View {
    @ObservedObject var camera: Camera

    var body: some View {
        VStack(spacing: 12) {
            GeometryReader { space in
                let width = min(space.size.width, space.size.height * 16 / 9, 1080)
                ZStack {
                    CameraDisplay(frame: camera.powerOn && !camera.viewfinderOnly ? camera.frame : nil,
                                  interpolation: camera.lcdScaling.interpolation)
                    if camera.viewfinderOnly {
                        Text("Viewfinder active").font(.callout).foregroundStyle(.secondary)
                    }
                }
                .frame(width: width, height: width * 9 / 16)
                .clipShape(.rect(cornerRadius: 6))
                .padding(6).background(.black, in: .rect(cornerRadius: 11))
                .overlay { RoundedRectangle(cornerRadius: 11).strokeBorder(.white.opacity(0.13)) }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }.padding(.horizontal, 18).padding(.top, 12)
            VStack(spacing: 8) {
                HStack(spacing: 8) {
                    pad("MENU", code: "m", key: "M")
                    pad("Fn", code: "f", key: "F")
                    pad("AEL", code: "a", key: "A")
                    pad("C1", code: "c", key: "C")
                    Divider().frame(height: 18)
                    pad("Playback", code: "p", key: "P", icon: "play.rectangle")
                    pad("Delete / C2", code: "backspace", key: "⌫", icon: "trash")
                    Divider().frame(height: 18)
                    pad("Mode dial", code: "mode-", key: "PgDn", icon: "chevron.left.circle") { camera.stepMode(-1) }
                    Text(camera.modes.first { $0.0 == camera.mode }?.1 ?? "")
                        .font(.system(size: 13, weight: .semibold)).frame(minWidth: 70)
                        .help("Mode dial")
                    pad("Mode dial", code: "mode+", key: "PgUp", icon: "chevron.right.circle") { camera.stepMode(1) }
                }
                HStack(spacing: 8) {
                    pad("Turn control wheel left", code: "bracket_left", key: "[", icon: "arrow.counterclockwise") { camera.turnWheel(-1) }
                    pad("Drive", code: "left", key: "←", icon: "chevron.left")
                    pad("DISP", code: "up", key: "↑", icon: "chevron.up")
                    pad("OK", code: "ret", key: "↵")
                    pad("Exposure compensation", code: "down", key: "↓", icon: "chevron.down")
                    pad("ISO", code: "right", key: "→", icon: "chevron.right")
                    pad("Turn control wheel right", code: "bracket_right", key: "]", icon: "arrow.clockwise") { camera.turnWheel(1) }
                    Divider().frame(height: 18)
                    pad("Control dial left", code: "control-ccw", key: ",", icon: "minus") { camera.turnControlDial(clockwise: false) }
                    Text("Dial").font(.system(size: 12)).foregroundStyle(.secondary)
                    pad("Control dial right", code: "control-cw", key: ".", icon: "plus") { camera.turnControlDial(clockwise: true) }
                }
            }
            .padding(.horizontal, 14).padding(.vertical, 8)
            .background(.thinMaterial, in: RoundedRectangle(cornerRadius: 18))
            .disabled(!camera.powerOn || !camera.ready)
            .padding(.bottom, 12)
        }
        .transition(.opacity.combined(with: .scale(scale: 0.98)))
    }

    private func pad(_ name: String, code: String, key: String, icon: String? = nil,
                     action: (() -> Void)? = nil) -> some View {
        Button { if let action { action() } else { camera.tap(code) } } label: {
            HStack(spacing: 4) {
                if let icon { Image(systemName: icon) } else { Text(name) }
                if camera.shortcutsVisible { KeyBadge(value: key) }
            }.font(.system(size: 13, weight: .medium)).frame(minWidth: 28)
        }
        .buttonStyle(.bordered)
        .controlSize(.large)
        .tint(camera.pressed.contains(code) ? .orange : nil)
        .offset(y: camera.pressed.contains(code) ? 1.5 : 0)
        .accessibilityLabel(name)
        .help("\(name) · \(key)")
    }
}
