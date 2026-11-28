import Foundation

struct BackupProperty: Identifiable {
    let id: UInt32
    let attr: UInt32
    let range: Range<Int>?
    let maximumSize: Int
    var idLabel: String { String(format: "0x%08X", id) }
    var label: String {
        switch id {
        case 0x003c0373: return "Video limit hours"
        case 0x003c0374: return "Video limit minutes"
        case 0x003c0375: return "Video limit seconds"
        case 0x010d008f...0x010d00b1: return "Language enable slot \(id - 0x010d008f + 1)"
        case 0x01070148: return "PAL / NTSC selector"
        case 0x01070a47: return "HDMI overlay"
        case 0x01640001: return "USB app installer flag"
        default: return ""
        }
    }

    var writable: Bool { attr & 3 == 0 && range != nil && id != 0x01640001 }
}

struct BackupDocument {
    private(set) var data: Data
    let properties: [BackupProperty]
    let protectionID: UInt32
    let region: String
    let total: Int
    private let index: [UInt32: Int]

    init(_ data: Data) throws {
        guard data.has(0, 0x100), data[12..<16] == Data([66, 75, 52, 0]) else {
            throw EmulatorError(message: "Expected a BK4 Backup.bin file.")
        }
        self.data = data
        let subsystems = Int(data.word(at: 0x10))
        let count = Int(data.word(at: 0x14))
        let payload = Int(data.word(at: 0x18))
        let length = Int(data.word(at: 0x1c))
        let start = 0x100 + subsystems * 6
        total = payload + length
        guard (1...65535).contains(subsystems), (1...100_000).contains(count),
              start + count * 6 <= payload, data.has(payload, length) else { throw NANDFormat.invalid }
        guard data.word(at: 0x20) == Self.checksum(data, total) else {
            throw EmulatorError(message: "Backup.bin has a mismatched byte-sum checksum.")
        }
        protectionID = data.word(at: 0x28)
        region = String(decoding: data[0xc0..<0xe0].prefix(while: { $0 != 0 }), as: UTF8.self)
        var decoded: [BackupProperty] = []
        for subsystem in 0..<subsystems {
            let descriptor = 0x100 + subsystem * 6
            let entries = Int(data.word(at: descriptor, bytes: 2))
            let first = Int(data.word(at: descriptor + 2))
            guard first + entries <= count else { throw NANDFormat.invalid }
            for item in 0..<entries {
                let offset = start + (first + item) * 6
                let attr = data.word(at: offset, bytes: 2)
                let packed = data.word(at: offset + 2)
                var size = Int(packed >> 24), position = Int(packed & 0xffffff)
                var capacity = size
                var range: Range<Int>?
                if packed != 0xffffffff, position >= payload, position < total {
                    if size == 0xff, position + 2 <= total {
                        size = Int(data.word(at: position, bytes: 2))
                        capacity = size
                        position += 2
                    } else if size == 0, position + 4 <= total {
                        size = Int(data.word(at: position, bytes: 2))
                        capacity = Int(data.word(at: position + 2, bytes: 2))
                        position += 4
                    }
                    if size <= capacity, position + capacity <= total { range = position..<(position + size) }
                }
                decoded.append(BackupProperty(id: UInt32(subsystem << 16 | item), attr: attr, range: range, maximumSize: range == nil ? 0 : capacity))
            }
        }
        properties = decoded
        index = Dictionary(uniqueKeysWithValues: decoded.enumerated().map { ($0.element.id, $0.offset) })
    }

    func property(_ id: UInt32) -> BackupProperty? { index[id].map { properties[$0] } }
    func value(_ property: BackupProperty) -> Data? { property.range.map { Data(data[$0]) } }
    func value(_ id: UInt32) -> Data? { property(id).flatMap(value) }

    mutating func replace(_ id: UInt32, with value: Data) throws {
        guard protectionID == 0, let property = property(id), property.writable, let range = property.range else {
            throw EmulatorError(message: "The BK4 protection ID or property flags block this edit.")
        }
        guard value.count == range.count else {
            throw EmulatorError(message: "Enter exactly \(range.count) bytes. The BK4 layout is preserved.")
        }
        data.replaceSubrange(range, with: value)
        data.storeWord(Self.checksum(data, total), at: 0x20)
    }

    private static func checksum(_ data: Data, _ total: Int) -> UInt32 {
        data[..<0x20].reduce(UInt32(0)) { $0 &+ UInt32($1) } &+
            data[0x24..<total].reduce(UInt32(0)) { $0 &+ UInt32($1) }
    }
}
