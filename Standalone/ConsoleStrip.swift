import AppKit
import SwiftUI

private let consoleFont = NSFont.monospacedSystemFont(ofSize: 11.5, weight: .regular)

private func makeConsoleScroll(_ text: NSTextView) -> NSScrollView {
    let scroll = NSScrollView()
    scroll.hasVerticalScroller = true
    scroll.drawsBackground = false
    scroll.documentView = text
    text.isEditable = false
    text.isSelectable = true
    text.isRichText = false
    text.drawsBackground = false
    text.font = consoleFont
    text.textColor = NSColor(white: 0.86, alpha: 1)
    text.textContainerInset = NSSize(width: 8, height: 6)
    text.isVerticallyResizable = true
    text.autoresizingMask = [.width]
    text.textContainer?.widthTracksTextView = true
    text.isAutomaticQuoteSubstitutionEnabled = false
    text.isAutomaticDashSubstitutionEnabled = false
    text.usesFindBar = true
    text.isIncrementalSearchingEnabled = true
    return scroll
}

private func isAtBottom(_ scroll: NSScrollView) -> Bool {
    guard let document = scroll.documentView else { return true }
    return scroll.contentView.bounds.maxY >= document.frame.height - 24
}

// MARK: Shell terminal

/// The interactive shell. Keys go to the guest as typed; the guest's echo is what appears.
struct TerminalView: NSViewRepresentable {
    let shell: GuestShell

    final class Text: NSTextView {
        var send: ((Data) -> Void)?
        var lineStart = 0

        override var acceptsFirstResponder: Bool { true }

        override func keyDown(with event: NSEvent) {
            if event.modifierFlags.contains(.command) { super.keyDown(with: event); return }
            scrollToEndOfDocument(nil)      // typing always returns to the prompt
            let arrows: [NSEvent.SpecialKey: String] = [.upArrow: "\u{1b}[A", .downArrow: "\u{1b}[B",
                                                        .rightArrow: "\u{1b}[C", .leftArrow: "\u{1b}[D",
                                                        .home: "\u{01}", .end: "\u{05}", .deleteForward: "\u{04}"]
            if let key = event.specialKey, let sequence = arrows[key] { send?(Data(sequence.utf8)) }
            else if let characters = event.characters, !characters.isEmpty { send?(Data(characters.utf8)) }
        }

        override func paste(_ sender: Any?) {
            guard let text = NSPasteboard.general.string(forType: .string) else { return }
            send?(Data(text.replacingOccurrences(of: "\r\n", with: "\r").replacingOccurrences(of: "\n", with: "\r").utf8))
        }

        override func validateUserInterfaceItem(_ item: NSValidatedUserInterfaceItem) -> Bool {
            item.action == #selector(paste(_:)) ? true : super.validateUserInterfaceItem(item)
        }

        func render(_ lines: [String], _ current: String, _ column: Int, _ cleared: Bool) {
            guard let storage = textStorage, let scroll = enclosingScrollView else { return }
            let follow = isAtBottom(scroll)
            if cleared { storage.setAttributedString(NSAttributedString()); lineStart = 0 }
            let attributes: [NSAttributedString.Key: Any] = [.font: consoleFont, .foregroundColor: NSColor(white: 0.86, alpha: 1)]
            let finished = lines.isEmpty ? "" : lines.joined(separator: "\n") + "\n"
            let tail = NSMutableAttributedString(string: finished + current + " ", attributes: attributes)
            let cursor = (finished as NSString).length + min((current as NSString).length, column)
            tail.addAttribute(.backgroundColor, value: NSColor(white: 1, alpha: window?.firstResponder === self ? 0.55 : 0.2),
                              range: NSRange(location: cursor, length: 1))
            storage.replaceCharacters(in: NSRange(location: lineStart, length: storage.length - lineStart), with: tail)
            lineStart += (finished as NSString).length
            if storage.length > 600_000 {
                let cut = (storage.string as NSString).lineRange(for: NSRange(location: 200_000, length: 0)).location
                storage.deleteCharacters(in: NSRange(location: 0, length: cut))
                lineStart -= cut
            }
            if follow { scrollToEndOfDocument(nil) }
        }
    }

    final class Coordinator {
        var terminal: TerminalBuffer?
        var listener: UUID?
    }

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeNSView(context: Context) -> NSScrollView {
        let text = Text()
        let scroll = makeConsoleScroll(text)
        text.send = { [shell] in shell.type($0) }
        let terminal = shell.terminal
        text.render(terminal.completed, terminal.currentLine, terminal.column, true)
        context.coordinator.terminal = terminal
        context.coordinator.listener = terminal.addListener { [weak text] lines, current, column, cleared in
            text?.render(lines, current, column, cleared)
        }
        DispatchQueue.main.async { [weak text] in text?.scrollToEndOfDocument(nil) }
        return scroll
    }

    func updateNSView(_ view: NSScrollView, context: Context) {}

    static func dismantleNSView(_ view: NSScrollView, coordinator: Coordinator) {
        if let token = coordinator.listener { coordinator.terminal?.removeListener(token) }
        coordinator.listener = nil
    }
}

// MARK: Log text

/// Append-only log text. It keeps what is already drawn and only adds the new lines.
struct LogText: NSViewRepresentable {
    let lines: [InspectorLine]
    /// Changes whenever the filter does, which forces a full redraw.
    let key: String
    var showSource = false

    final class Coordinator {
        var key = ""
        var last: UUID?
        var count = 0
    }

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeNSView(context: Context) -> NSScrollView { makeConsoleScroll(NSTextView()) }

    private func attributed(_ line: InspectorLine) -> NSAttributedString {
        let color: NSColor
        switch line.level {
        case "Errors": color = NSColor(red: 1, green: 0.45, blue: 0.42, alpha: 1)
        case "Warnings": color = NSColor(red: 1, green: 0.72, blue: 0.35, alpha: 1)
        default: color = NSColor(white: 0.82, alpha: 1)
        }
        return NSAttributedString(string: (showSource ? "[\(line.source)] " : "") + line.message + "\n",
                                  attributes: [.font: consoleFont, .foregroundColor: color])
    }

    func updateNSView(_ scroll: NSScrollView, context: Context) {
        guard let text = scroll.documentView as? NSTextView, let storage = text.textStorage else { return }
        let state = context.coordinator
        if state.key == key, state.last == lines.last?.id, state.count == lines.count { return }
        let follow = isAtBottom(scroll)
        var fresh = lines[...]
        if state.key == key, let last = state.last, let index = lines.lastIndex(where: { $0.id == last }),
           index + 1 >= state.count {       // nothing was trimmed from the front
            fresh = lines[(index + 1)...]
        } else {
            storage.setAttributedString(NSAttributedString())
        }
        let addition = NSMutableAttributedString()
        fresh.forEach { addition.append(attributed($0)) }
        storage.append(addition)
        state.key = key
        state.last = lines.last?.id
        state.count = lines.count
        if follow { text.scrollToEndOfDocument(nil) }
    }
}

// MARK: Monitor

final class MonitorModel: ObservableObject {
    @Published var lines: [InspectorLine] = [
        InspectorLine(source: "Monitor", message: "QEMU monitor. Type an HMP command (info registers, x/16x 0x80021000, info mtree),"),
        InspectorLine(source: "Monitor", message: "or a QMP command as JSON: {\"execute\": \"query-status\"}"),
    ]
    @Published var input = ""
    private var history: [String] = []
    private var cursor = 0

    func submit(_ camera: Camera) {
        let line = input.trimmingCharacters(in: .whitespaces)
        guard !line.isEmpty else { return }
        input = ""
        history.append(line)
        cursor = history.count
        lines.append(InspectorLine(source: "Monitor", message: "(qemu) " + line, severity: "Warnings"))
        camera.monitor(line) { reply in
            let text = reply.trimmingCharacters(in: .newlines)
            self.lines.append(contentsOf: (text.isEmpty ? ["ok"] : text.components(separatedBy: "\n"))
                .map { InspectorLine(source: "Monitor", message: $0, severity: "Info") })
            if self.lines.count > 4000 { self.lines.removeFirst(self.lines.count - 3000) }
        }
    }

    func recall(_ step: Int) {
        guard !history.isEmpty else { return }
        cursor = min(max(0, cursor + step), history.count)
        input = cursor < history.count ? history[cursor] : ""
    }
}

// MARK: Strip

struct ConsoleStrip: View {
    @ObservedObject var camera: Camera
    @ObservedObject var inspector: InspectorModel
    @ObservedObject var shell: GuestShell
    @AppStorage("console.tab") private var tab = "Shell"
    @StateObject private var monitor = MonitorModel()
    @State private var search = ""
    @State private var level = "All"

    private static let tabs: [(String, String)] = [("Shell", "terminal"), ("Logcat", "list.bullet.rectangle"),
                                                   ("Kernel", "cpu"), ("Engine", "gearshape.2"), ("Monitor", "chevron.left.forwardslash.chevron.right")]

    private var sources: [String] {
        switch tab {
        case "Logcat": return ["Android"]
        case "Kernel": return ["Kernel"]
        default: return ["Engine", "UART", "DFE", "Input"]
        }
    }

    private var filtered: [InspectorLine] {
        let sources = sources
        return inspector.lines.filter { line in
            sources.contains(line.source) && (level == "All" || line.level == level) &&
            (search.isEmpty || line.message.localizedCaseInsensitiveContains(search))
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 2) {
                ForEach(Self.tabs, id: \.0) { item in
                    Button { tab = item.0 } label: {
                        Label(item.0, systemImage: item.1).font(.system(size: 11.5, weight: .medium))
                            .padding(.horizontal, 10).padding(.vertical, 5)
                            .foregroundStyle(tab == item.0 ? Color.primary : Color.secondary)
                            .background(tab == item.0 ? Color.white.opacity(0.09) : .clear, in: .rect(cornerRadius: 6))
                            .contentShape(.rect)
                    }.buttonStyle(.plain)
                }
                Spacer(minLength: 12)
                controls
            }.padding(.horizontal, 10).frame(height: 36)
            Bench.hairline.frame(height: 1)
            content.frame(maxWidth: .infinity, maxHeight: .infinity)
        }.background(Bench.well)
    }

    @ViewBuilder private var controls: some View {
        switch tab {
        case "Shell":
            HStack(spacing: 8) {
                Circle().fill(shell.connected ? Color.green : Color.gray).frame(width: 6, height: 6)
                Text(shell.busy.map { "Busy · \($0)" } ?? (shell.connected ? "root on ttyAM1" : (camera.serialConsole ? "Not connected" : "Shell is off")))
                    .font(.system(size: 11, design: .monospaced)).foregroundStyle(.secondary).lineLimit(1)
                Button("Job Control") { shell.type(Data("exec busybox getty -n -l /bin/ash 115200 ttyAM1\r".utf8)) }
                    .disabled(!shell.connected || shell.busy != nil)
                    .help("Restart the shell with a controlling terminal, so that Ctrl-C interrupts commands")
                Button("Ctrl-C") { shell.type(Data([3])) }.disabled(!shell.connected)
                    .help("Send an interrupt (needs Job Control: the stock shell has no controlling terminal)")
                Button("Clear") { shell.terminal.clear() }
            }.controlSize(.small)
        case "Monitor":
            Button("Clear") { monitor.lines.removeAll() }.controlSize(.small)
        default:
            HStack(spacing: 8) {
                Picker("Level", selection: $level) {
                    ForEach(["All", "Errors", "Warnings", "Info"], id: \.self) { Text($0) }
                }.labelsHidden().frame(width: 96)
                TextField("Filter", text: $search).textFieldStyle(.roundedBorder).frame(width: 170)
                Button("Clear") { inspector.lines.removeAll { sources.contains($0.source) } }
                Button("Export…") { export() }
            }.controlSize(.small)
        }
    }

    @ViewBuilder private var content: some View {
        switch tab {
        case "Shell":
            if camera.serialConsole || shell.connected {
                TerminalView(shell: shell)
            } else {
                BenchEmpty(title: "The guest shell is off",
                           detail: "Turn on “Root shell on UART 2” in Settings › Engine and restart the camera.")
            }
        case "Monitor":
            VStack(spacing: 0) {
                LogText(lines: monitor.lines, key: "monitor")
                Bench.hairline.frame(height: 1)
                HStack(spacing: 8) {
                    Text("(qemu)").font(.system(size: 11.5, design: .monospaced)).foregroundStyle(.secondary)
                    TextField("info status", text: $monitor.input)
                        .textFieldStyle(.plain).font(.system(size: 11.5, design: .monospaced))
                        .onSubmit { monitor.submit(camera) }
                        .onKeyPress(.upArrow) { monitor.recall(-1); return .handled }
                        .onKeyPress(.downArrow) { monitor.recall(1); return .handled }
                }.padding(.horizontal, 10).frame(height: 30)
            }
        default:
            LogText(lines: filtered, key: "\(tab)|\(level)|\(search)", showSource: tab == "Engine")
        }
    }

    private func export() {
        let picker = NSSavePanel()
        picker.nameFieldStringValue = "A6K-\(tab.lowercased()).log"
        guard picker.runModal() == .OK, let url = picker.url else { return }
        try? filtered.map(\.message).joined(separator: "\n").write(to: url, atomically: true, encoding: .utf8)
    }
}
