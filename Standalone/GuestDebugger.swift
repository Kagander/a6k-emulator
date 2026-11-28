import Darwin
import Foundation

enum GuestDebugger {
    static func stepCPU0(socketPath: String) throws {
        var address = sockaddr_un()
        let path = Array(socketPath.utf8) + [0]
        guard path.count <= MemoryLayout.size(ofValue: address.sun_path) else {
            throw EmulatorError(message: "The local debugger socket path is too long.")
        }
        address.sun_family = sa_family_t(AF_UNIX)
        address.sun_len = UInt8(MemoryLayout<sockaddr_un>.size)
        withUnsafeMutableBytes(of: &address.sun_path) { $0.copyBytes(from: path) }

        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { throw EmulatorError(message: "Could not open the local debugger.") }
        defer { close(fd) }
        let connected = withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        guard connected == 0 else { throw EmulatorError(message: "Could not connect to QEMU’s local debugger.") }

        func write(_ bytes: Data) throws {
            let count = bytes.withUnsafeBytes { Darwin.write(fd, $0.baseAddress, $0.count) }
            guard count == bytes.count else { throw EmulatorError(message: "Could not send a debugger packet.") }
        }

        func readByte() throws -> UInt8 {
            var input = pollfd(fd: fd, events: Int16(POLLIN), revents: 0)
            var byte: UInt8 = 0
            guard poll(&input, 1, 2500) > 0, Darwin.read(fd, &byte, 1) == 1 else {
                throw EmulatorError(message: "QEMU did not answer the debugger.")
            }
            return byte
        }

        func exchange(_ request: String) throws -> String {
            let sum = request.utf8.reduce(UInt8(0), &+)
            try write(Data(("$" + request + "#" + String(format: "%02x", sum)).utf8))
            let deadline = ProcessInfo.processInfo.systemUptime + 3.0
            while try readByte() != 36 {
                guard ProcessInfo.processInfo.systemUptime < deadline else {
                    throw EmulatorError(message: "No debugger response packet arrived.")
                }
            }
            var reply: [UInt8] = []
            for _ in 0..<4096 {
                let byte = try readByte()
                if byte == 35 {
                    let checksumBytes = [try readByte(), try readByte()]
                    let checksum = UInt8(String(decoding: checksumBytes, as: UTF8.self), radix: 16)
                    guard checksum == reply.reduce(UInt8(0), &+) else {
                        throw EmulatorError(message: "The debugger response checksum did not match.")
                    }
                    try write(Data([43]))
                    return String(decoding: reply, as: UTF8.self)
                }
                reply.append(byte)
            }
            throw EmulatorError(message: "The debugger response was too large.")
        }

        let response = try exchange("vCont;s:1")
        guard response.hasPrefix("T") || response.hasPrefix("S") else {
            throw EmulatorError(message: "QEMU did not confirm a single step.")
        }
    }
}
