import AppKit
import SwiftUI

struct CameraGestureZone {
    enum Kind { case rearWheel, topDial, mode, power }
    let kind: Kind
    let rect: CGRect
    var ring = false
}

struct CameraGestureSurface: NSViewRepresentable {
    let camera: Camera
    let zones: [CameraGestureZone]
    let scale: CGFloat

    func makeNSView(context: Context) -> Surface { Surface() }

    func updateNSView(_ view: Surface, context: Context) {
        view.camera = camera
        view.zones = zones
        view.scale = scale
    }

    final class Surface: NSView {
        weak var camera: Camera?
        var zones: [CameraGestureZone] = []
        var scale = 1.0
        private var monitor: Any?
        private var drag: (zone: CameraGestureZone, point: CGPoint, ticks: Int, meaningful: Bool)?
        private var scroll: CGFloat = 0
        private var scrollKind: CameraGestureZone.Kind?
        override var isFlipped: Bool { true }

        override func viewDidMoveToWindow() {
            super.viewDidMoveToWindow()
            if let monitor { NSEvent.removeMonitor(monitor); self.monitor = nil }
            guard window != nil else { return }
            monitor = NSEvent.addLocalMonitorForEvents(matching: [.scrollWheel, .leftMouseDown, .leftMouseDragged, .leftMouseUp]) {
                [weak self] event in
                guard let self else { return event }
                return self.handle(event)
            }
        }

        deinit { if let monitor { NSEvent.removeMonitor(monitor) } }

        private func zone(at p: CGPoint) -> CameraGestureZone? {
            guard bounds.contains(p) else { return nil }
            return zones.first { zone in
                let x = (p.x / scale - zone.rect.midX) / (zone.rect.width / 2)
                let y = (p.y / scale - zone.rect.midY) / (zone.rect.height / 2)
                let distance = x * x + y * y
                return distance <= 1 && (!zone.ring || distance >= 0.35)
            }
        }

        private func handle(_ event: NSEvent) -> NSEvent? {
            guard let window, let camera, event.window === window, window.isKeyWindow else { return event }
            let point = convert(event.locationInWindow, from: nil)
            switch event.type {
            case .scrollWheel:
                guard let zone = zone(at: point), zone.kind != .power, camera.powerOn, camera.ready else { return event }
                guard event.momentumPhase.isEmpty else { return nil }
                if scrollKind != zone.kind || event.phase == .began { scroll = 0 }
                scrollKind = zone.kind
                let delta = event.scrollingDeltaY
                if event.hasPreciseScrollingDeltas {
                    scroll += delta
                    let ticks = Int(scroll / 13)
                    if ticks != 0 { scroll -= CGFloat(ticks) * 13; turn(zone.kind, ticks, camera) }
                } else if delta != 0 { turn(zone.kind, delta > 0 ? 1 : -1, camera) }
                return nil
            case .leftMouseDown:
                drag = zone(at: point).map { ($0, point, 0, false) }
            case .leftMouseDragged:
                guard var current = drag else { break }
                if current.zone.kind == .power {
                    let delta = point.x - current.point.x
                    if abs(delta) >= 5 || current.meaningful {
                        current.meaningful = true
                        let initial = camera.powerOn ? 0.0 : 1.0
                        camera.collarPreview = min(1, max(0, initial + delta / 28))
                    }
                } else {
                    let ticks = Int((current.point.y - point.y) / 15)
                    if ticks != current.ticks {
                        current.meaningful = true
                        turn(current.zone.kind, ticks - current.ticks, camera)
                        current.ticks = ticks
                    }
                }
                drag = current
            case .leftMouseUp:
                if let current = drag, current.meaningful {
                    camera.rotaryClickSuppressedUntil = ProcessInfo.processInfo.systemUptime + 0.15
                    if current.zone.kind == .power, let preview = camera.collarPreview {
                        camera.collarPreview = nil
                        camera.setPower(preview < 0.5)
                    }
                }
                drag = nil
            default: break
            }
            return event
        }

        private func turn(_ kind: CameraGestureZone.Kind, _ ticks: Int, _ camera: Camera) {
            switch kind {
            case .rearWheel: camera.turnWheel(ticks)
            case .topDial: camera.turnWheel(ticks, top: true)
            case .mode:
                if camera.powerOn, camera.ready { camera.stepMode(ticks) }
            case .power: break
            }
        }

        override func hitTest(_ point: NSPoint) -> NSView? { nil }
    }
}

struct FocusPill: View {
    @ObservedObject var camera: Camera

    var body: some View {
        Label("Focus", systemImage: camera.focusLocked ? "lock" : "viewfinder")
            .font(.system(size: 13, weight: .medium))
            .padding(.horizontal, 12).padding(.vertical, 7)
            .background(camera.focusHeld ? Color.orange.opacity(0.25) : Color.white.opacity(0.075), in: Capsule())
            .overlay { Capsule().strokeBorder(Color.white.opacity(camera.focusHeld ? 0.2 : 0.06)) }
            .offset(y: camera.focusHeld ? 1.3 : 0)
            .contentShape(Capsule())
            .gesture(DragGesture(minimumDistance: 0)
                .onChanged { _ in camera.beginFocusPress() }
                .onEnded { _ in camera.endFocusPress() })
            .disabled(!camera.ready || (!camera.powerOn && !camera.idleSleep))
            .accessibilityElement(children: .ignore)
            .accessibilityAddTraits(.isButton)
            .accessibilityLabel("Focus")
            .accessibilityValue(camera.focusLocked ? "Locked" : (camera.focusHeld ? "Held" : "Released"))
            .accessibilityAction { camera.toggleFocusLock() }
            .help("Focus · hold for half-press, click to lock, or hold S")
    }
}
