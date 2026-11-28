import Foundation

struct SDCardTemplate: Decodable {
    struct Region: Decodable {
        let offset: UInt64
        let data: Data
    }

    let size: UInt64
    let regions: [Region]

    static func create(at destination: URL, from templateURL: URL) throws {
        let template = try JSONDecoder().decode(Self.self, from: Data(contentsOf: templateURL))
        let fm = FileManager.default
        let staging = destination.deletingLastPathComponent().appendingPathComponent(".sd-\(UUID().uuidString).partial")
        defer { try? fm.removeItem(at: staging) }
        guard fm.createFile(atPath: staging.path, contents: nil, attributes: [.posixPermissions: 0o600]) else {
            throw CocoaError(.fileWriteUnknown)
        }

        let handle = try FileHandle(forWritingTo: staging)
        do {
            try handle.truncate(atOffset: template.size)
            for region in template.regions {
                try handle.seek(toOffset: region.offset)
                try handle.write(contentsOf: region.data)
            }
            try handle.close()
        } catch {
            try? handle.close()
            throw error
        }
        try fm.moveItem(at: staging, to: destination)
    }
}
