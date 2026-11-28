import Foundation
import Darwin

struct NANDItem: Identifiable, Hashable {
    enum Kind: String { case folder = "Folder", file = "File", link = "Symbolic link", other = "Special file" }
    let path: String
    let kind: Kind
    let size: Int
    let mode: UInt32
    let uid: UInt32
    let gid: UInt32
    var ranges: [Range<Int>] = []
    var lengthOffset: Int? = nil
    var compressed: Bool = false
    var id: String { path }
    var name: String { path.split(separator: "/").last.map(String.init) ?? "/" }
}

extension Data {
    func has(_ offset: Int, _ length: Int) -> Bool {
        offset >= 0 && length >= 0 && offset <= count && length <= count - offset
    }

    mutating func storeWord(_ value: UInt32, at offset: Int, bytes: Int = 4) {
        for index in 0..<bytes { self[offset + index] = UInt8(truncatingIfNeeded: value >> (8 * index)) }
    }
}

struct NANDFileSystem {
    let format: String
    private(set) var bytes: Data
    private let packed: TPZL?
    let entries: [NANDItem]

    init(_ raw: Data) throws {
        let container = raw.prefix(4) == Data("TPZL".utf8) ? try TPZL(raw) : nil
        let decoded = try container?.decode() ?? raw
        if decoded.has(0, 2048), decoded.word(at: 1080, bytes: 2) == 0xef53 {
            format = "ext2"
            entries = try Ext2Volume(decoded).list()
        } else if decoded.has(0, 4), decoded.word(at: 0) == 0x28cd3d45 {
            format = "cramfs"
            entries = try CramVolume(decoded).list()
        } else if decoded.prefix(4) == Data("WBI1".utf8) {
            format = "WBI1 sections"
            entries = try WarmBootVolume.list(decoded)
        } else if decoded.has(510, 2), decoded.word(at: 510, bytes: 2) == 0xaa55 {
            format = "VFAT"
            entries = try FATVolume(decoded).list()
        } else {
            format = "Raw partition"
            entries = [NANDItem(path: "/partition.raw", kind: .file, size: decoded.count,
                                mode: 0, uid: 0, gid: 0, ranges: [0..<decoded.count])]
        }
        packed = container
        bytes = decoded
    }

    var description: String { packed == nil ? format : "TPZL / \(format)" }

    func read(_ item: NANDItem, limit: Int? = nil) throws -> Data {
        guard item.kind == .file || item.kind == .link else { return Data() }
        if format == "WBI1 sections" { return try WarmBootVolume.read(bytes, item, limit: limit) }
        if item.compressed { return try CramVolume(bytes).read(item, limit: limit) }
        var remaining = min(item.size, limit ?? item.size)
        var result = Data()
        for range in item.ranges where remaining > 0 {
            let count = min(range.count, remaining)
            if range.lowerBound < 0 { result.append(Data(count: count)) }
            else {
                guard bytes.has(range.lowerBound, count) else { throw NANDFormat.invalid }
                result.append(bytes[range.lowerBound..<(range.lowerBound + count)])
            }
            remaining -= count
        }
        guard remaining == 0 else { throw NANDFormat.invalid }
        return result
    }

    mutating func replace(_ item: NANDItem, with replacement: Data) throws {
        if format == "cramfs", item.kind == .file {
            bytes = try CramVolume(bytes).replace(item, replacement)
            return
        }
        guard item.kind == .file, let lengthOffset = item.lengthOffset,
              ["ext2", "VFAT"].contains(format) else {
            throw EmulatorError(message: "This filesystem or entry is read-only in the partition editor.")
        }
        let allocated = item.ranges.reduce(0) { $0 + $1.count }
        guard replacement.count <= allocated, item.ranges.allSatisfy({ $0.lowerBound >= 0 }) else {
            throw EmulatorError(message: "The replacement exceeds the existing allocation or uses sparse blocks.")
        }
        // Existing ext2 allocation and i_blocks must remain consistent.
        if format == "ext2", replacement.count != item.size {
            throw EmulatorError(message: "Ext2 replacement files must keep their original byte size.")
        }
        var remaining = replacement.count
        for range in item.ranges {
            let count = min(remaining, range.count)
            let start = replacement.count - remaining
            guard bytes.has(range.lowerBound, range.count) else { throw NANDFormat.invalid }
            if count > 0 { bytes.replaceSubrange(range.lowerBound..<(range.lowerBound + count), with: replacement[start..<(start + count)]) }
            if count < range.count { bytes.resetBytes(in: (range.lowerBound + count)..<range.upperBound) }
            remaining -= count
        }
        bytes.storeWord(UInt32(replacement.count), at: lengthOffset)
    }

    func encoded() throws -> Data {
        try packed?.rebuild(bytes) ?? bytes
    }
}

enum NANDFormat: LocalizedError {
    case invalid
    var errorDescription: String? { "The virtual partition has invalid or unsupported filesystem structures." }
}

private func validName(_ name: String) -> Bool {
    !name.isEmpty && name != "." && name != ".." && !name.contains("/") && !name.contains("\0")
}

private struct FATVolume {
    let data: Data
    let sector: Int
    let clusterSize: Int
    let fatStart: Int
    let rootStart: Int
    let rootBytes: Int
    let dataStart: Int
    let clusters: Int
    let width: Int

    init(_ data: Data) throws {
        self.data = data
        sector = Int(data.word(at: 11, bytes: 2))
        let perCluster = Int(data[13])
        let reserved = Int(data.word(at: 14, bytes: 2))
        let fats = Int(data[16])
        let root = Int(data.word(at: 17, bytes: 2))
        let shortTotal = Int(data.word(at: 19, bytes: 2))
        let total = shortTotal == 0 ? Int(data.word(at: 32)) : shortTotal
        let shortFAT = Int(data.word(at: 22, bytes: 2))
        let fatSectors = shortFAT == 0 ? Int(data.word(at: 36)) : shortFAT
        guard [512, 1024, 2048, 4096].contains(sector), (1...128).contains(perCluster), perCluster.nonzeroBitCount == 1,
              reserved > 0, (1...4).contains(fats), total > 0, total <= data.count / sector, fatSectors > 0 else {
            throw NANDFormat.invalid
        }
        clusterSize = sector * perCluster
        fatStart = reserved * sector
        rootStart = (reserved + fats * fatSectors) * sector
        rootBytes = root * 32
        dataStart = rootStart + ((rootBytes + sector - 1) / sector) * sector
        clusters = (total * sector - dataStart) / clusterSize
        guard clusters > 0, data.has(dataStart, clusters * clusterSize), data.has(fatStart, fatSectors * sector) else { throw NANDFormat.invalid }
        width = shortFAT == 0 ? 32 : (clusters < 4085 ? 12 : 16)
        let fatBytes = ((clusters + 2) * width + 7) / 8
        guard fatBytes <= fatSectors * sector else { throw NANDFormat.invalid }
    }

    private func chain(_ first: Int, limit: Int = .max) throws -> [Range<Int>] {
        if first == 0 { return [] }
        var current = first
        var result: [Range<Int>] = []
        var visited = Set<Int>()
        let end = width == 12 ? 0xff8 : (width == 16 ? 0xfff8 : 0x0ffffff8)
        while current < end, result.count < limit {
            guard (2..<(clusters + 2)).contains(current), visited.insert(current).inserted else { throw NANDFormat.invalid }
            let start = dataStart + (current - 2) * clusterSize
            result.append(start..<(start + clusterSize))
            if width == 12 {
                let entry = Int(data.word(at: fatStart + current * 3 / 2, bytes: 2))
                current = current % 2 == 0 ? entry & 0xfff : entry >> 4
            } else {
                current = Int(data.word(at: fatStart + current * (width / 8), bytes: width / 8) & (width == 32 ? 0x0fffffff : 0xffff))
            }
        }
        return result
    }

    func list() throws -> [NANDItem] {
        var items: [NANDItem] = []
        var directories = Set<Int>()
        func visit(_ slots: [Range<Int>], _ parent: String, _ depth: Int) throws {
            guard depth < 40 else { throw NANDFormat.invalid }
            var long: [UInt16] = []
            for slot in slots {
                for i in stride(from: slot.lowerBound, to: slot.upperBound, by: 32) {
                    guard data.has(i, 32), items.count < 80_000 else { throw NANDFormat.invalid }
                    if data[i] == 0 { return }
                    if data[i] == 0xe5 { long = []; continue }
                    let attr = data[i + 11]
                    if attr == 0x0f {
                        if data[i] & 0x40 != 0 { long = [] }
                        let chars = [1, 3, 5, 7, 9, 14, 16, 18, 20, 22, 24, 28, 30]
                            .map { UInt16(data.word(at: i + $0, bytes: 2)) }.filter { $0 != 0xffff && $0 != 0 }
                        if long.count + chars.count <= 260 { long.insert(contentsOf: chars, at: 0) }
                        continue
                    }
                    defer { long = [] }
                    if attr & 8 != 0 { continue }
                    let base = String(decoding: data[i..<(i + 8)], as: UTF8.self).trimmingCharacters(in: .whitespaces)
                    let ext = String(decoding: data[(i + 8)..<(i + 11)], as: UTF8.self).trimmingCharacters(in: .whitespaces)
                    let name = long.isEmpty ? base + (ext.isEmpty ? "" : "." + ext) : String(decoding: long, as: UTF16.self)
                    guard validName(name) else { continue }
                    let first = Int(data.word(at: i + 26, bytes: 2) | (width == 32 ? data.word(at: i + 20, bytes: 2) << 16 : 0))
                    let size = Int(data.word(at: i + 28))
                    let path = parent + "/" + name
                    if attr & 16 != 0 {
                        guard first >= 2, directories.insert(first).inserted else { continue }
                        items.append(NANDItem(path: path, kind: .folder, size: 0, mode: UInt32(attr), uid: 0, gid: 0))
                        try visit(chain(first, limit: 4096), path, depth + 1)
                    } else {
                        guard size <= data.count else { throw NANDFormat.invalid }
                        items.append(NANDItem(path: path, kind: .file, size: size, mode: UInt32(attr), uid: 0, gid: 0,
                                              ranges: try chain(first, limit: (size + clusterSize - 1) / clusterSize),
                                              lengthOffset: attr & 1 == 0 ? i + 28 : nil))
                    }
                }
            }
        }
        let root = width == 32 ? try chain(Int(data.word(at: 44)), limit: 4096) : [rootStart..<(rootStart + rootBytes)]
        try visit(root, "", 0)
        return items
    }
}

private struct Ext2Volume {
    let data: Data
    let block: Int
    let groupInodes: Int
    let inodeSize: Int
    let inodeCount: Int
    let descriptor: Int

    init(_ data: Data) throws {
        self.data = data
        let shift = Int(data.word(at: 1048))
        guard (0...4).contains(shift) else { throw NANDFormat.invalid }
        block = 1024 << shift
        groupInodes = Int(data.word(at: 1064))
        inodeCount = Int(data.word(at: 1024))
        inodeSize = data.word(at: 1100) == 0 ? 128 : Int(data.word(at: 1112, bytes: 2))
        descriptor = max(2048, block)
        guard groupInodes > 0, inodeCount > 0, (128...block).contains(inodeSize) else { throw NANDFormat.invalid }
    }

    private func inode(_ number: Int) throws -> Int {
        guard (1...inodeCount).contains(number) else { throw NANDFormat.invalid }
        let entry = descriptor + ((number - 1) / groupInodes) * 32 + 8
        guard data.has(entry, 4) else { throw NANDFormat.invalid }
        let start = Int(data.word(at: entry)) * block + ((number - 1) % groupInodes) * inodeSize
        guard data.has(start, inodeSize) else { throw NANDFormat.invalid }
        return start
    }

    private func blocks(_ start: Int, _ size: Int) throws -> [Range<Int>] {
        var remaining = (size + block - 1) / block
        var result: [Range<Int>] = []
        func append(_ value: Int, depth: Int) throws {
            guard remaining > 0 else { return }
            if value == 0 {
                let count = min(remaining, (0..<depth).reduce(1) { total, _ in min(remaining, total * (block / 4)) })
                result.append(contentsOf: Array(repeating: -block..<0, count: count))
                remaining -= count
                return
            }
            let offset = value * block
            guard data.has(offset, block) else { throw NANDFormat.invalid }
            if depth == 0 {
                result.append(offset..<(offset + block)); remaining -= 1
            } else {
                for index in stride(from: offset, to: offset + block, by: 4) where remaining > 0 {
                    try append(Int(data.word(at: index)), depth: depth - 1)
                }
            }
        }
        for index in 0..<15 { try append(Int(data.word(at: start + 40 + index * 4)), depth: max(0, index - 11)) }
        guard remaining == 0 else { throw NANDFormat.invalid }
        return result
    }

    func list() throws -> [NANDItem] {
        var items: [NANDItem] = []
        var visited = Set<Int>()
        func visit(_ number: Int, _ path: String, _ depth: Int) throws {
            guard depth < 50, items.count < 80_000 else { throw NANDFormat.invalid }
            let pos = try inode(number)
            let mode = data.word(at: pos, bytes: 2)
            let kind: NANDItem.Kind
            switch mode & 0xf000 {
            case 0x4000: kind = .folder
            case 0x8000: kind = .file
            case 0xa000: kind = .link
            default: kind = .other
            }
            let size = kind == .other ? 0 : Int(data.word(at: pos + 4))
            guard size <= data.count else { throw NANDFormat.invalid }
            let ranges = kind == .link && size <= 60 ? [(pos + 40)..<(pos + 40 + size)] : try blocks(pos, size)
            if !path.isEmpty {
                items.append(NANDItem(path: path, kind: kind, size: kind == .folder ? 0 : size, mode: mode,
                                      uid: data.word(at: pos + 2, bytes: 2), gid: data.word(at: pos + 24, bytes: 2),
                                      ranges: ranges, lengthOffset: kind == .file ? pos + 4 : nil))
            }
            guard kind == .folder, visited.insert(number).inserted else { return }
            for range in ranges where range.lowerBound >= 0 {
                var i = range.lowerBound
                while i + 8 <= range.upperBound {
                    let child = Int(data.word(at: i))
                    let span = Int(data.word(at: i + 4, bytes: 2))
                    let length = Int(data[i + 6])
                    guard span >= 8, i + span <= range.upperBound, length <= span - 8 else { throw NANDFormat.invalid }
                    let name = String(decoding: data[(i + 8)..<(i + 8 + length)], as: UTF8.self)
                    if child != 0, validName(name) { try visit(child, path + "/" + name, depth + 1) }
                    i += span
                }
            }
        }
        try visit(2, "", 0)
        return items
    }
}

@_silgen_name("uncompress")
private func zlibUncompress(_ dst: UnsafeMutablePointer<UInt8>?, _ count: UnsafeMutablePointer<UInt>,
                            _ src: UnsafePointer<UInt8>?, _ bytes: UInt) -> Int32

@_silgen_name("compress2")
private func zlibCompress(_ dst: UnsafeMutablePointer<UInt8>?, _ count: UnsafeMutablePointer<UInt>,
                          _ src: UnsafePointer<UInt8>?, _ bytes: UInt, _ level: Int32) -> Int32

private struct CramVolume {
    let data: Data
    init(_ data: Data) { self.data = data }

    func list() throws -> [NANDItem] {
        var items: [NANDItem] = []
        var directories = Set<Int>()
        func visit(_ offset: Int, _ parent: String, _ depth: Int) throws -> Int {
            guard depth < 50, items.count < 80_000, data.has(offset, 12) else { throw NANDFormat.invalid }
            let mode = data.word(at: offset, bytes: 2)
            let info = data.word(at: offset + 4)
            let size = Int(info & 0xffffff)
            let pointer = data.word(at: offset + 8)
            let nameBytes = Int(pointer & 63) * 4
            let start = Int(pointer >> 6) * 4
            guard data.has(offset + 12, nameBytes) else { throw NANDFormat.invalid }
            let name = String(decoding: data[(offset + 12)..<(offset + 12 + nameBytes)].prefix(while: { $0 != 0 }), as: UTF8.self)
            if depth > 0, !validName(name) { throw NANDFormat.invalid }
            let path = depth == 0 ? "" : parent + "/" + name
            let kind: NANDItem.Kind = mode & 0xf000 == 0x4000 ? .folder :
                (mode & 0xf000 == 0x8000 ? .file : (mode & 0xf000 == 0xa000 ? .link : .other))
            if depth > 0 {
                items.append(NANDItem(path: path, kind: kind, size: kind == .folder ? 0 : size,
                                      mode: mode, uid: data.word(at: offset + 2, bytes: 2), gid: info >> 24,
                                      ranges: [start..<start], compressed: true))
            }
            if kind == .folder, size > 0 {
                guard data.has(start, size), directories.insert(start).inserted else { throw NANDFormat.invalid }
                var child = start
                while child < start + size { child = try visit(child, path, depth + 1) }
                guard child == start + size else { throw NANDFormat.invalid }
            }
            return offset + 12 + nameBytes
        }
        _ = try visit(64, "", 0)
        return items
    }

    func replace(_ entry: NANDItem, _ replacement: Data) throws -> Data {
        guard replacement.count == entry.size, let start = entry.ranges.first?.lowerBound,
              data.has(0, 64), data.word(at: 8) & 0x10000000 == 0 else {
            throw EmulatorError(message: "Cramfs replacements must keep their original size and use a supported format.")
        }
        let count = (entry.size + 4095) / 4096
        let volumeSize = Int(data.word(at: 4))
        guard data.has(0, volumeSize), volumeSize >= 64, data.has(start, count * 4) else { throw NANDFormat.invalid }
        var updated = data
        var cursor = start + count * 4
        for index in 0..<count {
            let end = Int(data.word(at: start + index * 4))
            guard cursor <= end, data.has(cursor, end - cursor), end <= volumeSize else { throw NANDFormat.invalid }
            let offset = index * 4096
            let slice = replacement[offset..<min(offset + 4096, replacement.count)]
            if end == cursor {
                guard slice.allSatisfy({ $0 == 0 }) else {
                    throw EmulatorError(message: "Cramfs has no allocated space for a changed sparse block.")
                }
                continue
            }
            let compressed: Data
            if data.word(at: 8) & 0x20000800 != 0 {
                compressed = Data([0x0f, 0, UInt8(truncatingIfNeeded: slice.count), UInt8(slice.count >> 8)]) + slice
            } else {
                var buffer = [UInt8](repeating: 0, count: 4200)
                var bytes = UInt(buffer.count)
                let status = slice.withUnsafeBytes { pointer in
                    zlibCompress(&buffer, &bytes, pointer.bindMemory(to: UInt8.self).baseAddress, UInt(slice.count), 9)
                }
                guard status == 0 else { throw NANDFormat.invalid }
                compressed = Data(buffer.prefix(Int(bytes)))
            }
            guard compressed.count <= end - cursor else {
                throw EmulatorError(message: "A recompressed cramfs block exceeds its existing allocation.")
            }
            updated.replaceSubrange(cursor..<(cursor + compressed.count), with: compressed)
            if cursor + compressed.count < end { updated.resetBytes(in: (cursor + compressed.count)..<end) }
            cursor = end
        }
        updated.storeWord(0, at: 32)
        updated.storeWord(FirmwareWorkspace.crc32(Data(updated.prefix(volumeSize))), at: 32)
        return updated
    }

    func read(_ entry: NANDItem, limit: Int?) throws -> Data {
        guard let start = entry.ranges.first?.lowerBound else { throw NANDFormat.invalid }
        let requested = min(entry.size, limit ?? entry.size)
        let flags = data.word(at: 8)
        guard flags & 0x10000000 == 0 else { throw NANDFormat.invalid }
        let tableCount = (entry.size + 4095) / 4096
        guard data.has(start, tableCount * 4) else { throw NANDFormat.invalid }
        var result = Data()
        var cursor = start + tableCount * 4
        for index in 0..<((requested + 4095) / 4096) {
            let end = Int(data.word(at: start + index * 4))
            guard end >= cursor, data.has(cursor, end - cursor) else { throw NANDFormat.invalid }
            let count = min(4096, requested - result.count)
            if end == cursor { result.append(Data(count: count)) }
            else if flags & 0x20000800 != 0 {
                var offset = cursor
                let decoded = try TPZL.inflate(data, index: &offset, end: end, maxOutput: 4096)
                guard decoded.count >= count else { throw NANDFormat.invalid }
                result.append(contentsOf: decoded.prefix(count))
            } else {
                let payload = data[cursor..<end]
                var scratch = [UInt8](repeating: 0, count: 4096)
                var size: UInt = 4096
                let status = payload.withUnsafeBytes { bytes in
                    zlibUncompress(&scratch, &size, bytes.bindMemory(to: UInt8.self).baseAddress, UInt(payload.count))
                }
                guard status == 0, size >= count else { throw NANDFormat.invalid }
                result.append(contentsOf: scratch.prefix(count))
            }
            cursor = end
        }
        return result
    }
}

/// Read-only view of the FAT volume inside a raw card image. The engine may be writing the image, so a
/// listing is a snapshot and can fail while the guest updates a directory.
struct SDCardVolume {
    let entries: [NANDItem]
    private let image: Data
    private let volume: Data

    init(image url: URL) throws {
        image = try Data(contentsOf: url, options: .alwaysMapped)
        guard image.has(510, 2), image.word(at: 510, bytes: 2) == 0xaa55 else { throw NANDFormat.invalid }
        var start = 0
        if image[0] != 0xeb, image[0] != 0xe9 {     // partition table: use the first entry
            let sector = Int(image.word(at: 446 + 8))
            guard sector > 0, image.has(sector * 512, 512) else { throw NANDFormat.invalid }
            start = sector * 512
        }
        let count = image.count - start
        volume = image.withUnsafeBytes { raw in
            Data(bytesNoCopy: UnsafeMutableRawPointer(mutating: raw.baseAddress! + start), count: count, deallocator: .none)
        }
        entries = try FATVolume(volume).list()
    }

    func children(of directory: String) -> [NANDItem] {
        entries.filter { $0.path.hasPrefix(directory + "/") && !$0.path.dropFirst(directory.count + 1).contains("/") }
            .sorted { ($0.kind == .folder ? 0 : 1, $0.name.lowercased()) < ($1.kind == .folder ? 0 : 1, $1.name.lowercased()) }
    }

    func read(_ item: NANDItem) throws -> Data {
        var remaining = item.size
        var result = Data(capacity: item.size)
        for range in item.ranges where remaining > 0 {
            let count = min(range.count, remaining)
            guard volume.has(range.lowerBound, count) else { throw NANDFormat.invalid }
            result.append(volume[range.lowerBound..<(range.lowerBound + count)])
            remaining -= count
        }
        guard remaining == 0 else { throw NANDFormat.invalid }
        return result
    }

    /// Mount a card image that no engine has open. Returns the whole-disk device and the volume's mount point.
    static func attach(_ image: URL) throws -> (device: String, mountPoint: URL) {
        let process = Process()
        let output = Pipe()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/hdiutil")
        process.arguments = ["attach", "-imagekey", "diskimage-class=CRawDiskImage", "-nobrowse", "-plist", image.path]
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        try process.run()
        let data = output.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        let plist = try? PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any]
        let entities = plist?["system-entities"] as? [[String: Any]] ?? []
        let device = entities.compactMap { $0["dev-entry"] as? String }.min { $0.count < $1.count }
        guard process.terminationStatus == 0, let device else {
            throw EmulatorError(message: "macOS could not open the card image.")
        }
        guard let mount = entities.compactMap({ $0["mount-point"] as? String }).first else {
            detach(device)
            throw EmulatorError(message: "macOS found no mountable volume on the card.")
        }
        return (device, URL(fileURLWithPath: mount, isDirectory: true))
    }

    static func detach(_ device: String) {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/hdiutil")
        process.arguments = ["detach", device]
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        try? process.run()
        process.waitUntilExit()
    }
}
