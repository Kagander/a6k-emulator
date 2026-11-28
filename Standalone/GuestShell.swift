import AppKit
import CryptoKit
import Darwin

/// Screen model of the shell tab: completed lines plus the line being edited.
/// Bytes arrive on the shell queue; parsing and the view update run on the main thread in batches.
final class TerminalBuffer {
    private let lock = NSLock()
    private var pending = Data()
    private var scheduled = false

    private(set) var completed: [String] = []
    private var current: [Character] = []
    private(set) var column = 0
    private enum Mode { case text, escape, control(String), command }
    private var mode = Mode.text
    /// (new complete lines, current line, cursor column, whole screen cleared)
    typealias Listener = ([String], String, Int, Bool) -> Void
    /// Views of the buffer (the Shell tab, web clients). Add and remove them on the main thread.
    private var listeners: [UUID: Listener] = [:]

    /// Call `listener` after every change until removeListener is called with the returned token.
    @discardableResult
    func addListener(_ listener: @escaping Listener) -> UUID {
        let token = UUID()
        listeners[token] = listener
        return token
    }

    func removeListener(_ token: UUID) {
        listeners.removeValue(forKey: token)
    }

    private func notify(_ lines: [String], _ current: String, _ column: Int, _ cleared: Bool) {
        for listener in listeners.values { listener(lines, current, column, cleared) }
    }

    var currentLine: String { String(current) }

    func feed(_ data: Data) {
        lock.lock()
        pending.append(data)
        let schedule = !scheduled
        scheduled = true
        lock.unlock()
        if schedule { DispatchQueue.main.asyncAfter(deadline: .now() + 0.03) { self.flush() } }
    }

    func clear() {
        completed.removeAll()
        current.removeAll()
        column = 0
        notify([], "", 0, true)
    }

    private func flush() {
        lock.lock()
        let data = pending
        pending = Data()
        scheduled = false
        lock.unlock()
        var lines: [String] = []
        for scalar in String(decoding: data, as: UTF8.self).unicodeScalars {
            switch mode {
            case .escape:
                mode = scalar == "[" ? .control("") : (scalar == "]" ? .command : .text)
            case .command:      // operating system command: runs to BEL
                if scalar.value == 7 || scalar.value == 0x9c { mode = .text }
            case .control(let parameters):
                if (0x40...0x7e).contains(scalar.value) {
                    control(scalar, parameters)
                    mode = .text
                } else { mode = .control(parameters + String(scalar)) }
            case .text:
                switch scalar.value {
                case 0x1b: mode = .escape
                case 10:
                    lines.append(String(current))
                    current.removeAll(keepingCapacity: true)
                    column = 0
                case 13: column = 0
                case 8: column = max(0, column - 1)
                case 9: repeat { put(" ") } while column % 8 != 0
                case 0..<32, 127: break
                default: put(Character(scalar))
                }
            }
        }
        completed.append(contentsOf: lines)
        if completed.count > 6000 { completed.removeFirst(completed.count - 5000) }
        notify(lines, String(current), column, false)
    }

    private func put(_ character: Character) {
        while current.count < column { current.append(" ") }
        if column < current.count { current[column] = character } else { current.append(character) }
        column += 1
    }

    private func control(_ final: Unicode.Scalar, _ parameters: String) {
        let n = Int(parameters.split(separator: ";").first ?? "") ?? 0
        switch final {
        case "K", "J":
            if n == 2 { current.removeAll(); column = 0 }
            else if n == 0, column < current.count { current.removeSubrange(column...) }
        case "D": column = max(0, column - max(1, n))
        case "C": column = min(current.count, column + max(1, n))
        case "G": column = max(0, n - 1)
        default: break
        }
    }
}

/// Client of the engine's UART2 socket: the firmware's own root shell (ash on ttyAM1).
///
/// The reader thread takes every byte as soon as QEMU offers it, whether or not a panel is showing the
/// shell, so the socket never fills up and the emulated UART never blocks the guest.
final class GuestShell: ObservableObject {
    @Published private(set) var connected = false
    /// Title of the scripted job that owns the shell right now.
    @Published private(set) var busy: String?
    let terminal = TerminalBuffer()

    private let io = DispatchQueue(label: "camera.shell")
    private var fd: Int32 = -1
    private var generation = 0
    private var serial = 0

    private final class Job {
        let title: String
        let body: (GuestShell, Job) -> Void
        let failure: (Error) -> Void
        var buffer = Data()
        var waiting: (pattern: NSRegularExpression, token: UUID, next: (String) -> Void)?
        init(title: String, body: @escaping (GuestShell, Job) -> Void, failure: @escaping (Error) -> Void) {
            self.title = title
            self.body = body
            self.failure = failure
        }
    }
    private var job: Job?
    private var queued: [Job] = []

    // MARK: Connection

    func connect(to path: String) {
        io.async {
            self.close(EmulatorError(message: "The camera restarted."))
            self.generation += 1
            let generation = self.generation
            var address = sockaddr_un()
            let bytes = Array(path.utf8) + [0]
            guard bytes.count <= MemoryLayout.size(ofValue: address.sun_path) else { return }
            address.sun_family = sa_family_t(AF_UNIX)
            address.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
            withUnsafeMutableBytes(of: &address.sun_path) { $0.copyBytes(from: bytes) }
            var descriptor: Int32 = -1
            for _ in 0..<30 {
                descriptor = socket(AF_UNIX, SOCK_STREAM, 0)
                let result = withUnsafePointer(to: &address) {
                    $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                        Darwin.connect(descriptor, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
                    }
                }
                if result == 0 { break }
                Darwin.close(descriptor)
                descriptor = -1
                Thread.sleep(forTimeInterval: 0.1)
            }
            guard descriptor >= 0 else { return }
            var on: Int32 = 1
            setsockopt(descriptor, SOL_SOCKET, SO_NOSIGPIPE, &on, socklen_t(MemoryLayout<Int32>.size))
            self.fd = descriptor
            DispatchQueue.main.async {
                self.terminal.clear()
                self.connected = true
            }
            let reader = Thread { [weak self] in
                var chunk = [UInt8](repeating: 0, count: 65536)
                while true {
                    let count = read(descriptor, &chunk, chunk.count)
                    if count <= 0 { break }
                    let data = Data(chunk[0..<count])
                    guard let self else { break }
                    self.io.async { if self.generation == generation { self.receive(data) } }
                }
                Darwin.close(descriptor)
                guard let self else { return }
                self.io.async {
                    guard self.generation == generation else { return }
                    self.fd = -1
                    self.close(EmulatorError(message: "The shell connection closed."))
                }
            }
            reader.name = "camera.shell.reader"
            reader.start()
        }
    }

    func disconnect() {
        io.async {
            self.generation += 1
            self.close(EmulatorError(message: "The camera stopped."))
        }
    }

    /// The guest stopped running (power save, power off): nothing will answer the scripted jobs.
    func abortJobs(_ message: String) {
        io.async {
            let failed = [self.job].compactMap { $0 } + self.queued
            self.job = nil
            self.queued.removeAll()
            failed.forEach { $0.failure(EmulatorError(message: message)) }
            DispatchQueue.main.async { self.busy = nil }
        }
    }

    /// Call on the shell queue. The reader thread closes the descriptor after its read returns.
    private func close(_ reason: Error) {
        if fd >= 0 { shutdown(fd, SHUT_RDWR) }
        fd = -1
        let failed = [job].compactMap { $0 } + queued
        job = nil
        queued.removeAll()
        failed.forEach { $0.failure(reason) }
        DispatchQueue.main.async {
            self.connected = false
            self.busy = nil
        }
    }

    // MARK: Bytes

    /// Keystrokes from the terminal view.
    func type(_ data: Data) {
        io.async { if self.job == nil { self.write(data) } }
    }

    private func write(_ data: Data) {
        guard fd >= 0 else { return }
        data.withUnsafeBytes { raw in
            var offset = 0
            while offset < raw.count {
                let sent = Darwin.write(fd, raw.baseAddress! + offset, raw.count - offset)
                if sent <= 0 { break }
                offset += sent
            }
        }
    }

    /// A6K_SHELL_LOG=FILE records every byte received from the guest's UART, for debugging the shell jobs.
    private let log: FileHandle? = ProcessInfo.processInfo.environment["A6K_SHELL_LOG"].flatMap { path in
        FileManager.default.createFile(atPath: path, contents: nil)
        return FileHandle(forWritingAtPath: path)
    }

    private func receive(_ data: Data) {
        log?.write(data)
        guard let job else { terminal.feed(data); return }
        job.buffer.append(data)
        check(job)
    }

    private func check(_ job: Job) {
        guard let waiting = job.waiting else { return }
        let text = String(decoding: job.buffer, as: UTF8.self)
        guard waiting.pattern.firstMatch(in: text, range: NSRange(text.startIndex..., in: text)) != nil else { return }
        job.waiting = nil
        job.buffer.removeAll()
        waiting.next(text)
    }

    // MARK: Scripted jobs

    private func enqueue(_ title: String, failure: @escaping (Error) -> Void, body: @escaping (GuestShell, Job) -> Void) {
        io.async {
            guard self.fd >= 0 else {
                failure(EmulatorError(message: "The guest shell is not connected."))
                return
            }
            self.queued.append(Job(title: title, body: body, failure: failure))
            self.startNext()
        }
    }

    private func startNext() {
        guard job == nil, !queued.isEmpty else { return }
        let next = queued.removeFirst()
        job = next
        DispatchQueue.main.async { self.busy = next.title }
        next.body(self, next)
    }

    private func finish(_ job: Job) {
        guard self.job === job else { return }
        self.job = nil
        // The scripted exchange is hidden; start the visible prompt line again.
        terminal.feed(Data("\r\u{1b}[2K".utf8))
        write(Data("\r".utf8))
        DispatchQueue.main.async { if self.job == nil { self.busy = nil } }
        startNext()
    }

    private func fail(_ job: Job, _ message: String) {
        guard self.job === job else { return }
        terminal.feed(job.buffer)       // show what arrived instead of dropping it
        job.buffer.removeAll()
        finish(job)
        job.failure(EmulatorError(message: message))
    }

    private func expect(_ job: Job, _ pattern: String, timeout: TimeInterval, timeoutMessage: String,
                        _ next: @escaping (String) -> Void) {
        let token = UUID()
        job.waiting = (try! NSRegularExpression(pattern: pattern), token, next)
        io.asyncAfter(deadline: .now() + timeout) {
            if job.waiting?.token == token { self.fail(job, timeoutMessage) }
        }
        check(job)
    }

    /// Run a command line inside a job and hand over its output and exit status.
    private func execute(_ job: Job, _ command: String, document: String? = nil, timeout: TimeInterval,
                         _ next: @escaping (String, Int) -> Void) {
        serial += 1
        let n = serial
        // The typed markers differ from the printed ones, so the echo of this line never matches.
        // `document` is the body of a here-document the command opens with <<'A6KEOF'.
        let body = document.map { $0.replacingOccurrences(of: "\n", with: "\r") + "\rA6KEOF\r" } ?? ""
        write(Data("echo @@B\"\"G\(n); \(command); echo \"@@E\"\"ND\(n)=$?\"\r\(body)".utf8))
        expect(job, "@@END\(n)=(\\d+)", timeout: timeout,
               timeoutMessage: "The guest shell did not answer. It may be busy, or the camera is still booting.") { text in
            let begin = text.range(of: "@@BG\(n)")?.upperBound ?? text.startIndex
            let end = text.range(of: "@@END\(n)=")!
            let status = Int(text[end.upperBound...].prefix { $0.isNumber }) ?? -1
            let output = String(text[begin..<end.lowerBound]).replacingOccurrences(of: "\r", with: "")
            next(output.trimmingCharacters(in: .newlines), status)
        }
    }

    /// Run one command on the shell, hidden from the terminal. The completion runs on the main thread.
    func run(_ command: String, title: String, timeout: TimeInterval = 30,
             completion: @escaping (Result<(output: String, status: Int), Error>) -> Void) {
        enqueue(title, failure: { error in DispatchQueue.main.async { completion(.failure(error)) } }) { shell, job in
            shell.execute(job, command, timeout: timeout) { output, status in
                shell.finish(job)
                DispatchQueue.main.async { completion(.success((output, status))) }
            }
        }
    }

    /// Guest script that runs an Android tool with Android's environment and ends it when its answer is
    /// complete. The firmware's pm prints its result and then never exits, so waiting for the exit status
    /// would hang the shell. $1 is a grep pattern that marks the end of the answer ("-": output unchanged
    /// for three seconds), $2 a time limit in seconds, the rest the tool and its arguments.
    private static let helperPath = "/android/a6k/.arun"
    private static let helper = """
    B=/bin/busybox
    u="$1"; t="$2"; shift 2
    BCP=$($B grep -h "export BOOTCLASSPATH" /android/*.rc | $B sed "s/.*BOOTCLASSPATH *//")
    f=/android/a6k/.out
    E="PATH=/system/bin LD_LIBRARY_PATH=/vendor/lib:/system/lib ANDROID_ROOT=/system ANDROID_DATA=/data"
    $B env $E BOOTCLASSPATH=$BCP $B chroot /android /system/bin/sh "$@" > $f 2>&1 &
    p=$!; n=0; s=-1; q=0
    while [ $n -lt $t ] && [ -d /proc/$p ]; do
    sleep 1; n=$((n+1))
    if [ "$u" = - ]; then
    c=$($B wc -c < $f)
    if [ "$c" = "$s" ] && [ "$c" != 0 ]; then q=$((q+1)); else q=0; fi
    s=$c; [ $q -ge 3 ] && break
    else
    $B grep -q -e "$u" $f && break
    fi
    done
    kill -9 $p 2>/dev/null
    cat $f
    """

    /// Run one of Android's own tools (pm, monkey, …) from /system/bin. The completion runs on the main thread.
    func android(_ tool: String, until pattern: String = "-", limit: Int = 60, title: String,
                 completion: @escaping (Result<String, Error>) -> Void) {
        enqueue(title, failure: { error in DispatchQueue.main.async { completion(.failure(error)) } }) { shell, job in
            let run = {
                shell.execute(job, "sh \(Self.helperPath) '\(pattern)' \(limit) /system/bin/\(tool)", timeout: TimeInterval(limit + 20)) { output, _ in
                    shell.finish(job)
                    DispatchQueue.main.async { completion(.success(output)) }
                }
            }
            shell.execute(job, "[ -f \(Self.helperPath) ]", timeout: 15) { _, status in
                if status == 0 { run(); return }
                shell.execute(job, "mkdir -p /android/a6k; cat > \(Self.helperPath) <<'A6KEOF'", document: Self.helper, timeout: 20) { _, _ in run() }
            }
        }
    }

    /// Upload a file with the guest's own tools (stty raw + cat) and check it with md5sum.
    func push(_ data: Data, to path: String, executable: Bool, title: String,
              progress: @escaping (Double) -> Void, completion: @escaping (Result<Void, Error>) -> Void) {
        let quoted = "'" + path.replacingOccurrences(of: "'", with: "'\\''") + "'"
        let folder = "'" + (path as NSString).deletingLastPathComponent.replacingOccurrences(of: "'", with: "'\\''") + "'"
        let digest = Insecure.MD5.hash(data: data).map { String(format: "%02x", $0) }.joined()
        let done = { (result: Result<Void, Error>) in DispatchQueue.main.async { completion(result) } }
        enqueue(title, failure: { done(.failure($0)) }) { shell, job in
            shell.execute(job, "mkdir -p \(folder)", timeout: 15) { _, status in
                guard status == 0 else { shell.fail(job, "Could not create the folder in the guest."); return }
                // VMIN 0 / VTIME 30: cat sees end of file three seconds after the last byte.
                shell.write(Data("busybox stty raw -echo min 0 time 30; echo @@R\"\"DY; cat > \(quoted); busybox stty sane; echo @@P\"\"D\r".utf8))
                shell.expect(job, "@@RDY", timeout: 10, timeoutMessage: "The guest did not enter raw mode.") { _ in
                    let chunk = 1024
                    func send(_ offset: Int) {
                        guard shell.job === job else { return }
                        guard offset < data.count else {
                            shell.expect(job, "@@PD", timeout: 40, timeoutMessage: "The upload did not finish.") { _ in
                                shell.execute(job, "busybox md5sum \(quoted)" + (executable ? "; chmod 755 \(quoted)" : ""),
                                              timeout: 90) { output, _ in
                                    guard output.contains(digest) else {
                                        shell.fail(job, "The uploaded file does not match (MD5).")
                                        return
                                    }
                                    shell.finish(job)
                                    done(.success(()))
                                }
                            }
                            return
                        }
                        shell.write(data.subdata(in: offset..<min(offset + chunk, data.count)))
                        let fraction = Double(offset) / Double(max(1, data.count))
                        DispatchQueue.main.async { progress(fraction) }
                        shell.io.asyncAfter(deadline: .now() + 0.01) { send(offset + chunk) }
                    }
                    send(0)
                }
            }
        }
    }
}
