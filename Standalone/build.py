#!/usr/bin/env python3
"""Package the locally built Apple Silicon emulator as a relocatable macOS app."""
from pathlib import Path
import base64
import json
import os
import plistlib
import runpy
import shutil
import subprocess
import tempfile

SOURCE = Path(__file__).resolve().parent
WORKSPACE = SOURCE.parent
REPO = WORKSPACE / "a6000-qemu"
QEMU = REPO / "qemu"
# A6K_APP builds a second bundle (for example a development copy next to a running app);
# give it its own A6K_BUNDLE_ID so it keeps separate settings.
APP = Path(os.environ.get("A6K_APP", WORKSPACE / "A6K Emulator.app")).resolve()
BUNDLE_ID = os.environ.get("A6K_BUNDLE_ID", "local.a6k.emulator")
CONTENTS = APP / "Contents"
RESOURCES = CONTENTS / "Resources"
ENGINE = RESOURCES / "Engine"
EXECUTABLE = CONTENTS / "MacOS" / "A6KEmulator"


def run(*args):
    subprocess.run(args, check=True)


def bundle_dependencies(binary):
    seen = set()

    def visit(target, original):
        if target in seen:
            return
        seen.add(target)
        lines = subprocess.check_output(["otool", "-L", original], text=True).splitlines()[1:]
        for line in lines:
            name = line.strip().split(" (compatibility version", 1)[0]
            if not name.startswith("/opt/homebrew/"):
                continue
            source = Path(name)
            library = ENGINE / source.name
            if target == library:
                continue
            if not library.exists():
                shutil.copy2(source, library)
                library.chmod(0o755)
            visit(library, source)
            run("install_name_tool", "-change", name, "@loader_path/" + source.name, target)
        if target.suffix == ".dylib":
            run("install_name_tool", "-id", "@loader_path/" + target.name, target)
        run("codesign", "--force", "--sign", "-", target)

    visit(ENGINE / binary.name, binary)


def make_card_template():
    mksd = runpy.run_path(str(REPO / "tools/mksd.py"))["mksd"]
    with tempfile.TemporaryDirectory(prefix="a6k-sd-") as folder:
        image = Path(folder) / "card.img"
        layout = mksd(image, 4, "A6K")
        start, reserved, fat = (layout[key] for key in ("nom", "rsc", "sf"))
        sectors = (0, start, start + 1, start + 6, start + 7,
                   start + reserved, start + reserved + fat, layout["data"])
        regions = []
        with image.open("rb") as handle:
            for sector in sectors:
                offset = sector * 512
                handle.seek(offset)
                regions.append({"offset": offset, "data": base64.b64encode(handle.read(512)).decode()})
        (RESOURCES / "sd-template.json").write_text(json.dumps({
            "size": image.stat().st_size, "regions": regions,
        }))


def make_app_icon():
    """Render Tools/icon/make_icon.swift into Contents/Resources/AppIcon.icns (all macOS icon sizes)."""
    with tempfile.TemporaryDirectory(prefix="a6k-icon-") as folder:
        master = Path(folder) / "icon-1024.png"
        run("swift", "-module-cache-path", "/tmp/a6k-swift-cache", WORKSPACE / "Tools/icon/make_icon.swift", master)
        iconset = Path(folder) / "AppIcon.iconset"
        iconset.mkdir()
        for points in (16, 32, 128, 256, 512):
            for scale in (1, 2):
                pixels = points * scale
                name = f"icon_{points}x{points}" + ("@2x" if scale == 2 else "") + ".png"
                if pixels == 1024:
                    shutil.copy2(master, iconset / name)
                else:
                    subprocess.run(["sips", "-z", str(pixels), str(pixels), str(master), "--out", str(iconset / name)],
                                   check=True, stdout=subprocess.DEVNULL)
        run("iconutil", "-c", "icns", iconset, "-o", RESOURCES / "AppIcon.icns")


def main():
    for folder in (EXECUTABLE.parent, ENGINE / "bios"):
        folder.mkdir(parents=True, exist_ok=True)
    run("swiftc", "-parse-as-library", "-O", "-module-cache-path", "/tmp/a6k-swift-cache", "-target", "arm64-apple-macos14.0",
        *(sorted(SOURCE.glob("*.swift"))), "-lz", "-o", EXECUTABLE)
    for name in ("camera-rear.png", "camera-top.png"):
        shutil.copy2(SOURCE / name, RESOURCES)
    make_app_icon()
    for obsolete in ("camera.jpg", "camera-rear.jpg", "camera-top.jpg"):
        (RESOURCES / obsolete).unlink(missing_ok=True)
    # The web interface's page (Standalone/Web, without its protocol notes); stale files are removed.
    web = RESOURCES / "Web"
    if web.exists():
        shutil.rmtree(web)
    web.mkdir(parents=True)
    for path in sorted((SOURCE / "Web").iterdir()):
        if path.is_file() and path.name != "PROTOCOL.md" and not path.name.startswith("."):
            shutil.copy2(path, web / path.name)
    make_card_template()
    binary = QEMU / "build/qemu-system-arm"
    shutil.copy2(binary, ENGINE)
    bundle_dependencies(binary)
    for path in (QEMU / "pc-bios").iterdir():
        if path.is_file() and path.suffix in (".bin", ".rom", ".img", ".fd"):
            shutil.copy2(path, ENGINE / "bios")
    firmware = REPO / "firmware/unpacked/firmware.tar_unpacked/0700_part_image/dev/nflasha3_unpacked_unpacked"
    for path in (firmware / "vmlinux.bin", REPO / "provision/loader.cpio", REPO / "provision/prov.cpio",
                 REPO / "data/handoff_80021000.bin", REPO / "data/submicro_frames.bin"):
        shutil.copy2(path, ENGINE)
    loader = (ENGINE / "loader.cpio").read_bytes()
    condition = b"if [ -f /mnt/setting/updater/mode ]; then"
    if loader.count(condition) != 1:
        raise RuntimeError("Could not identify the updater boot decision in the loader.")
    for name, replacement in (("loader-normal.cpio", b"if false; then"), ("loader-updater.cpio", b"if true; then")):
        (ENGINE / name).write_bytes(loader.replace(condition, replacement.ljust(len(condition), b" ")))
    normal = (ENGINE / "loader-normal.cpio").read_bytes()
    # Supply the bootloader-owned wake reason in the staged RAM settings.
    # Preserve the archive member's length and all subsequent cpio offsets.
    marker = b"# loader boot mode 1 = COLD (the file keeps the last real power-on's 2 = HOT)."
    if normal.count(marker) != 1:
        raise RuntimeError("Could not locate the RAM boot settings in the camera loader.")
    # Backup 0x510013 is the power-on reason mask: bit 0 power switch, bit 1
    # Playback, bit 2 Menu. The real bootloader rewrites it on every boot. A
    # normal boot must set it too: the firmware saves Backup, so after one
    # Playback boot every later power-on opened Playback.
    for name, mask in (("playback", "02000000"), ("menu", "04000000"), ("normal", "01000000")):
        command = f'a6kcopy -bkset 0x00510013 {mask} || fail "wake reason"'.encode()
        (ENGINE / f"loader-{name}.cpio").write_bytes(normal.replace(marker, command.ljust(len(marker))))
    seed = RESOURCES / "camera.nand"
    if not seed.exists():
        run("cp", "-c", REPO / "state/a6000.nand.pristine", seed)
    seed.chmod(0o600)
    shutil.copy2(REPO / "LICENSE", RESOURCES / "Emulator License.txt")
    with (CONTENTS / "Info.plist").open("wb") as plist:
        plistlib.dump({
            "CFBundleExecutable": EXECUTABLE.name, "CFBundleIdentifier": BUNDLE_ID,
            "CFBundleName": APP.stem, "CFBundlePackageType": "APPL",
            "CFBundleVersion": "1", "CFBundleShortVersionString": "1.0", "LSMinimumSystemVersion": "27.2",
            "NSHighResolutionCapable": True,
            "CFBundleIconFile": "AppIcon",
            # An .apk opened with the app is installed into the guest.
            "CFBundleDocumentTypes": [{"CFBundleTypeName": "Android package", "CFBundleTypeExtensions": ["apk"],
                                       "CFBundleTypeRole": "Viewer", "LSHandlerRank": "Alternate"}],
        }, plist)
    run("codesign", "--force", "--sign", "-", APP)
    run("codesign", "--verify", "--deep", "--strict", APP)


if __name__ == "__main__":
    main()
