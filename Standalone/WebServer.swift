import CryptoKit
import Foundation
import Network

// HTTP/1.1 and WebSocket (RFC 6455) server for the web interface, written on plain TCP connections so that
// the page, its files, uploads, downloads and the WebSocket share one port. See Web/PROTOCOL.md.

/// Everything the server needs from the app. Called on the main thread.
protocol WebServerDelegate: AnyObject {
    func webServer(_ server: WebServer, opened client: UUID)
    func webServer(_ server: WebServer, client: UUID, received text: String)
    func webServer(_ server: WebServer, closed client: UUID)
    /// `kind` is "screenshot", "card" or "studio". Reply nil for 404.
    func webServer(_ server: WebServer, download kind: String, query: [String: String],
                   reply: @escaping (WebServer.Download?) -> Void)
}

// MARK: WebSocket framing

enum WebSocketCodec {
    static let guid = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

    enum Opcode: UInt8 {
        case continuation = 0, text = 1, binary = 2, close = 8, ping = 9, pong = 10
    }

    struct Frame {
        let fin: Bool
        let opcode: UInt8
        let payload: Data
    }

    /// A violation that ends the connection with this close code.
    struct Failure: Error {
        let code: UInt16
    }

    /// Sec-WebSocket-Accept for a client's Sec-WebSocket-Key.
    static func accept(_ key: String) -> String {
        Data(Insecure.SHA1.hash(data: Data((key + guid).utf8))).base64EncodedString()
    }

    /// Take one frame from the front of `buffer`. nil means more bytes are needed. Client frames must be masked.
    static func decode(_ buffer: inout Data, limit: Int, requireMask: Bool = true) throws -> Frame? {
        let start = buffer.startIndex
        guard buffer.count >= 2 else { return nil }
        let b0 = buffer[start], b1 = buffer[start + 1]
        let fin = b0 & 0x80 != 0
        let opcode = b0 & 0x0f
        guard b0 & 0x70 == 0 else { throw Failure(code: 1002) }          // no extensions negotiated
        guard Opcode(rawValue: opcode) != nil else { throw Failure(code: 1002) }
        let masked = b1 & 0x80 != 0
        guard masked || !requireMask else { throw Failure(code: 1002) }
        var length = UInt64(b1 & 0x7f)
        var offset = 2
        if length == 126 {
            guard buffer.count >= 4 else { return nil }
            length = UInt64(buffer[start + 2]) << 8 | UInt64(buffer[start + 3])
            offset = 4
        } else if length == 127 {
            guard buffer.count >= 10 else { return nil }
            length = 0
            for i in 0..<8 { length = length << 8 | UInt64(buffer[start + 2 + i]) }
            guard length >> 63 == 0 else { throw Failure(code: 1002) }
            offset = 10
        }
        if opcode >= 8 {
            guard fin, length <= 125 else { throw Failure(code: 1002) }  // control frames are short and whole
        }
        guard length <= UInt64(limit) else { throw Failure(code: 1009) }
        var mask: [UInt8] = []
        if masked {
            guard buffer.count >= offset + 4 else { return nil }
            mask = Array(buffer[(start + offset)..<(start + offset + 4)])
            offset += 4
        }
        let total = offset + Int(length)
        guard buffer.count >= total else { return nil }
        var payload = Data(buffer[(start + offset)..<(start + total)])
        if masked {
            payload.withUnsafeMutableBytes { raw in
                let bytes = raw.bindMemory(to: UInt8.self)
                for i in 0..<bytes.count { bytes[i] ^= mask[i & 3] }
            }
        }
        buffer.removeSubrange(start..<(start + total))
        return Frame(fin: fin, opcode: opcode, payload: payload)
    }

    /// One frame. Server frames are not masked; `mask` is for tests that play the client.
    static func encode(_ opcode: Opcode, _ payload: Data, fin: Bool = true, mask: [UInt8]? = nil) -> Data {
        var frame = Data()
        frame.reserveCapacity(payload.count + 14)
        frame.append((fin ? 0x80 : 0) | opcode.rawValue)
        let maskBit: UInt8 = mask == nil ? 0 : 0x80
        if payload.count < 126 {
            frame.append(maskBit | UInt8(payload.count))
        } else if payload.count <= 0xffff {
            frame.append(maskBit | 126)
            frame.append(UInt8(payload.count >> 8))
            frame.append(UInt8(payload.count & 0xff))
        } else {
            frame.append(maskBit | 127)
            let length = UInt64(payload.count)
            for shift in stride(from: 56, through: 0, by: -8) { frame.append(UInt8((length >> UInt64(shift)) & 0xff)) }
        }
        if let mask {
            frame.append(contentsOf: mask)
            var masked = payload
            masked.withUnsafeMutableBytes { raw in
                let bytes = raw.bindMemory(to: UInt8.self)
                for i in 0..<bytes.count { bytes[i] ^= mask[i & 3] }
            }
            frame.append(masked)
        } else {
            frame.append(payload)
        }
        return frame
    }

    static func closePayload(_ code: UInt16, _ reason: String = "") -> Data {
        var data = Data([UInt8(code >> 8), UInt8(code & 0xff)])
        data.append(Data(reason.utf8.prefix(120)))
        return data
    }
}

// MARK: HTTP request head

struct HTTPRequest {
    let method: String
    let target: String
    let path: String
    let query: [String: String]
    private let fields: [(name: String, value: String)]

    /// Parse a request head (request line and header fields, without the blank line).
    init?(head: Data) {
        let text = String(decoding: head, as: UTF8.self)
        var lines = text.components(separatedBy: "\r\n")
        guard !lines.isEmpty else { return nil }
        let requestLine = lines.removeFirst().split(separator: " ", omittingEmptySubsequences: false)
        guard requestLine.count == 3, ["HTTP/1.1", "HTTP/1.0"].contains(requestLine[2]),
              requestLine[0].allSatisfy({ $0.isLetter && $0.isUppercase }) else { return nil }
        method = String(requestLine[0])
        target = String(requestLine[1])
        guard target.hasPrefix("/"), !target.contains("#") else { return nil }
        let parts = target.split(separator: "?", maxSplits: 1, omittingEmptySubsequences: false)
        path = String(parts[0])
        var query: [String: String] = [:]
        if parts.count == 2, let items = URLComponents(string: "http://h/?" + parts[1])?.queryItems {
            for item in items where query[item.name] == nil { query[item.name] = item.value ?? "" }
        }
        self.query = query
        var fields: [(String, String)] = []
        for line in lines where !line.isEmpty {
            guard let colon = line.firstIndex(of: ":"), colon != line.startIndex,
                  line.first != " ", line.first != "\t" else { return nil }      // no obsolete line folding
            let name = line[..<colon].lowercased()
            guard !name.contains(" ") else { return nil }
            fields.append((name, line[line.index(after: colon)...].trimmingCharacters(in: .whitespaces)))
        }
        self.fields = fields
    }

    func header(_ name: String) -> String? { fields.first { $0.name == name }?.value }
    func headers(_ name: String) -> [String] { fields.filter { $0.name == name }.map(\.value) }

    /// True when the comma-separated header `name` contains `token` (case-insensitive).
    func headerHasToken(_ name: String, _ token: String) -> Bool {
        headers(name).contains { $0.split(separator: ",").contains { $0.trimmingCharacters(in: .whitespaces).lowercased() == token } }
    }
}

// MARK: Server

final class WebServer {
    struct Configuration {
        let port: UInt16
        let lan: Bool
        let key: String
        /// The page's files (Resources/Web).
        let webRoot: URL
        /// Folders searched for camera-rear.png and camera-top.png.
        let imageFolders: [URL]
        /// <data>/WebUploads
        let uploads: URL
    }

    struct Download {
        let data: Data
        let filename: String
        let contentType: String
    }

    static let headLimit = 32 * 1024
    static let messageLimit = 1 << 20
    static let uploadLimit: Int64 = 3 << 29                 // 1.5 GiB
    static let connectionLimit = 64
    /// A client whose unsent data exceeds this is too slow to keep.
    static let sendBacklogLimit = 64 << 20
    static let webFiles: Set<String> = ["style.css", "app.js", "icons.js", "camera.js", "camera.css", "docks.js",
                                        "docks.css", "console.js", "console.css", "studio.js", "studio.css", "icon.png"]
    static let imageFiles: Set<String> = ["camera-rear.png", "camera-top.png"]

    let configuration: Configuration
    weak var delegate: WebServerDelegate?

    fileprivate let queue = DispatchQueue(label: "web.server")
    private var listener: NWListener?
    private let lock = NSLock()
    private var connections: [ObjectIdentifier: WebConnection] = [:]
    /// Connection order (oldest first) and the ones that presented the key (authenticated sockets, uploads).
    private var order: [ObjectIdentifier] = []
    private var trusted: Set<ObjectIdentifier> = []
    private var sockets: [UUID: WebConnection] = [:]
    private var stopped = false

    init(configuration: Configuration) {
        self.configuration = configuration
    }

    /// Start listening. `ready` runs once on the main thread: nil when the port is open, else the error.
    func start(ready: @escaping (Error?) -> Void) {
        var reported = false
        let report = { (error: Error?) in
            DispatchQueue.main.async {
                guard !reported else { return }
                reported = true
                ready(error)
            }
        }
        do {
            guard let port = NWEndpoint.Port(rawValue: configuration.port), configuration.port > 0 else {
                throw EmulatorError(message: "Choose a port between 1024 and 65535.")
            }
            let parameters = NWParameters.tcp
            parameters.allowLocalEndpointReuse = true
            if let tcp = parameters.defaultProtocolStack.transportProtocol as? NWProtocolTCP.Options { tcp.noDelay = true }
            let listener: NWListener
            if configuration.lan {
                listener = try NWListener(using: parameters, on: port)
            } else {
                parameters.requiredLocalEndpoint = .hostPort(host: .ipv4(.loopback), port: port)
                listener = try NWListener(using: parameters)
            }
            listener.stateUpdateHandler = { [weak self] state in
                switch state {
                case .ready: report(nil)
                case .failed(let error), .waiting(let error):
                    report(error)
                    self?.stop(reason: "The server stopped: \(error.localizedDescription)")
                default: break
                }
            }
            listener.newConnectionHandler = { [weak self] connection in self?.accept(connection) }
            // `listener` is only touched on `queue`, so a stop right after the start sees it.
            queue.async {
                guard !self.stopped else { listener.cancel(); return }
                self.listener = listener
                listener.start(queue: self.queue)
            }
        } catch { report(error) }
    }

    /// Send `bye` to every WebSocket client, close all connections and the listener. `then` runs on the main
    /// thread once the port is free again (so a new server can bind it).
    func stop(reason: String, then: (() -> Void)? = nil) {
        queue.async {
            self.lock.lock()
            self.stopped = true
            let all = Array(self.connections.values)
            self.lock.unlock()
            for connection in all { connection.queue.async { connection.shutdown(bye: reason) } }
            var done = false
            let finish = {
                guard !done else { return }
                done = true
                if let then { DispatchQueue.main.async(execute: then) }
            }
            guard let listener = self.listener else { finish(); return }
            self.listener = nil
            listener.stateUpdateHandler = { state in
                if case .cancelled = state { finish() }
            }
            listener.cancel()
            self.queue.asyncAfter(deadline: .now() + 2, execute: finish)
        }
    }

    /// A JSON text message to one WebSocket client.
    func send(_ text: String, to client: UUID) {
        guard let connection = socket(client) else { return }
        let payload = Data(text.utf8)
        connection.queue.async { connection.sendMessage(.text, payload) }
    }

    /// A binary message (an LCD frame) to one client: while an earlier one is still being sent, only the newest
    /// waiting frame is kept.
    func sendFrame(_ payload: Data, to client: UUID) {
        guard let connection = socket(client) else { return }
        connection.queue.async { connection.sendLatestFrame(payload) }
    }

    /// Close one client after a `bye`.
    func close(_ client: UUID, reason: String) {
        guard let connection = socket(client) else { return }
        connection.queue.async { connection.shutdown(bye: reason) }
    }

    private func socket(_ id: UUID) -> WebConnection? {
        lock.lock()
        defer { lock.unlock() }
        return sockets[id]
    }

    private func accept(_ nw: NWConnection) {
        lock.lock()
        guard !stopped else {
            lock.unlock()
            nw.cancel()
            return
        }
        // Full: make room by dropping the oldest connection that has not presented the key, so connections
        // without the key cannot lock the page out. Refuse only when every slot is trusted.
        var evicted: WebConnection?
        if connections.count >= Self.connectionLimit {
            guard let victim = order.first(where: { !trusted.contains($0) }) else {
                lock.unlock()
                nw.cancel()
                return
            }
            evicted = connections[victim]
            order.removeAll { $0 == victim }
        }
        let connection = WebConnection(server: self, connection: nw)
        connections[ObjectIdentifier(connection)] = connection
        order.append(ObjectIdentifier(connection))
        lock.unlock()
        if let evicted { evicted.queue.async { evicted.nw.cancel() } }
        connection.queue.async { connection.start() }
    }

    fileprivate func trust(_ connection: WebConnection) {
        lock.lock()
        trusted.insert(ObjectIdentifier(connection))
        lock.unlock()
    }

    fileprivate func opened(_ connection: WebConnection) {
        lock.lock()
        sockets[connection.id] = connection
        lock.unlock()
        DispatchQueue.main.async { self.delegate?.webServer(self, opened: connection.id) }
    }

    fileprivate func received(_ text: String, from connection: WebConnection) {
        DispatchQueue.main.async { self.delegate?.webServer(self, client: connection.id, received: text) }
    }

    fileprivate func finished(_ connection: WebConnection, wasSocket: Bool) {
        lock.lock()
        connections.removeValue(forKey: ObjectIdentifier(connection))
        order.removeAll { $0 == ObjectIdentifier(connection) }
        trusted.remove(ObjectIdentifier(connection))
        sockets.removeValue(forKey: connection.id)
        lock.unlock()
        if wasSocket { DispatchQueue.main.async { self.delegate?.webServer(self, closed: connection.id) } }
    }

    fileprivate func download(_ kind: String, query: [String: String], reply: @escaping (Download?) -> Void) {
        DispatchQueue.main.async {
            guard let delegate = self.delegate else { reply(nil); return }
            delegate.webServer(self, download: kind, query: query, reply: reply)
        }
    }

    // MARK: Helpers used by the connections

    /// Constant-time comparison of a presented key with the access key.
    static func keyMatches(_ presented: String?, _ key: String) -> Bool {
        guard let presented else { return false }
        let a = Array(presented.utf8), b = Array(key.utf8)
        guard a.count == b.count, !b.isEmpty else { return false }
        var difference: UInt8 = 0
        for i in 0..<a.count { difference |= a[i] ^ b[i] }
        return difference == 0
    }

    /// Upload names: the client's relative path, without empty, `.`, `..` and hidden components, at most 8 levels.
    static func sanitizedUploadPath(_ name: String) -> [String]? {
        let components = name.split(whereSeparator: { $0 == "/" || $0 == "\\" }).map(String.init)
            .filter { !$0.isEmpty && $0 != "." && $0 != ".." && !$0.hasPrefix(".") }
        let kept = Array(components.suffix(8))
        guard !kept.isEmpty,
              kept.allSatisfy({ $0.utf8.count <= 255 && !$0.unicodeScalars.contains { $0.value < 32 || $0.value == 127 } })
        else { return nil }
        return kept
    }

    static func contentType(_ name: String) -> String {
        switch (name as NSString).pathExtension.lowercased() {
        case "html": return "text/html; charset=utf-8"
        case "css": return "text/css; charset=utf-8"
        case "js": return "text/javascript; charset=utf-8"
        case "png": return "image/png"
        case "jpg", "jpeg": return "image/jpeg"
        case "svg": return "image/svg+xml"
        case "json": return "application/json"
        default: return "application/octet-stream"
        }
    }

    static func contentDisposition(_ filename: String) -> String {
        let fallback = String(filename.unicodeScalars.map { scalar -> Character in
            (32...126).contains(scalar.value) && scalar != "\"" && scalar != "\\" ? Character(scalar) : "_"
        })
        // ASCII only: CharacterSet.alphanumerics also admits non-ASCII letters, which do not belong in a header.
        let allowed = CharacterSet(charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
        let encoded = filename.addingPercentEncoding(withAllowedCharacters: allowed) ?? fallback
        return "attachment; filename=\"\(fallback)\"; filename*=UTF-8''\(encoded)"
    }
}

// MARK: Connection

/// One TCP connection: a plain HTTP request (answered, then closed), an upload, or a WebSocket.
/// All state lives on the connection's own serial queue.
private final class WebConnection {
    enum Phase {
        case head, upload, socket, done
    }

    struct Upload {
        let handle: FileHandle
        let temporary: URL
        let destination: URL
        let length: Int64
        var written: Int64 = 0
    }

    let id = UUID()
    let server: WebServer
    let nw: NWConnection
    let queue = DispatchQueue(label: "web.connection")
    private var phase = Phase.head
    private var buffer = Data()
    private var upload: Upload?
    private var deadline: DispatchTime?
    private var timerPending = false
    private var opened = false
    private var finished = false

    // WebSocket state
    private var message: (opcode: UInt8, data: Data)?
    private var backlog = 0
    private var frameInFlight = false
    private var waitingFrame: Data?
    private var closing = false

    private var config: WebServer.Configuration { server.configuration }

    init(server: WebServer, connection: NWConnection) {
        self.server = server
        self.nw = connection
    }

    func start() {
        nw.stateUpdateHandler = { [weak self] state in
            switch state {
            case .failed:
                self?.cleanUp()
                self?.nw.cancel()
            case .cancelled: self?.cleanUp()
            default: break
            }
        }
        nw.start(queue: queue)
        armTimeout(30)
        receive()
    }

    /// Close a connection that stays silent (no complete request head, a stalled upload). One timer per
    /// connection: re-arming only moves the deadline.
    private func armTimeout(_ seconds: Double) {
        deadline = .now() + seconds
        guard !timerPending else { return }
        timerPending = true
        scheduleTimeout(deadline!)
    }

    private func disarmTimeout() { deadline = nil }

    private func scheduleTimeout(_ when: DispatchTime) {
        queue.asyncAfter(deadline: when) { [weak self] in
            guard let self else { return }
            self.timerPending = false
            guard let deadline = self.deadline, !self.finished,
                  self.phase == .head || self.phase == .upload || (self.phase == .socket && !self.opened) else { return }
            if DispatchTime.now() >= deadline {
                self.nw.cancel()
            } else {
                self.timerPending = true
                self.scheduleTimeout(deadline)
            }
        }
    }

    private func receive() {
        nw.receive(minimumIncompleteLength: 1, maximumLength: 1 << 20) { [weak self] data, _, complete, error in
            guard let self, !self.finished else { return }
            if let data, !data.isEmpty { self.consume(data) }
            if error != nil || complete {
                if self.phase != .done { self.nw.cancel() }
                return
            }
            if self.phase != .done { self.receive() }
        }
    }

    private func consume(_ data: Data) {
        switch phase {
        case .head:
            buffer.append(data)
            guard let end = buffer.range(of: Data("\r\n\r\n".utf8)) else {
                if buffer.count > WebServer.headLimit { respond(431, "Request Header Fields Too Large") }
                return
            }
            guard end.lowerBound <= WebServer.headLimit else {
                respond(431, "Request Header Fields Too Large")
                return
            }
            let head = buffer[buffer.startIndex..<end.lowerBound]
            let rest = Data(buffer[end.upperBound...])
            buffer = Data()
            guard let request = HTTPRequest(head: Data(head)) else { respond(400, "Bad Request"); return }
            handle(request, rest)
        case .upload:
            write(data)
        case .socket:
            buffer.append(data)
            readFrames()
        case .done:
            break
        }
    }

    private func cleanUp() {
        guard !finished else { return }
        finished = true
        let wasSocket = opened
        phase = .done
        if let upload {
            try? upload.handle.close()
            try? FileManager.default.removeItem(at: upload.temporary)
            self.upload = nil
        }
        waitingFrame = nil
        server.finished(self, wasSocket: wasSocket)
    }

    // MARK: Routing

    private func handle(_ request: HTTPRequest, _ rest: Data) {
        guard let host = request.header("host"), request.headers("host").count == 1, !host.isEmpty,
              host.unicodeScalars.allSatisfy({ CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-:[]").contains($0) })
        else { respond(400, "Bad Request"); return }
        if !config.lan {
            // DNS rebinding: a page on another name that resolves to 127.0.0.1 must not reach the server.
            let allowed = ["127.0.0.1:\(config.port)", "localhost:\(config.port)", "[::1]:\(config.port)"]
            guard allowed.contains(host.lowercased()) else {
                respond(421, "Misdirected Request", text: "This server only answers on 127.0.0.1:\(config.port).", host: host)
                return
            }
        }
        // The access key never travels in a cookie: browsers send cookies to every port of a host, so any other
        // service on 127.0.0.1 the browser visits would receive it. The link carries the key in the URL fragment
        // (never sent to a server), the page keeps it in its own origin's storage (separate per port) and
        // presents it in the first WebSocket message and in the X-A6K-Key header of uploads and downloads.
        // The page and its static files hold no secrets and are served without the key.
        if request.method == "GET", request.path == "/", let key = request.query["key"] {
            // A link in the old ?key= form: move the key into the fragment.
            guard WebServer.keyMatches(key, config.key) else { unauthorized(host); return }
            respond(303, "See Other", headers: [("Location", "/#key=\(config.key)")], host: host)
            return
        }

        switch (request.method, request.path) {
        case ("GET", "/"):
            serveIndex(host)
        case ("GET", let path) where path.hasPrefix("/static/"):
            serveStatic(String(path.dropFirst("/static/".count)), host)
        case ("GET", "/ws"):
            upgrade(request, host, rest)
        case ("POST", "/upload"):
            beginUpload(request, host, rest)
        case ("GET", let path) where path.hasPrefix("/download/"):
            guard WebServer.keyMatches(request.header("x-a6k-key"), config.key) else {
                respond(403, "Forbidden", text: "Missing X-A6K-Key.", host: host)
                return
            }
            server.trust(self)          // a download with the key is not evicted for connections without it
            let kind = String(path.dropFirst("/download/".count))
            guard ["screenshot", "card", "studio"].contains(kind) else { respond(404, "Not Found", host: host); return }
            phase = .done
            server.download(kind, query: request.query) { [weak self] download in
                guard let self else { return }
                self.queue.async {
                    guard let download else {
                        self.respond(404, "Not Found", text: "Nothing to download.", host: host)
                        return
                    }
                    self.respond(200, "OK", headers: [("Content-Type", download.contentType),
                                                      ("Content-Disposition", WebServer.contentDisposition(download.filename))],
                                 body: download.data, host: host)
                }
            }
        case (_, "/"), (_, "/ws"), (_, "/upload"):
            respond(405, "Method Not Allowed", host: host)
        default:
            respond(404, "Not Found", host: host)
        }
    }

    private func unauthorized(_ host: String) {
        let page = """
        <!doctype html><html><head><meta charset="utf-8"><title>A6K Emulator</title></head>
        <body style="background:#111418;color:rgba(255,255,255,.85);font:14px -apple-system,BlinkMacSystemFont,sans-serif;padding:40px">
        <h1 style="font-size:18px;font-weight:600">A6K Emulator</h1>
        <p>This access link is out of date. Open the link from the app's Settings › Web.</p></body></html>
        """
        respond(401, "Unauthorized", headers: [("Content-Type", "text/html; charset=utf-8")], body: Data(page.utf8),
                html: true, host: host)
    }

    private func serveIndex(_ host: String) {
        guard let template = try? String(contentsOf: config.webRoot.appendingPathComponent("index.html"), encoding: .utf8) else {
            respond(404, "Not Found", text: "The web interface files are missing from the app.", host: host)
            return
        }
        let page = template.replacingOccurrences(of: "<!--A6K-KEY-->", with: "")
        respond(200, "OK", headers: [("Content-Type", "text/html; charset=utf-8")], body: Data(page.utf8), html: true, host: host)
    }

    private func serveStatic(_ name: String, _ host: String) {
        let file: URL?
        if WebServer.webFiles.contains(name) {
            file = config.webRoot.appendingPathComponent(name)
        } else if WebServer.imageFiles.contains(name) {
            file = config.imageFolders.map { $0.appendingPathComponent(name) }
                .first { FileManager.default.fileExists(atPath: $0.path) }
        } else { file = nil }
        guard let file, let data = try? Data(contentsOf: file) else { respond(404, "Not Found", host: host); return }
        respond(200, "OK", headers: [("Content-Type", WebServer.contentType(name))], body: data,
                html: name.hasSuffix(".html"), host: host)
    }

    // MARK: Plain responses

    private func respond(_ status: Int, _ reason: String, headers: [(String, String)] = [], body: Data = Data(),
                         html: Bool = false, text: String? = nil, host: String? = nil) {
        guard !finished else { return }
        phase = .done
        var headers = headers
        var body = body
        if let text {
            headers.append(("Content-Type", "text/plain; charset=utf-8"))
            body = Data((text + "\n").utf8)
        }
        var head = "HTTP/1.1 \(status) \(reason)\r\n"
        for (name, value) in headers { head += "\(name): \(value)\r\n" }
        head += "Content-Length: \(body.count)\r\nConnection: close\r\n"
        head += Self.securityHeaders(html: html, host: host)
        head += "\r\n"
        var response = Data(head.utf8)
        response.append(body)
        nw.send(content: response, contentContext: .finalMessage, isComplete: true, completion: .contentProcessed { [weak self] error in
            guard let self else { return }
            if error != nil { self.nw.cancel(); return }
            // A client still sending a body (a refused upload) would get a reset instead of the answer if the
            // socket closed with unread data: take and drop what it sends for up to 2 s, then close.
            self.queue.asyncAfter(deadline: .now() + 2) { [weak self] in self?.nw.cancel() }
            self.drain()
        })
    }

    private func drain() {
        nw.receive(minimumIncompleteLength: 1, maximumLength: 1 << 20) { [weak self] data, _, complete, error in
            guard let self, !self.finished else { return }
            if error != nil || complete || data == nil { self.nw.cancel() } else { self.drain() }
        }
    }

    static func securityHeaders(html: Bool, host: String?) -> String {
        var text = "Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nReferrer-Policy: no-referrer\r\nX-Frame-Options: DENY\r\n"
        if html {
            let socket = host.map { " ws://\($0)" } ?? ""
            text += "Content-Security-Policy: default-src 'self'; img-src 'self' blob: data:; connect-src 'self'\(socket); " +
                "style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'\r\n"
        }
        return text
    }

    // MARK: Upload

    private func beginUpload(_ request: HTTPRequest, _ host: String, _ rest: Data) {
        guard WebServer.keyMatches(request.header("x-a6k-key"), config.key) else {
            respond(403, "Forbidden", text: "Missing X-A6K-Key.", host: host)
            return
        }
        guard let session = request.query["session"], let uuid = UUID(uuidString: session),
              let name = request.query["name"], let components = WebServer.sanitizedUploadPath(name) else {
            respond(400, "Bad Request", text: "Expected session=UUID and a file name.", host: host)
            return
        }
        guard request.header("transfer-encoding") == nil else {
            respond(411, "Length Required", host: host)
            return
        }
        guard let lengthText = request.header("content-length"), request.headers("content-length").count == 1,
              let length = Int64(lengthText), length >= 0 else {
            respond(411, "Length Required", host: host)
            return
        }
        guard length <= WebServer.uploadLimit else {
            respond(413, "Content Too Large", text: "Uploads are limited to 1.5 GiB per file.", host: host)
            return
        }
        let fm = FileManager.default
        let folder = config.uploads.appendingPathComponent(uuid.uuidString, isDirectory: true)
        var destination = folder
        for component in components { destination.appendPathComponent(component) }
        let parent = destination.deletingLastPathComponent()
        let temporary = parent.appendingPathComponent(".upload-\(UUID().uuidString)")
        do {
            try fm.createDirectory(at: config.uploads, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            try fm.createDirectory(at: parent, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            guard fm.createFile(atPath: temporary.path, contents: nil, attributes: [.posixPermissions: 0o600]) else {
                throw CocoaError(.fileWriteUnknown)
            }
            let handle = try FileHandle(forWritingTo: temporary)
            upload = Upload(handle: handle, temporary: temporary, destination: destination, length: length)
        } catch {
            respond(500, "Internal Server Error", text: "Could not store the upload: \(error.localizedDescription)", host: host)
            return
        }
        phase = .upload
        server.trust(self)
        uploadHost = host
        armTimeout(60)
        write(rest)
    }

    private var uploadHost: String?

    private func write(_ data: Data) {
        guard var upload else { return }
        let needed = upload.length - upload.written
        let chunk = Int64(data.count) > needed ? data.prefix(Int(needed)) : data
        do {
            if !chunk.isEmpty { try upload.handle.write(contentsOf: chunk) }
        } catch {
            failUpload("Could not store the upload: \(error.localizedDescription)")
            return
        }
        upload.written += Int64(chunk.count)
        self.upload = upload
        armTimeout(60)
        guard upload.written == upload.length else { return }
        do {
            try upload.handle.close()
            let fm = FileManager.default
            if fm.fileExists(atPath: upload.destination.path) { try fm.removeItem(at: upload.destination) }
            try fm.moveItem(at: upload.temporary, to: upload.destination)
        } catch {
            failUpload("Could not store the upload: \(error.localizedDescription)")
            return
        }
        self.upload = nil
        disarmTimeout()
        respond(200, "OK", headers: [("Content-Type", "application/json")],
                body: Data("{\"ok\":true,\"bytes\":\(upload.length)}".utf8), host: uploadHost)
    }

    private func failUpload(_ message: String) {
        if let upload {
            try? upload.handle.close()
            try? FileManager.default.removeItem(at: upload.temporary)
        }
        upload = nil
        respond(500, "Internal Server Error", text: message, host: uploadHost)
    }

    // MARK: WebSocket

    private func upgrade(_ request: HTTPRequest, _ host: String, _ rest: Data) {
        guard request.header("origin") == "http://" + host else {
            respond(403, "Forbidden", text: "Cross-origin WebSocket refused.", host: host)
            return
        }
        guard request.header("upgrade")?.lowercased() == "websocket", request.headerHasToken("connection", "upgrade"),
              request.header("sec-websocket-version") == "13",
              let key = request.header("sec-websocket-key"), Data(base64Encoded: key)?.count == 16 else {
            respond(400, "Bad Request", headers: [("Sec-WebSocket-Version", "13")], text: "Expected a WebSocket handshake.", host: host)
            return
        }
        var head = "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
        head += "Sec-WebSocket-Accept: \(WebSocketCodec.accept(key))\r\n"
        head += Self.securityHeaders(html: false, host: nil) + "\r\n"
        phase = .socket
        armTimeout(10)          // the page has 10 s to authenticate
        buffer = rest
        let response = Data(head.utf8)
        backlog += response.count
        nw.send(content: response, completion: .contentProcessed { [weak self] error in
            guard let self else { return }
            self.backlog -= response.count
            if error != nil { self.nw.cancel() }
        })
        readFrames()
    }

    private func readFrames() {
        while phase == .socket, !closing {
            let frame: WebSocketCodec.Frame
            do {
                guard let next = try WebSocketCodec.decode(&buffer, limit: WebServer.messageLimit) else { return }
                frame = next
            } catch let failure as WebSocketCodec.Failure {
                closeSocket(failure.code)
                return
            } catch { closeSocket(1011); return }
            switch WebSocketCodec.Opcode(rawValue: frame.opcode)! {
            case .ping:
                sendMessage(.pong, frame.payload)
            case .pong:
                break
            case .close:
                // RFC 6455 5.5.1 / 7.4: echo a valid code, answer a malformed close with 1002 (1007 for a bad reason).
                let payload = frame.payload
                guard payload.count != 1 else { closeSocket(1002); return }
                guard payload.count >= 2 else { closeSocket(1000); return }
                let code = UInt16(payload[payload.startIndex]) << 8 | UInt16(payload[payload.startIndex + 1])
                guard (1000...1003).contains(code) || (1007...1014).contains(code) || (3000...4999).contains(code) else {
                    closeSocket(1002)
                    return
                }
                guard String(data: payload.dropFirst(2), encoding: .utf8) != nil else { closeSocket(1007); return }
                closeSocket(code)
            case .text, .binary:
                guard message == nil else { closeSocket(1002); return }
                message = (frame.opcode, frame.payload)
                if frame.fin { deliver() }
            case .continuation:
                guard var current = message else { closeSocket(1002); return }
                guard current.data.count + frame.payload.count <= WebServer.messageLimit else { closeSocket(1009); return }
                current.data.append(frame.payload)
                message = current
                if frame.fin { deliver() }
            }
        }
    }

    private func deliver() {
        guard let message else { return }
        self.message = nil
        guard message.opcode == WebSocketCodec.Opcode.text.rawValue else {
            // The page sends no binary; before the key it is a wrong first message.
            if !opened { closeSocket(4401, "access key") }
            return
        }
        guard let text = String(data: message.data, encoding: .utf8) else { closeSocket(1007); return }
        guard opened else {
            // First message: {"t":"auth","key":KEY}. Nothing reaches the bridge before it.
            guard let object = try? JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any],
                  object["t"] as? String == "auth", WebServer.keyMatches(object["key"] as? String, config.key) else {
                closeSocket(4401, "access key")
                return
            }
            opened = true
            disarmTimeout()
            server.trust(self)
            server.opened(self)
            return
        }
        server.received(text, from: self)
    }

    func sendMessage(_ opcode: WebSocketCodec.Opcode, _ payload: Data, then: (() -> Void)? = nil) {
        guard phase == .socket, !closing || opcode == .close else { return }
        guard backlog < WebServer.sendBacklogLimit else {
            nw.cancel()         // too slow to keep up; the page reconnects
            return
        }
        let frame = WebSocketCodec.encode(opcode, payload)
        backlog += frame.count
        nw.send(content: frame, completion: .contentProcessed { [weak self] error in
            guard let self else { return }
            self.backlog -= frame.count
            if error != nil { self.nw.cancel(); return }
            then?()
        })
    }

    func sendLatestFrame(_ payload: Data) {
        guard phase == .socket, !closing else { return }
        guard !frameInFlight else { waitingFrame = payload; return }
        frameInFlight = true
        sendMessage(.binary, payload) { [weak self] in
            guard let self else { return }
            self.frameInFlight = false
            if let next = self.waitingFrame {
                self.waitingFrame = nil
                self.sendLatestFrame(next)
            }
        }
    }

    private func closeSocket(_ code: UInt16, _ reason: String = "") {
        guard phase == .socket, !closing else { return }
        closing = true
        waitingFrame = nil
        sendMessage(.close, WebSocketCodec.closePayload(code, reason)) { [weak self] in self?.nw.cancel() }
        // A peer that never takes the close frame is dropped anyway.
        queue.asyncAfter(deadline: .now() + 3) { [weak self] in self?.nw.cancel() }
    }

    /// The server is stopping or the client must go: `bye`, then a close frame.
    func shutdown(bye reason: String) {
        if phase == .socket, !closing {
            let bye = (try? JSONSerialization.data(withJSONObject: ["t": "bye", "e": reason])) ?? Data()
            sendMessage(.text, bye)
            closeSocket(1001)
        } else if phase != .socket {
            nw.cancel()
        }
    }
}
