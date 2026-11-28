import AppKit
import SwiftUI

struct StudioFinding: Identifiable {
    enum Result: String { case pass = "Pass", warning = "Warn", block = "Block" }
    let id = UUID()
    let title: String
    let detail: String
    let result: Result
}

final class NANDStudio: ObservableObject {
    @Published private(set) var base: URL?
    @Published private(set) var partitions: [FirmwarePartition] = []
    @Published private(set) var partition = 2
    @Published private(set) var location = ""
    @Published var selected: String?
    @Published private(set) var entries: [NANDItem] = []
    @Published private(set) var filesystem = ""
    @Published private(set) var message = "Open a local logical NAND dump or use the imported clean copy."
    @Published private(set) var busy = false
    @Published private(set) var preview = ""
    @Published private(set) var staged: [Int: Data] = [:]
    private var stagedCRC: [Int: UInt32] = [:]
    @Published private(set) var changedFiles: Set<String> = []
    @Published private(set) var backup: BackupDocument?
    @Published private(set) var cleanBackup: BackupDocument?
    @Published var propertySearch = ""
    @Published var modifiedOnly = false
    @Published var selectedProperty: UInt32?
    @Published var hexEdit = ""
    @Published var asHex = false
    enum Pane: String, CaseIterable {
        case files = "Files", backup = "BK4", safety = "Safety", shell = "Shell"
    }
    @Published var pane = Pane.files
    @Published var command = ""
    @Published private(set) var shellLines: [String] = []

    static let allowedFirmware: Set<Int> = [3, 5, 7, 15, 16]
    private var volume: NANDFileSystem?
    private var cleanVolume: NANDFileSystem?
    private var pendingPreview: DispatchWorkItem?

    var current: NANDItem? { entries.first { $0.path == selected } }
    var children: [NANDItem] {
        entries.filter { ($0.path as NSString).deletingLastPathComponent == (location.isEmpty ? "/" : location) }
            .sorted { lhs, rhs in
                if (lhs.kind == .folder) != (rhs.kind == .folder) { return lhs.kind == .folder }
                return lhs.name.localizedStandardCompare(rhs.name) == .orderedAscending
            }
    }

    var findings: [StudioFinding] {
        var result = staged.keys.sorted().map { number -> StudioFinding in
            if !Self.allowedFirmware.contains(number) {
                return StudioFinding(title: "nflasha\(number) · protected on hardware",
                                     detail: "Settings edits are available only through Apply Virtual BK4.", result: .block)
            }
            let capacity = partitions.first { $0.number == number }?.capacity ?? 0
            let data = staged[number]!
            return StudioFinding(title: "nflasha\(number) · bounds and CRC32",
                                 detail: "\(data.count.formatted()) of \(capacity.formatted()) bytes · CRC32 " +
                                     String(format: "%08X", stagedCRC[number] ?? 0),
                                 result: UInt64(data.count) <= capacity ? .pass : .block)
        }
        result.append(StudioFinding(title: "Hardware updater validation",
                                    detail: "The camera's own main/sub-LSI acceptance and physical update behavior are unverified.", result: .block))
        return result
    }

    var firmwareCanApply: Bool { !staged.isEmpty && staged.keys.allSatisfy(Self.allowedFirmware.contains) }
    var virtualSettingsCanApply: Bool { Set(staged.keys) == [2] }

    func open(_ url: URL) {
        guard !busy else { return }
        guard staged.isEmpty else {
            message = "Discard the staged draft before opening another dump. Any applied working image remains installed."
            return
        }
        do {
            partitions = try FirmwareWorkspace.partitions(in: url)
            base = url
            load(2)
        } catch { message = error.localizedDescription }
    }

    func choose() {
        let picker = NSOpenPanel()
        picker.title = "Open a logical camera NAND dump"
        picker.prompt = "Open Read-Only"
        guard picker.runModal() == .OK, let url = picker.url else { return }
        open(url)
    }

    private static func readPartition(_ partition: FirmwarePartition, from url: URL) throws -> Data {
        guard partition.capacity > 0, partition.capacity <= 256 << 20 else { throw NANDFormat.invalid }
        let file = try FileHandle(forReadingFrom: url)
        defer { try? file.close() }
        try file.seek(toOffset: partition.offset)
        let data = try file.read(upToCount: Int(partition.capacity)) ?? Data()
        guard data.count == Int(partition.capacity) else { throw NANDFormat.invalid }
        return data
    }

    func load(_ number: Int) {
        guard !busy, let base, let part = partitions.first(where: { $0.number == number }) else { return }
        partition = number
        selected = nil
        location = ""
        entries = []
        volume = nil
        cleanVolume = nil
        preview = ""
        filesystem = ""
        busy = true
        message = "Reading \(part.name)…"
        let overlay = staged[number]
        DispatchQueue.global(qos: .userInitiated).async {
            do {
                let clean = try NANDFileSystem(Self.readPartition(part, from: base))
                let working = try overlay.map(NANDFileSystem.init) ?? clean
                let bk = number == 2 ? Self.backupDocument(in: working) : nil
                let cleanBK = number == 2 ? Self.backupDocument(in: clean) : nil
                DispatchQueue.main.async {
                    self.cleanVolume = clean
                    self.install(working)
                    if let bk { self.backup = bk; self.cleanBackup = cleanBK }
                    self.busy = false
                    self.message = "\(part.name) · \(working.description) · \(working.entries.count.formatted()) entries"
                }
            } catch {
                DispatchQueue.main.async { self.busy = false; self.message = error.localizedDescription }
            }
        }
    }

    private func install(_ working: NANDFileSystem) {
        volume = working
        entries = working.entries
        filesystem = working.description
        updatePreview()
    }

    func navigate(_ item: NANDItem) {
        guard item.kind == .folder else { return }
        location = item.path
        selected = nil
    }

    func up() {
        let parent = (location as NSString).deletingLastPathComponent
        location = parent == "/" ? "" : parent
        selected = nil
    }

    func updatePreview() {
        pendingPreview?.cancel()
        guard let file = current, file.kind != .folder, let volume else { preview = ""; return }
        let hex = asHex
        let work = DispatchWorkItem { [weak self] in
            let sample = (try? volume.read(file, limit: 4096)) ?? Data()
            let text = String(data: sample, encoding: .utf8)
            let printable = text?.unicodeScalars.allSatisfy { !$0.properties.isJoinControl &&
                (!CharacterSet.controlCharacters.contains($0) || CharacterSet.whitespacesAndNewlines.contains($0)) } ?? false
            let content: String
            if !hex, printable, let text { content = text }
            else {
                content = stride(from: 0, to: sample.count, by: 16).map { offset in
                    String(format: "%06X  ", offset) +
                        sample[offset..<min(offset + 16, sample.count)].map { String(format: "%02X", $0) }.joined(separator: " ")
                }.joined(separator: "\n")
            }
            DispatchQueue.main.async {
                guard self?.selected == file.path, self?.asHex == hex else { return }
                self?.preview = content + (file.size > sample.count ? "\n\nPreview limited to 4 KiB." : "")
            }
        }
        pendingPreview = work
        DispatchQueue.global(qos: .userInitiated).async(execute: work)
    }

    func replaceSelected() {
        guard let entry = current else { return }
        let picker = NSOpenPanel()
        picker.title = "Replace \(entry.name) in the virtual NAND"
        picker.prompt = "Stage Replacement"
        if picker.runModal() == .OK, let url = picker.url { patch(entry, from: url) }
    }

    /// Stage `url` as the replacement of the selected entry (Replace… without the panel).
    func patchSelected(from url: URL) {
        guard let entry = current else {
            message = "Select a file to replace."
            return
        }
        patch(entry, from: url)
    }

    /// The file at `path` in the open partition, for an export without the save panel. Call on the main
    /// thread; `read` may run on any thread.
    func exportFile(at path: String) -> (name: String, read: () throws -> Data)? {
        guard let volume, let file = entries.first(where: { $0.path == path }), file.kind != .folder else { return nil }
        return (file.name, { try volume.read(file) })
    }

    func acceptDrop(_ urls: [URL]) -> Bool {
        guard urls.count == 1, let url = urls.first, let entry = children.first(where: { $0.name == url.lastPathComponent }) else {
            message = "Drop one local file with the same name as an existing file in this folder."
            return false
        }
        patch(entry, from: url)
        return true
    }

    private func patch(_ entry: NANDItem, from url: URL) {
        let name = entry.name.lowercased()
        guard !["partinf.conf", "us_darwin_firm.sh"].contains(name),
              !name.contains("loader_sum"),
              Self.allowedFirmware.contains(partition) else {
            message = "This partition is protected. Use BK4 properties for virtual settings edits."
            return
        }
        guard !busy, url.isFileURL, let length = try? FirmwareWorkspace.size(of: url), length <= 32 << 20,
              let bytes = try? Data(contentsOf: url) else {
            message = "Choose a local replacement file up to 32 MiB."
            return
        }
        stage(entry, bytes: bytes, restoring: false)
    }

    func revertSelected() {
        guard Self.allowedFirmware.contains(partition), let entry = current,
              let original = cleanVolume?.entries.first(where: { $0.path == entry.path }),
              let bytes = try? cleanVolume?.read(original) else { return }
        stage(entry, bytes: bytes, restoring: true)
    }

    private func stage(_ entry: NANDItem, bytes: Data, restoring: Bool) {
        guard !busy, let current = volume, let part = partitions.first(where: { $0.number == partition }) else { return }
        let key = "\(partition):\(entry.path)"
        var changes = changedFiles
        if restoring { changes.remove(key) } else { changes.insert(key) }
        let allChanges = changes
        busy = true
        message = restoring ? "Restoring \(entry.name)…" : "Staging \(entry.name)…"
        DispatchQueue.global(qos: .userInitiated).async {
            do {
                var working = current
                try working.replace(entry, with: bytes)
                let encoded = try working.encoded()
                guard UInt64(encoded.count) <= part.capacity else {
                    throw EmulatorError(message: "The rebuilt image exceeds \(part.name) capacity.")
                }
                let parsed = try NANDFileSystem(encoded)
                guard let patched = parsed.entries.first(where: { $0.path == entry.path }),
                      try parsed.read(patched) == bytes else { throw NANDFormat.invalid }
                let crc = FirmwareWorkspace.crc32(encoded)
                DispatchQueue.main.async {
                    self.stagedCRC[part.number] = crc
                    if allChanges.contains(where: { $0.hasPrefix("\(part.number):") }) {
                        self.staged[part.number] = encoded
                    } else { self.staged.removeValue(forKey: part.number) }
                    self.changedFiles = allChanges
                    self.install(parsed)
                    if part.number == 2 { self.backup = Self.backupDocument(in: parsed) }
                    self.message = restoring ? "Restored \(entry.name) from the clean image." : "Staged \(entry.name) for the virtual NAND."
                    self.busy = false
                }
            } catch {
                DispatchQueue.main.async { self.message = error.localizedDescription; self.busy = false }
            }
        }
    }

    /// Run the workspace command line. With `panels` false (the web interface) pull and push only select
    /// the file and say which button transfers it, instead of opening a save or open panel.
    func submitCommand(panels: Bool = true) {
        let line = command.trimmingCharacters(in: .whitespacesAndNewlines)
        command = ""
        guard !line.isEmpty else { return }
        shellLines.append("> " + line)
        defer {
            if shellLines.count > 240 { shellLines.removeFirst(shellLines.count - 240) }
        }
        let words = line.split(maxSplits: 1, whereSeparator: \.isWhitespace)
        let argument = words.dropFirst().first.map(String.init) ?? ""
        switch words[0].lowercased() {
        case "help":
            shellLines.append("ls · BKRD <hex ID> · BKWR <hex ID> <hex bytes> · pull <virtual path> · push <virtual path>")
        case "ls":
            shellLines += children.prefix(80).map { $0.path }
        case "bkrd", "bkwr":
            let parts = argument.split(maxSplits: 1, whereSeparator: \.isWhitespace)
            let idText = parts.first?.lowercased() ?? ""
            guard let id = UInt32(idText.hasPrefix("0x") ? String(idText.dropFirst(2)) : idText, radix: 16),
                  let data = backup?.value(id) else {
                shellLines.append("Load nflasha2 and enter an available BK4 property ID.")
                return
            }
            if words[0].lowercased() == "bkrd" {
                shellLines.append(data.prefix(256).map { String(format: "%02x", $0) }.joined(separator: " "))
            } else {
                selectedProperty = id
                hexEdit = parts.dropFirst().first.map(String.init) ?? ""
                editProperty(revert: false)
                shellLines.append(message)
            }
        case "pull", "push":
            guard entries.contains(where: { $0.path == argument && $0.kind == .file }) else {
                shellLines.append("Use a file path from the open virtual partition.")
                return
            }
            selected = argument
            if !panels {
                updatePreview()
                shellLines.append(words[0].lowercased() == "pull"
                    ? "Selected \(argument). Use the Export button in Files to download it."
                    : "Selected \(argument). Use Replace… in Files to upload its replacement.")
                return
            }
            if words[0].lowercased() == "pull" { exportSelected() }
            else { replaceSelected() }
            shellLines.append(message)
        default:
            shellLines.append("Unknown workspace command. Type help.")
        }
    }

    func exportSelected() {
        guard let file = current, let volume, file.kind != .folder else { return }
        let picker = NSSavePanel()
        picker.nameFieldStringValue = file.name
        guard picker.runModal() == .OK, let url = picker.url else { return }
        guard url.resolvingSymlinksInPath() != base?.resolvingSymlinksInPath() else {
            message = "Choose a destination separate from the clean NAND dump."
            return
        }
        do { try volume.read(file).write(to: url, options: .atomic) }
        catch { message = error.localizedDescription }
    }

    func discard() {
        guard !busy else { return }
        staged.removeAll()
        stagedCRC.removeAll()
        changedFiles.removeAll()
        load(partition)
    }

    private static func backupDocument(in volume: NANDFileSystem) -> BackupDocument? {
        guard let entry = volume.entries.first(where: { $0.path.caseInsensitiveCompare("/Backup.bin") == .orderedSame }),
              let data = try? volume.read(entry) else { return nil }
        return try? BackupDocument(data)
    }

    var filteredProperties: [BackupProperty] {
        backup?.properties.filter { item in
            (propertySearch.isEmpty || item.idLabel.localizedCaseInsensitiveContains(propertySearch) ||
                item.label.localizedCaseInsensitiveContains(propertySearch)) &&
            (!modifiedOnly || backup?.value(item) != cleanBackup?.value(item.id))
        } ?? []
    }

    func propertySelectionChanged() {
        guard let id = selectedProperty, let value = backup?.value(id), value.count <= 256 else { hexEdit = ""; return }
        hexEdit = value.map { String(format: "%02x", $0) }.joined(separator: " ")
    }

    func editProperty(revert: Bool) {
        guard !busy, partition == 2, var backup, let id = selectedProperty,
              let entry = entries.first(where: { $0.path.caseInsensitiveCompare("/Backup.bin") == .orderedSame }) else {
            message = "Open nflasha2 in Filesystem before editing a BK4 property."
            return
        }
        let value: Data
        if revert {
            guard let clean = cleanBackup?.value(id) else { return }
            value = clean
        } else {
            let input = hexEdit.filter { !$0.isWhitespace }
            guard input.count <= 512, input.count.isMultiple(of: 2) else { message = "Enter whole hex bytes."; return }
            var decoded = Data()
            var cursor = input.startIndex
            while cursor < input.endIndex {
                let end = input.index(cursor, offsetBy: 2)
                guard let byte = UInt8(input[cursor..<end], radix: 16) else { message = "Enter hex bytes only."; return }
                decoded.append(byte)
                cursor = end
            }
            value = decoded
        }
        do {
            try backup.replace(id, with: value)
            stage(entry, bytes: backup.data, restoring: backup.data == cleanBackup?.data)
        } catch { message = error.localizedDescription }
    }
}
