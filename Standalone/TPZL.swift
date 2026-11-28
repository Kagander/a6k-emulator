import Foundation

struct TPZL {
    private let image: Data
    private let blockSize: Int
    private let tableStart: Int
    private let chunks: [Range<Int>]

    init(_ image: Data) throws {
        guard image.has(0, 16), image.prefix(4) == Data("TPZL".utf8) else { throw NANDFormat.invalid }
        self.image = image
        let shift = Int(image.word(at: 4))
        tableStart = Int(image.word(at: 8))
        let tableSize = Int(image.word(at: 12))
        guard (12...20).contains(shift), tableStart >= 16,
              tableSize > 0, tableSize % 8 == 0, image.has(tableStart, tableSize),
              tableSize / 8 <= (256 << 20) >> shift else { throw NANDFormat.invalid }
        blockSize = 1 << shift
        var prior = tableStart + tableSize
        var blocks: [Range<Int>] = []
        for entry in stride(from: tableStart, to: tableStart + tableSize, by: 8) {
            let offset = Int(image.word(at: entry))
            let length = Int(image.word(at: entry + 4))
            guard offset >= prior, length > 0, offset % 512 == 0, length % 512 == 0,
                  image.has(offset, length) else { throw NANDFormat.invalid }
            blocks.append(offset..<(offset + length))
            prior = offset + length
        }
        chunks = blocks
    }

    private func decodeBlock(_ chunk: Range<Int>) throws -> Data {
        var data = Data()
        var i = chunk.lowerBound
        while data.count < blockSize {
            let block = try Self.inflate(image, index: &i, end: chunk.upperBound, maxOutput: blockSize - data.count)
            guard !block.isEmpty else { throw NANDFormat.invalid }
            data.append(contentsOf: block)
        }
        return data
    }

    func decode() throws -> Data {
        var result = Data()
        result.reserveCapacity(chunks.count * blockSize)
        for chunk in chunks { result.append(try decodeBlock(chunk)) }
        return result
    }

    func rebuild(_ decoded: Data) throws -> Data {
        guard decoded.count == chunks.count * blockSize, let first = chunks.first else { throw NANDFormat.invalid }
        var result = Data(image[..<first.lowerBound])
        for (index, chunk) in chunks.enumerated() {
            let block = decoded[(index * blockSize)..<((index + 1) * blockSize)]
            let offset = result.count
            if try decodeBlock(chunk) == block {
                result.append(image[chunk])
            } else {
                for start in stride(from: block.startIndex, to: block.endIndex, by: 4096) {
                    let end = min(start + 4096, block.endIndex)
                    let length = end - start
                    result.append(contentsOf: [0x0f, 0, UInt8(truncatingIfNeeded: length), UInt8(length >> 8)])
                    result.append(block[start..<end])
                }
                result.append(Data(count: (512 - result.count % 512) % 512))
            }
            result.storeWord(UInt32(offset), at: tableStart + index * 8)
            result.storeWord(UInt32(result.count - offset), at: tableStart + index * 8 + 4)
        }
        return result
    }

    static func inflate(_ bytes: Data, index: inout Int, end: Int, maxOutput: Int) throws -> [UInt8] {
        var i = index
        guard i < end, bytes.has(i, 1) else { throw NANDFormat.invalid }
        let type = bytes[i]
        i += 1
        if type == 0x0f {
            guard i + 3 <= end else { throw NANDFormat.invalid }
            let size = Int(bytes.word(at: i + 1, bytes: 2))
            i += 3
            guard size <= maxOutput, i + size <= end else { throw NANDFormat.invalid }
            index = i + size
            return Array(bytes[i..<(i + size)])
        }
        guard type == 0xf0 else { throw NANDFormat.invalid }
        let lengths = [3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 32, 64]
        var output: [UInt8] = []
        output.reserveCapacity(min(maxOutput, 4096))
        while i < end {
            let flags = bytes[i]
            i += 1
            for bit in 0..<8 {
                if flags & (1 << bit) != 0 {
                    guard i + 2 <= end else { throw NANDFormat.invalid }
                    let length = lengths[Int(bytes[i] >> 4)]
                    let distance = Int(bytes[i] & 15) * 256 + Int(bytes[i + 1])
                    i += 2
                    if distance == 0 { index = i; return output }
                    guard distance <= output.count, output.count + length <= maxOutput else { throw NANDFormat.invalid }
                    for _ in 0..<length { output.append(output[output.count - distance]) }
                } else {
                    guard i < end, output.count < maxOutput else { throw NANDFormat.invalid }
                    output.append(bytes[i])
                    i += 1
                }
            }
        }
        throw NANDFormat.invalid
    }
}

enum WarmBootVolume {
    static func list(_ data: Data) throws -> [NANDItem] {
        guard data.has(0, 44), data.word(at: 16) == 0x20060224, data.word(at: 8) & 1 != 0 else {
            throw NANDFormat.invalid
        }
        let count = Int(data.word(at: 4)), sector = Int(data.word(at: 20)), stored = Int(data.word(at: 24))
        guard (1...8192).contains(count), (512...65536).contains(sector), sector.nonzeroBitCount == 1 else {
            throw NANDFormat.invalid
        }
        var base = sector
        while data.has(base, sector) {
            let chunk = data[base..<(base + sector)]
            if !chunk.allSatisfy({ $0 == 0 }) && !chunk.allSatisfy({ $0 == 255 }) { break }
            base += sector
        }
        let end = base + stored
        guard data.has(base, stored), data.has(end, count * 32) else { throw NANDFormat.invalid }
        var cursor = base
        return try (0..<count).map { index in
            let section = end + index * 32
            let address = data.word(at: section)
            let compressed = Int(data.word(at: section + 4))
            let decoded = Int(data.word(at: section + 16))
            let next = cursor + compressed
            guard next <= end, decoded <= 32 << 20 else { throw NANDFormat.invalid }
            defer { cursor = next }
            return NANDItem(path: String(format: "/%04d-PA-%08X.section", index, address),
                            kind: .file, size: decoded, mode: data.word(at: section + 12),
                            uid: 0, gid: 0, ranges: [cursor..<next], compressed: true)
        }
    }

    static func read(_ data: Data, _ item: NANDItem, limit: Int?) throws -> Data {
        guard let range = item.ranges.first else { throw NANDFormat.invalid }
        let count = min(item.size, limit ?? item.size)
        var result = Data()
        var cursor = range.lowerBound
        while result.count < count {
            let block = try TPZL.inflate(data, index: &cursor, end: range.upperBound, maxOutput: item.size - result.count)
            guard !block.isEmpty else { throw NANDFormat.invalid }
            result.append(contentsOf: block.prefix(count - result.count))
        }
        return result
    }
}
