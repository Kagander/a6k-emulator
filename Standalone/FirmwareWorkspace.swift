import Foundation
import Darwin

struct FirmwarePartition: Identifiable {
    let number: Int
    let offset: UInt64
    let capacity: UInt64

    var name: String { "nflasha\(number)" }
    var id: Int { number }
}

struct FirmwareCheck: Identifiable {
    let name: String
    let detail: String
    let result: Result

    enum Result: String { case passed = "Pass", failed = "Fail", missing = "No manifest" }
    var id: String { name }
}

struct FirmwareInput {
    let files: [Int: URL]
    let checks: [FirmwareCheck]
}

enum FirmwareWorkspace {
    static let logicalSize = 0x1e300000
    static let physicalSize = 537_935_872

    static func clone(_ source: URL, to destination: URL) throws {
        if clonefile(source.path, destination.path, 0) != 0 {
            try FileManager.default.copyItem(at: source, to: destination)
        }
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: destination.path)
    }

    /// A plain data copy (never a clone), for files another process has mapped and may hold dirty pages of.
    static func copyBytes(_ source: URL, to destination: URL) throws {
        guard copyfile(source.path, destination.path, nil, copyfile_flags_t(COPYFILE_DATA)) == 0 else {
            throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
        }
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: destination.path)
    }

    static func size(of url: URL) throws -> Int {
        let info = try url.resourceValues(forKeys: [.isRegularFileKey, .fileSizeKey])
        guard info.isRegularFile == true, let size = info.fileSize else {
            throw EmulatorError(message: "Choose a regular local image file.")
        }
        return size
    }

    static func partitions(in logical: URL) throws -> [FirmwarePartition] {
        guard try size(of: logical) == logicalSize else {
            throw EmulatorError(message: "The logical camera NAND image must be 506,462,208 bytes.")
        }
        let handle = try FileHandle(forReadingFrom: logical)
        defer { try? handle.close() }
        let header = try handle.read(upToCount: 512) ?? Data()
        guard header.count >= 304,
              header.word(at: 32) == 0x40000, header.word(at: 36) == 0x600000,
              header.word(at: 48) == 0x640000, header.word(at: 52) == 0xd00000,
              header.word(at: 64) == 0x1340000 else {
            throw EmulatorError(message: "The image has an unrecognized camera partition table.")
        }
        var end: UInt64 = 0x40000
        return try (1...17).map { number in
            let entry = 16 + 16 * number
            let offset = UInt64(header.word(at: entry))
            let capacity = UInt64(header.word(at: entry + 4))
            guard offset >= end, offset + capacity <= UInt64(logicalSize),
                  offset % 512 == 0, capacity % 512 == 0 else {
                throw EmulatorError(message: "Invalid bounds for nflasha\(number).")
            }
            end = offset + capacity
            return FirmwarePartition(number: number, offset: offset, capacity: capacity)
        }
    }

    static func inspect(_ source: URL) throws -> FirmwareInput {
        let fm = FileManager.default
        let original = source.resolvingSymlinksInPath()
        let directory = try original.resourceValues(forKeys: [.isDirectoryKey]).isDirectory == true
        let upstreamRoots = directory ? [
            original.appendingPathComponent("firmware.tar_unpacked"),
            original.appendingPathComponent("unpacked/firmware.tar_unpacked"), original
        ] : []
        let root = upstreamRoots.first { fm.fileExists(atPath: $0.appendingPathComponent("0700_part_image/dev").path) }
        let candidates: [URL]
        if directory {
            candidates = try fm.contentsOfDirectory(at: root?.appendingPathComponent("0700_part_image/dev") ?? original,
                                                      includingPropertiesForKeys: [.isRegularFileKey, .isSymbolicLinkKey])
        } else { candidates = [original] }
        var files: [Int: URL] = [:]
        for url in candidates {
            let name = url.deletingPathExtension().lastPathComponent.lowercased()
            guard name.hasPrefix("nflasha"), let number = Int(name.dropFirst(7)), (1...17).contains(number) else { continue }
            let metadata = try url.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey])
            guard metadata.isRegularFile == true, metadata.isSymbolicLink != true else { continue }
            guard files.updateValue(url, forKey: number) == nil else {
                throw EmulatorError(message: "Multiple images were found for nflasha\(number).")
            }
        }
        guard !files.isEmpty else {
            throw EmulatorError(message: "Choose nflasha1–nflasha17 or an unpacked fwtool folder containing partition images.")
        }

        let selectedFolder = directory ? original : original.deletingLastPathComponent()
        let firmwareManifest = root?.appendingPathComponent("0701_part_image_sum/part_image.sum")
        let manifests = try fm.contentsOfDirectory(at: selectedFolder, includingPropertiesForKeys: nil)
            .filter { $0.pathExtension.lowercased() == "sum" } + (firmwareManifest.map { [$0] } ?? [])
        var expected: [Int: (crc: UInt32, size: Int)] = [:]
        for manifest in Set(manifests) where fm.fileExists(atPath: manifest.path) {
            guard try size(of: manifest) <= 2 * 1024 * 1024 else {
                throw EmulatorError(message: "A checksum manifest exceeds the supported size.")
            }
            for line in try String(contentsOf: manifest, encoding: .utf8).split(whereSeparator: \.isNewline) {
                let fields = line.split(separator: ",", omittingEmptySubsequences: false)
                guard fields.count >= 11, fields[0] == "0",
                      let crc = UInt32(fields[1], radix: 16), let bytes = Int(fields[2], radix: 16) else { continue }
                let name = (String(fields[10]) as NSString).lastPathComponent.lowercased()
                guard name.hasPrefix("nflasha"), let number = Int(name.dropFirst(7)), files[number] != nil else { continue }
                if let entry = expected[number], entry.crc != crc || entry.size != bytes {
                    throw EmulatorError(message: "Conflicting checksum entries for \(name).")
                }
                expected[number] = (crc, bytes)
            }
        }
        let checks = try files.keys.sorted().map { number -> FirmwareCheck in
            let name = "nflasha\(number)"
            let url = files[number]!
            guard let entry = expected[number] else {
                return FirmwareCheck(name: name, detail: "No firmware CRC32 entry for this image.", result: .missing)
            }
            let actual = try crc32(url)
            let valid = try size(of: url) == entry.size && actual == entry.crc
            return FirmwareCheck(name: name, detail: String(format: "Expected %08X · read %08X", entry.crc, actual),
                                 result: valid ? .passed : .failed)
        }
        return FirmwareInput(files: files, checks: checks)
    }

    static func validateFirmwareContainers(_ input: FirmwareInput) throws {
        guard Set(input.files.keys).isSubset(of: [3, 5, 7, 15, 16]) else {
            throw EmulatorError(message: "Safety linter blocked changes outside nflasha3, 5, 7, 15 and 16.")
        }
        for (number, url) in input.files {
            guard try size(of: url) <= 128 << 20 else { throw NANDFormat.invalid }
            let bytes = try Data(contentsOf: url, options: .mappedIfSafe)
            if number == 5 { _ = try WarmBootVolume.list(bytes) }
            else { _ = try TPZL(bytes) }
        }
    }

    static func apply(_ input: FirmwareInput, to logical: URL) throws {
        guard !input.checks.contains(where: { $0.result == .failed }) else {
            throw EmulatorError(message: "At least one partition failed checksum validation.")
        }
        let partitions = try partitions(in: logical)
        let output = try FileHandle(forWritingTo: logical)
        defer { try? output.close() }
        for partition in partitions where input.files[partition.number] != nil {
            guard let url = input.files[partition.number] else { continue }
            let length = try UInt64(size(of: url))
            guard length > 0, length <= partition.capacity else {
                throw EmulatorError(message: "\(partition.name) does not fit the NAND partition.")
            }
            let source = try FileHandle(forReadingFrom: url)
            defer { try? source.close() }
            try output.seek(toOffset: partition.offset)
            var remaining = length
            while remaining > 0 {
                guard let chunk = try source.read(upToCount: Int(min(remaining, 1 << 20))), !chunk.isEmpty else {
                    throw EmulatorError(message: "\(partition.name) ended unexpectedly.")
                }
                try output.write(contentsOf: chunk)
                remaining -= UInt64(chunk.count)
            }
        }
        try output.synchronize()
    }

    private static let crcTable: [UInt32] = (0..<256).map { value in
        (0..<8).reduce(UInt32(value)) { crc, _ in
            (crc >> 1) ^ (crc & 1 == 0 ? 0 : 0xedb88320)
        }
    }

    static func crc32(_ data: Data) -> UInt32 {
        data.reduce(UInt32(0xffffffff)) { crc, byte in
            (crc >> 8) ^ crcTable[Int((crc ^ UInt32(byte)) & 255)]
        } ^ 0xffffffff
    }

    private static func crc32(_ url: URL) throws -> UInt32 {
        let handle = try FileHandle(forReadingFrom: url)
        defer { try? handle.close() }
        var crc: UInt32 = 0xffffffff
        while let block = try handle.read(upToCount: 1 << 20), !block.isEmpty {
            for byte in block {
                crc = (crc >> 8) ^ crcTable[Int((crc ^ UInt32(byte)) & 255)]
            }
        }
        return crc ^ 0xffffffff
    }
}

extension Data {
    func word(at offset: Int, bytes: Int = 4) -> UInt32 {
        (0..<bytes).reduce(0) { $0 | UInt32(self[offset + $1]) << (8 * $1) }
    }
}
