import SwiftUI

struct NANDStudioPanel: View {
    @ObservedObject var camera: Camera
    @ObservedObject var studio: NANDStudio
    var body: some View {
        VStack(spacing: 4) {
            Picker("Workspace view", selection: $studio.pane) {
                ForEach(NANDStudio.Pane.allCases, id: \.self) { pane in Text(pane.rawValue).tag(pane) }
            }.pickerStyle(.segmented).labelsHidden().frame(maxWidth: 370).padding(.top, 10)
            switch studio.pane {
            case .files: FilesystemStudioView(camera: camera, studio: studio)
            case .backup: BackupStudioView(camera: camera, studio: studio)
            case .safety: SafetyStudioView(camera: camera, studio: studio)
            case .shell: VirtualShellView(studio: studio)
            }
        }
    }
}

struct FilesystemStudioView: View {
    @ObservedObject var camera: Camera
    @ObservedObject var studio: NANDStudio

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Button("Open NAND…") { studio.choose() }
                Button("Use Imported NAND") { camera.openImportedNANDInStudio() }
                Picker("Partition", selection: Binding(get: { studio.partition }, set: studio.load)) {
                    ForEach(studio.partitions.filter { $0.capacity > 0 }) { part in
                        Text(part.name).tag(part.number)
                    }
                }.disabled(studio.partitions.isEmpty)
            }.disabled(studio.busy || camera.starting || camera.inspector.importing)
            Text(studio.message).font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
            HSplitView {
                VStack(alignment: .leading, spacing: 5) {
                    HStack {
                        Button { studio.up() } label: { Image(systemName: "arrow.up") }
                            .disabled(studio.location.isEmpty).help("Parent folder")
                        Text(studio.location.isEmpty ? "/" : studio.location).lineLimit(1).truncationMode(.middle)
                    }
                    List(studio.children, selection: $studio.selected) { item in
                        HStack {
                            Image(systemName: item.kind == .folder ? "folder" : "doc")
                            Text(item.name)
                            Spacer()
                            if studio.changedFiles.contains("\(studio.partition):\(item.path)") {
                                Image(systemName: "circle.fill").font(.system(size: 6)).foregroundStyle(.orange)
                            }
                        }.tag(item.path)
                            .onTapGesture(count: 2) { studio.navigate(item) }
                    }
                    .dropDestination(for: URL.self) { files, _ in studio.acceptDrop(files) }
                }.frame(minWidth: 215)
                VStack(alignment: .leading, spacing: 9) {
                    if let item = studio.current {
                        Text(item.name).font(.headline)
                        Text("\(item.kind.rawValue) · \(item.size.formatted()) bytes · UID \(item.uid) · GID \(item.gid) · " +
                             String(format: "mode %o", item.mode)).font(.caption).foregroundStyle(.secondary)
                        HStack {
                            if item.kind == .folder { Button("Open Folder") { studio.navigate(item) } }
                            else {
                                Button("Export…") { studio.exportSelected() }
                                Button("Replace…") { studio.replaceSelected() }
                                    .disabled(studio.busy || (item.lengthOffset == nil && !studio.filesystem.hasSuffix("cramfs")) ||
                                              !NANDStudio.allowedFirmware.contains(studio.partition))
                                Button("Revert") { studio.revertSelected() }
                                    .disabled(studio.busy || !studio.changedFiles.contains("\(studio.partition):\(item.path)"))
                                Toggle("Hex", isOn: $studio.asHex)
                            }
                        }
                        ScrollView {
                            Text(studio.preview).font(.system(.caption, design: .monospaced))
                                .frame(maxWidth: .infinity, alignment: .leading).textSelection(.enabled)
                        }
                    } else {
                        Text("Select a file or open a folder. Drop a same-named file to stage a replacement.")
                            .font(.callout).foregroundStyle(.secondary)
                        Spacer()
                    }
                }.frame(minWidth: 315, maxHeight: .infinity, alignment: .topLeading).padding(.leading, 12)
            }
            HStack {
                Text("\(studio.staged.count) staged partitions").foregroundStyle(.secondary)
                Spacer()
                Button("Discard Staged") { studio.discard() }.disabled(studio.staged.isEmpty || studio.busy)
                Button("Validate & Apply to Emulator") { camera.applyStudio(virtualSettings: false) }
                    .disabled(!studio.firmwareCanApply || studio.busy || camera.inspector.importing || camera.starting)
            }
        }.padding(12)
        .onChange(of: studio.selected) { _, _ in studio.updatePreview() }
        .onChange(of: studio.asHex) { _, _ in studio.updatePreview() }
    }
}

struct BackupStudioView: View {
    @ObservedObject var camera: Camera
    @ObservedObject var studio: NANDStudio

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Button("Load nflasha2") { if studio.base == nil { camera.openImportedNANDInStudio() } else { studio.load(2) } }
                TextField("Search property ID or label", text: $studio.propertySearch)
                Toggle("Modified Only", isOn: $studio.modifiedOnly)
            }.disabled(studio.busy)
            if let backup = studio.backup {
                Text("\(backup.properties.count.formatted()) BK4 entries · region \(backup.region) · id1 " +
                     String(format: "0x%08X", backup.protectionID))
                    .font(.caption).foregroundStyle(.secondary)
                Table(studio.filteredProperties, selection: $studio.selectedProperty) {
                    TableColumn("Property ID", value: \.idLabel).width(94)
                    TableColumn("Label", value: \.label)
                    TableColumn("Flags") { Text(String(format: "%04X", $0.attr)) }.width(55)
                    TableColumn("Size") { Text(($0.range?.count ?? 0).formatted()) }.width(48)
                    TableColumn("Value") { property in
                        Text(backup.value(property)?.prefix(8).map { String(format: "%02X", $0) }.joined(separator: " ") ?? "—")
                    }
                }
                HStack {
                    TextField("Hex bytes", text: $studio.hexEdit).font(.system(.body, design: .monospaced))
                    Button("Stage Value") { studio.editProperty(revert: false) }
                    Button("Revert Property") { studio.editProperty(revert: true) }
                }.disabled(studio.selectedProperty == nil || studio.busy || studio.partition != 2 || backup.protectionID != 0)
                if backup.protectionID != 0 {
                    Text("This dump has BK4 protection enabled. Properties remain readable.")
                        .font(.caption).foregroundStyle(.secondary)
                }
                HStack {
                    Text(studio.message).font(.caption).foregroundStyle(.secondary)
                    Spacer()
                    Button("Apply Virtual BK4") { camera.applyStudio(virtualSettings: true) }
                        .disabled(!studio.virtualSettingsCanApply || studio.busy || camera.inspector.importing || camera.starting)
                }
            } else {
                Text("Load a logical NAND in Filesystem to read the on-disk Backup.bin. Runtime changes remain available in NVRAM.")
                    .foregroundStyle(.secondary)
                Spacer()
            }
        }.padding(12)
        .onChange(of: studio.selectedProperty) { _, _ in studio.propertySelectionChanged() }
    }
}

struct SafetyStudioView: View {
    @ObservedObject var camera: Camera
    @ObservedObject var studio: NANDStudio

    var body: some View {
        Form {
            Section("Pre-flash checks") {
                ForEach(studio.findings) { finding in
                    LabeledContent {
                        Text(finding.result.rawValue)
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(finding.result == .block ? Color.red : finding.result == .warning ? .orange : .green)
                    } label: {
                        VStack(alignment: .leading) {
                            Text(finding.title)
                            Text(finding.detail).font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
                ForEach(camera.inspector.firmwareChecks) { item in
                    LabeledContent(item.name, value: "\(item.result.rawValue) · \(item.detail)")
                }
                Button("Export Verified Firmware (.dat)") {}.disabled(true)
                Text("Verified export stays disabled until the exact updater checks and hardware behavior can be validated.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section("Virtual boot and fault tests") {
                Toggle("Freeze on detected panic or segfault", isOn: $camera.freezeOnGuestFault)
                Toggle("Attach E-mount kit lens on next boot", isOn: $camera.virtualLensAttached)
                LabeledContent("Boot milestone", value: camera.inspector.bootMilestone)
                if let fault = camera.inspector.bootFault {
                    Text(fault).foregroundStyle(.red).textSelection(.enabled)
                }
                Button("Simulate Power Cut", role: .destructive) { camera.confirmVirtualPowerCut() }
                    .disabled(!camera.ready || camera.starting || camera.inspector.importing)
            }
        }.formStyle(.grouped)
    }
}

struct VirtualShellView: View {
    @ObservedObject var studio: NANDStudio
    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Local snapshot console").font(.headline)
            Text("Commands act on the open virtual partition. Type help to list commands.")
                .font(.caption).foregroundStyle(.secondary)
            ScrollView {
                Text(studio.shellLines.joined(separator: "\n")).font(.system(.body, design: .monospaced))
                    .textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading).padding(12)
            }.background(.quaternary.opacity(0.2), in: RoundedRectangle(cornerRadius: 8))
            HStack {
                TextField("Command", text: $studio.command).onSubmit { studio.submitCommand() }
                Button("Run") { studio.submitCommand() }.disabled(studio.busy)
            }
            Text(studio.message).font(.caption).foregroundStyle(.secondary)
        }.padding(12)
    }
}
