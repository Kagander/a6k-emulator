import AppKit
import SwiftUI
import UniformTypeIdentifiers

/// Android packages of the guest, managed with the firmware's own pm and monkey through the root shell.
final class AppManager: ObservableObject {
    struct Package: Identifiable {
        let id: String
        let path: String
        var system: Bool { !path.hasPrefix("/data/app/") }
    }

    @Published var packages: [Package] = []
    @Published var status = "Refresh to read the package list from the camera."
    @Published var working = false
    @Published var progress: Double?

    private func android(_ shell: GuestShell, _ title: String, _ tool: String, until pattern: String = "-", limit: Int = 60,
                         then: @escaping (String) -> Void) {
        working = true
        status = title + "…"
        shell.android(tool, until: pattern, limit: limit, title: title) { result in
            self.working = false
            switch result {
            case .success(let output): then(output)
            case .failure(let error): self.status = error.localizedDescription
            }
        }
    }

    func refresh(_ shell: GuestShell) {
        android(shell, "Reading packages", "pm list packages -f") { output in
            let found = output.split(whereSeparator: \.isNewline).compactMap { line -> Package? in
                guard line.hasPrefix("package:"), let split = line.lastIndex(of: "=") else { return nil }
                return Package(id: String(line[line.index(after: split)...]),
                               path: String(line[line.index(line.startIndex, offsetBy: 8)..<split]))
            }
            self.packages = found.sorted { ($0.system ? 1 : 0, $0.id) < ($1.system ? 1 : 0, $1.id) }
            self.status = found.isEmpty ? "Android did not answer. It is ready about 30 s after the shooting screen appears."
                : "\(found.filter { !$0.system }.count) installed, \(found.filter(\.system).count) system packages."
        }
    }

    func launch(_ package: Package, _ shell: GuestShell) {
        android(shell, "Starting \(package.id)", "monkey -p \(package.id) -c android.intent.category.LAUNCHER 1",
                until: "Events injected\\|No activities\\|Error") { output in
            self.status = output.contains("Events injected: 1")
                ? "Started \(package.id) in Android. The LCD stays with the camera until the app is opened from MENU › Application."
                : "Android did not start \(package.id)."
        }
    }

    func stop(_ package: Package, _ shell: GuestShell) {
        // This firmware's am has no force-stop: end the app's processes instead.
        let command = "n=0; for p in $(busybox chroot /android /system/bin/ps | busybox grep \" \(package.id)\" | busybox sed \"s/^[^ ]* *\\([0-9]*\\).*/\\1/\"); do kill -9 $p; n=$((n+1)); done; echo stopped=$n"
        working = true
        status = "Stopping \(package.id)…"
        shell.run(command, title: "Stopping \(package.id)", timeout: 45) { result in
            self.working = false
            switch result {
            case .success(let answer):
                self.status = answer.output.contains("stopped=0") ? "\(package.id) was not running." : "Stopped \(package.id)."
            case .failure(let error): self.status = error.localizedDescription
            }
        }
    }

    /// Remove a package from the guest. Unless `confirmed`, an alert asks first.
    func uninstall(_ package: Package, _ shell: GuestShell, confirmed: Bool = false) {
        if !confirmed {
            let confirm = NSAlert()
            confirm.messageText = "Uninstall \(package.id)?"
            confirm.informativeText = "The package and its data are removed from the camera's NAND."
            confirm.addButton(withTitle: "Uninstall").hasDestructiveAction = true
            confirm.addButton(withTitle: "Cancel")
            guard confirm.runModal() == .alertFirstButtonReturn else { return }
        }
        android(shell, "Uninstalling \(package.id)", "pm uninstall \(package.id)", until: "Success\\|Failure\\|Error") { output in
            self.status = output.contains("Success") ? "Uninstalled \(package.id)." : "Uninstall failed: \(output.suffix(120))"
            self.refresh(shell)
        }
    }

    func install(_ apk: URL, _ shell: GuestShell) {
        guard !working else { return }
        guard let data = try? Data(contentsOf: apk), data.prefix(2) == Data("PK".utf8) else {
            status = "\(apk.lastPathComponent) is not an APK."
            return
        }
        working = true
        progress = 0
        status = "Uploading \(apk.lastPathComponent) (\(ByteCountFormatter.string(fromByteCount: Int64(data.count), countStyle: .file)))…"
        // /android is a tmpfs: the upload never touches the NAND, pm copies the package itself.
        shell.push(data, to: "/android/a6k/install.apk", executable: false, title: "Uploading \(apk.lastPathComponent)",
                   progress: { self.progress = $0 }) { result in
            self.progress = nil
            self.working = false
            if case .failure(let error) = result { self.status = error.localizedDescription; return }
            self.android(shell, "Installing \(apk.lastPathComponent)", "pm install -r /a6k/install.apk",
                         until: "Success\\|Failure\\|Error", limit: 240) { output in
                shell.run("rm -f /android/a6k/install.apk", title: "Cleaning up", timeout: 15) { _ in }
                self.status = output.contains("Success") ? "Installed \(apk.lastPathComponent)."
                    : "Install failed: \(output.split(whereSeparator: \.isNewline).last.map(String.init) ?? "no answer")"
                self.refresh(shell)
            }
        }
    }
}

/// Left dock: what goes into the camera. Apps, the card, the NAND and checkpoints.
struct ToolsDock: View {
    @ObservedObject var camera: Camera
    @ObservedObject var inspector: InspectorModel
    @ObservedObject var shell: GuestShell
    @AppStorage("tools.tab") private var tab = "Apps"
    @ObservedObject var apps: AppManager
    @Environment(\.openWindow) private var openWindow

    @State private var showSystem = false
    @State private var dropTarget = false
    @State private var card: SDCardVolume?
    @State private var cardError: String?
    @State private var cardPath = ""
    @State private var cardSelection: String?
    @State private var checkpointName = ""
    @State private var pushStatus: String?
    @State private var pushProgress: Double?

    private static let tabs = ["Apps", "Card", "NAND", "Checkpoints"]

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 2) {
                ForEach(Self.tabs, id: \.self) { name in
                    Button { tab = name } label: {
                        Text(name).font(.system(size: 11, weight: .medium)).lineLimit(1).fixedSize()
                            .frame(maxWidth: .infinity).padding(.vertical, 5)
                            .foregroundStyle(tab == name ? Color.primary : Color.secondary)
                            .background(tab == name ? Color.white.opacity(0.09) : .clear, in: .rect(cornerRadius: 6))
                            .contentShape(.rect)
                    }.buttonStyle(.plain)
                        .accessibilityAddTraits(tab == name ? .isSelected : [])
                }
            }.padding(.horizontal, 8).frame(height: 36)
            Bench.hairline.frame(height: 1)
            Group {
                switch tab {
                case "Card": cardPane
                case "NAND": nandPane
                case "Checkpoints": checkpointPane
                default: appsPane
                }
            }.frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        }
        .frame(maxWidth: .infinity)
        .background(Bench.panel)
        .clipped()
        .controlSize(.small)
    }

    private var busy: Bool { camera.starting || inspector.importing }
    private var shellReady: Bool { shell.connected && camera.powerOn && !apps.working }

    // MARK: Apps

    private var appsPane: some View {
        VStack(spacing: 0) {
            VStack(spacing: 6) {
                Image(systemName: "arrow.down.app").font(.system(size: 22)).foregroundStyle(dropTarget ? Color.orange : Color.secondary)
                Text("Drop an .apk to install").font(.system(size: 12, weight: .medium))
                Button("Choose APK…") { chooseAPK() }.disabled(!shellReady)
                if let progress = apps.progress { ProgressView(value: progress).padding(.horizontal, 20) }
            }
            .frame(maxWidth: .infinity).padding(.vertical, 14)
            .background(RoundedRectangle(cornerRadius: 10).strokeBorder(dropTarget ? Color.orange : Color.white.opacity(0.14),
                                                                        style: StrokeStyle(lineWidth: 1, dash: [5, 4])))
            .padding(10)
            .dropDestination(for: URL.self) { urls, _ in
                guard shellReady, let apk = urls.first(where: { $0.pathExtension.lowercased() == "apk" }) else { return false }
                apps.install(apk, shell)
                return true
            } isTargeted: { dropTarget = $0 }
            HStack {
                Text("Packages").font(.system(size: 11, weight: .semibold)).foregroundStyle(.secondary)
                Spacer()
                Toggle("System", isOn: $showSystem).toggleStyle(.checkbox)
                Button { apps.refresh(shell) } label: { Image(systemName: "arrow.clockwise") }
                    .disabled(!shellReady).help("Read the package list").accessibilityLabel("Refresh packages")
            }.padding(.horizontal, 12).padding(.bottom, 6)
            Bench.hairline.frame(height: 1)
            if !shell.connected {
                BenchEmpty(title: "No guest shell", detail: camera.serialConsole
                           ? "Apps are managed through the camera's root shell, which is available while the camera runs."
                           : "Turn on “Root shell on UART 2” in Settings › Engine and restart the camera.")
            } else {
                List(apps.packages.filter { showSystem || !$0.system }) { package in
                    HStack(spacing: 6) {
                        VStack(alignment: .leading, spacing: 1) {
                            Text(package.id).font(Bench.readout).lineLimit(1).truncationMode(.head)
                            Text(package.system ? "system" : "installed").font(.system(size: 10)).foregroundStyle(.tertiary)
                        }
                        Spacer(minLength: 4)
                        Button { apps.launch(package, shell) } label: { Image(systemName: "play.fill").frame(width: 22, height: 22) }
                            .help("Launch").accessibilityLabel("Launch \(package.id)")
                        Button { apps.stop(package, shell) } label: { Image(systemName: "stop.fill").frame(width: 22, height: 22) }
                            .help("Stop its processes").accessibilityLabel("Stop \(package.id)")
                        Button { apps.uninstall(package, shell) } label: { Image(systemName: "trash").frame(width: 22, height: 22) }
                            .disabled(package.system).help("Uninstall").accessibilityLabel("Uninstall \(package.id)")
                    }.buttonStyle(.borderless).imageScale(.large).disabled(!shellReady)
                }.listStyle(.plain).scrollContentBackground(.hidden)
            }
            statusLine(apps.status, working: apps.working)
        }
    }

    private func chooseAPK() {
        let picker = NSOpenPanel()
        picker.allowedContentTypes = [UTType(filenameExtension: "apk") ?? .data]
        picker.prompt = "Install"
        if picker.runModal() == .OK, let url = picker.url { apps.install(url, shell) }
    }

    // MARK: Card

    private var cardPane: some View {
        VStack(spacing: 0) {
            BenchSection(title: "Virtual SD card") {
                Readout(label: "Image", value: camera.cardURL?.lastPathComponent ?? "No card")
                HStack(spacing: 6) {
                    Button("New 4 GB") { camera.createCard() }
                    Button("Choose…") { camera.chooseCard() }
                    Button("Eject") { camera.ejectCard() }.disabled(camera.cardURL == nil)
                }.disabled(busy)
                if let error = camera.cardError { Text(error).font(Bench.label).foregroundStyle(.red) }
            }
            HStack(spacing: 6) {
                Button {
                    let parent = (cardPath as NSString).deletingLastPathComponent
                    cardPath = parent == "/" ? "" : parent
                } label: { Image(systemName: "arrow.up") }
                    .disabled(cardPath.isEmpty).help("Parent folder").accessibilityLabel("Parent folder")
                Text(cardPath.isEmpty ? "/" : cardPath).font(Bench.readout).lineLimit(1).truncationMode(.head)
                Spacer()
                Button { loadCard() } label: { Image(systemName: "arrow.clockwise") }
                    .help("Read the card again").accessibilityLabel("Refresh the card listing")
            }.padding(.horizontal, 12).padding(.vertical, 7)
            Bench.hairline.frame(height: 1)
            if let card {
                List(card.children(of: cardPath), selection: $cardSelection) { item in
                    HStack {
                        Image(systemName: item.kind == .folder ? "folder" : "doc").foregroundStyle(.secondary)
                        Text(item.name).font(Bench.readout).lineLimit(1)
                        Spacer()
                        if item.kind == .file {
                            Text(ByteCountFormatter.string(fromByteCount: Int64(item.size), countStyle: .file))
                                .font(.system(size: 10)).foregroundStyle(.tertiary)
                        }
                    }.tag(item.path).contentShape(.rect)
                        .onTapGesture(count: 2) { if item.kind == .folder { cardPath = item.path; cardSelection = nil } }
                        .simultaneousGesture(TapGesture().onEnded { cardSelection = item.path })
                }.listStyle(.plain).scrollContentBackground(.hidden)
                    .dropDestination(for: URL.self) { urls, _ in inject(urls); return true }
            } else {
                BenchEmpty(title: camera.cardURL == nil ? "No card inserted" : "Card not readable",
                           detail: cardError ?? "Insert a card to browse it.")
            }
            Bench.hairline.frame(height: 1)
            HStack(spacing: 6) {
                Button("Add Files…") { chooseInjection() }.disabled(camera.cardURL == nil || busy)
                    .help("Powers the camera off, copies the files into this folder and starts it again")
                Button("Export…") { exportCardFile() }
                    .disabled(card?.entries.first { $0.path == cardSelection }?.kind != .file)
                Spacer()
            }.padding(.horizontal, 12).padding(.vertical, 8)
            statusLine(inspector.imageStatus, working: inspector.importing)
        }
        .onAppear { loadCard() }
        .onChange(of: camera.cardURL) { _, _ in cardPath = ""; loadCard() }
        .onChange(of: camera.ready) { _, ready in if ready { loadCard() } }
    }

    private func loadCard() {
        guard let url = camera.cardURL else { card = nil; cardError = nil; return }
        do { card = try SDCardVolume(image: url); cardError = nil }
        catch { card = nil; cardError = "The image has no FAT volume this browser can read, or the camera is writing it. Refresh to try again." }
    }

    private func chooseInjection() {
        let picker = NSOpenPanel()
        picker.allowsMultipleSelection = true
        picker.canChooseDirectories = true
        picker.prompt = "Copy to Card"
        picker.message = "The camera restarts to take the files."
        if picker.runModal() == .OK { inject(picker.urls) }
    }

    private func inject(_ urls: [URL]) {
        guard !urls.isEmpty, camera.cardURL != nil, !busy else { return }
        camera.injectFiles(urls, into: String(cardPath.dropFirst()))
    }

    private func exportCardFile() {
        guard let card, let item = card.entries.first(where: { $0.path == cardSelection }) else { return }
        let picker = NSSavePanel()
        picker.nameFieldStringValue = item.name
        guard picker.runModal() == .OK, let url = picker.url else { return }
        do { try card.read(item).write(to: url, options: .atomic) }
        catch { cardError = error.localizedDescription }
    }

    // MARK: NAND

    private var nandPane: some View {
        ScrollView {
            VStack(spacing: 0) {
                BenchSection(title: "Working NAND") {
                    Text(inspector.imageStatus).font(Bench.label).foregroundStyle(.secondary).textSelection(.enabled)
                    HStack(spacing: 6) {
                        Button("Import NAND…") { camera.chooseNAND() }
                        Button("Reset to Clean") { camera.resetVirtualNAND() }
                    }.disabled(busy)
                    Button("Open NAND Studio…") { openWindow(id: "nand-studio") }
                        .help("Partition file browser, NVRAM editor and firmware checks")
                }
                BenchSection(title: "Load a patch") {
                    Button("Apply Partition Images…") { camera.choosePartitions() }.disabled(busy)
                    Text("Validates a partition image or an unpacked firmware folder, writes it into a copy of the imported NAND and restarts.")
                        .font(.system(size: 10)).foregroundStyle(.tertiary)
                    ForEach(inspector.firmwareChecks) { check in
                        Readout(label: check.name, value: check.result.rawValue)
                    }
                }
                BenchSection(title: "Load a binary") {
                    Button("Push File to Guest…") { pushBinary() }.disabled(!shell.connected || !camera.powerOn || pushProgress != nil)
                    if let pushProgress { ProgressView(value: pushProgress) }
                    Text(pushStatus ?? "Uploads to /android/a6k (RAM, executable, gone at power-off) through the root shell.")
                        .font(.system(size: 10)).foregroundStyle(pushStatus == nil ? .tertiary : .secondary).textSelection(.enabled)
                }
                BenchSection(title: "Partitions", trailing: inspector.partitions.isEmpty ? nil : "\(inspector.partitions.count)") {
                    if inspector.partitions.isEmpty {
                        Text("Import a logical NAND dump to see its partition map.").font(Bench.label).foregroundStyle(.secondary)
                    }
                    ForEach(inspector.partitions) { partition in
                        Readout(label: partition.name, value: String(format: "0x%08llX · %@", partition.offset,
                                                                    ByteCountFormatter.string(fromByteCount: Int64(partition.capacity), countStyle: .file)))
                    }
                }
            }
        }
    }

    private func pushBinary() {
        let picker = NSOpenPanel()
        picker.prompt = "Push"
        guard picker.runModal() == .OK, let url = picker.url, let data = try? Data(contentsOf: url) else { return }
        let target = "/android/a6k/" + url.lastPathComponent.replacingOccurrences(of: " ", with: "_")
        pushProgress = 0
        pushStatus = "Uploading \(url.lastPathComponent)…"
        shell.push(data, to: target, executable: true, title: "Uploading \(url.lastPathComponent)",
                   progress: { pushProgress = $0 }) { result in
            pushProgress = nil
            switch result {
            case .success: pushStatus = "\(target) is in place (\(data.count.formatted()) bytes, MD5 checked)."
            case .failure(let error): pushStatus = error.localizedDescription
            }
        }
    }

    // MARK: Checkpoints

    private var checkpointPane: some View {
        VStack(spacing: 0) {
            BenchSection(title: "Save") {
                HStack(spacing: 6) {
                    TextField("Name", text: $checkpointName).textFieldStyle(.roundedBorder)
                    Button("Save") {
                        let name = checkpointName.trimmingCharacters(in: .whitespaces)
                        camera.saveCheckpoint(named: name.isEmpty ? Checkpoint.defaultName() : name)
                        checkpointName = ""
                    }.disabled(busy)
                }
                Text("A checkpoint holds the NAND and the card as they are now. Restoring one restarts the camera; the engine cannot yet save a running machine.")
                    .font(.system(size: 10)).foregroundStyle(.tertiary)
            }
            if camera.checkpoints.isEmpty {
                BenchEmpty(title: "No checkpoints", detail: "Save one before an experiment that writes to the NAND or the card.")
            } else {
                List(camera.checkpoints) { checkpoint in
                    HStack(spacing: 6) {
                        VStack(alignment: .leading, spacing: 1) {
                            Text(checkpoint.name).font(.system(size: 12)).lineLimit(1)
                            Text(checkpoint.date.formatted(date: .abbreviated, time: .shortened) + (checkpoint.card.map { " · NAND + \($0)" } ?? " · NAND"))
                                .font(.system(size: 10)).foregroundStyle(.tertiary).lineLimit(1)
                        }
                        Spacer(minLength: 4)
                        Button("Restore") { camera.restoreCheckpoint(checkpoint) }.disabled(busy)
                        Button { camera.deleteCheckpoint(checkpoint) } label: { Image(systemName: "trash") }
                            .buttonStyle(.borderless).help("Delete").accessibilityLabel("Delete \(checkpoint.name)")
                    }
                }.listStyle(.plain).scrollContentBackground(.hidden)
            }
            statusLine(inspector.imageStatus, working: inspector.importing)
        }
        .onAppear { camera.reloadCheckpoints() }
    }

    private func statusLine(_ text: String, working: Bool) -> some View {
        HStack(spacing: 6) {
            if working { ProgressView().controlSize(.small) }
            Text(text).font(.system(size: 10.5)).foregroundStyle(.secondary).lineLimit(2).textSelection(.enabled)
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 12).padding(.vertical, 7).frame(maxWidth: .infinity, alignment: .leading)
        .background(Bench.well)
    }
}
