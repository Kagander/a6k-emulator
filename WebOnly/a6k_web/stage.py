"""Build an engine folder from a repository checkout (the staging part of Standalone/build.py).

The result holds the files the Mac app keeps in Contents/Resources and Contents/Resources/Engine: the QEMU
binary, its pc-bios files, the firmware kernel, the four boot loaders, the provisioning initramfs, the warm-boot
hand-off files, the SD card template, the seed NAND and the camera renders. Packaging steps that only make sense
for a macOS bundle (codesign, otool, install_name_tool) are left out: on Linux and Windows QEMU's shared libraries
come from the system or must sit next to the binary.
"""

from __future__ import annotations

import base64
import json
import os
import runpy
import shutil
import tempfile
from typing import List, Optional, Tuple

from .core import EmulatorError, log
from .hostinfo import clone_file, qemu_binary_name

__all__ = ["stage"]

_FIRMWARE = os.path.join("firmware", "unpacked", "firmware.tar_unpacked", "0700_part_image", "dev",
                         "nflasha3_unpacked_unpacked")
_DATA_HELP = ("These files are private camera data you prepare yourself from Sony's updater and your own camera; "
              "see a6000-qemu/data/README.md. The provision/*.cpio files are made by a6000-qemu/run.sh.")


def _write(path: str, data: bytes) -> None:
    """Write a file atomically (a temporary sibling, then os.replace)."""
    fd, temporary = tempfile.mkstemp(prefix=".stage-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        if os.name != "nt":
            os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise


def _copy(source: str, target: str) -> None:
    """shutil.copy2 through a temporary sibling and os.replace: a failed copy leaves the old file whole, and a
    binary a running engine uses is replaced instead of rewritten in place (Linux refuses that: "Text file
    busy")."""
    fd, temporary = tempfile.mkstemp(prefix=".stage-", dir=os.path.dirname(target))
    os.close(fd)
    try:
        shutil.copy2(source, temporary)
        os.replace(temporary, target)
    except BaseException:
        if os.path.exists(temporary):
            os.unlink(temporary)
        raise


def _loaders(loader: bytes) -> List[Tuple[str, bytes]]:
    """The four boot loaders, patched like build.py. Every patch keeps its archive member's length, so all later
    cpio offsets stay valid."""
    condition = b"if [ -f /mnt/setting/updater/mode ]; then"
    if loader.count(condition) != 1:
        raise EmulatorError("Could not identify the updater boot decision in the loader.")
    normal = loader.replace(condition, b"if false; then".ljust(len(condition), b" "))
    updater = loader.replace(condition, b"if true; then".ljust(len(condition), b" "))
    # Supply the bootloader-owned wake reason in the staged RAM settings.
    marker = b"# loader boot mode 1 = COLD (the file keeps the last real power-on's 2 = HOT)."
    if normal.count(marker) != 1:
        raise EmulatorError("Could not locate the RAM boot settings in the camera loader.")
    # Backup 0x510013 is the power-on reason mask: bit 0 power switch, bit 1 Playback, bit 2 Menu. The real
    # bootloader rewrites it on every boot. A normal boot must set it too: the firmware saves Backup, so after
    # one Playback boot every later power-on opened Playback.
    result = [("loader-updater.cpio", updater)]
    for name, mask in (("playback", "02000000"), ("menu", "04000000"), ("normal", "01000000")):
        command = f'a6kcopy -bkset 0x00510013 {mask} || fail "wake reason"'.encode()
        result.append((f"loader-{name}.cpio", normal.replace(marker, command.ljust(len(marker)))))
    return result


def _card_template(mksd_path: str) -> bytes:
    """sd-template.json (make_card_template): the sectors mksd.py writes on a blank 4 GiB card, so the server can
    create cards without the tool. The temporary image is sparse where the file system allows it."""
    mksd = runpy.run_path(mksd_path)["mksd"]
    with tempfile.TemporaryDirectory(prefix="a6k-sd-") as folder:
        image = os.path.join(folder, "card.img")
        layout = mksd(image, 4, "A6K")
        start, reserved, fat = (layout[key] for key in ("nom", "rsc", "sf"))
        sectors = (0, start, start + 1, start + 6, start + 7,
                   start + reserved, start + reserved + fat, layout["data"])
        regions = []
        with open(image, "rb") as handle:
            for sector in sectors:
                offset = sector * 512
                handle.seek(offset)
                regions.append({"offset": offset, "data": base64.b64encode(handle.read(512)).decode()})
        size = os.path.getsize(image)
    return json.dumps({"size": size, "regions": regions}).encode()


def stage(repo: str, out: str, qemu: Optional[str] = None) -> List[str]:
    """Stage the engine folder `out` from the checkout `repo` (the workspace root that holds a6000-qemu/).
    `qemu` overrides the binary (default a6000-qemu/qemu/build/qemu-system-arm[.exe]). Returns notes about steps
    that were skipped (they are also logged). Raises EmulatorError before writing anything when inputs are
    missing."""
    repo = os.path.abspath(repo)
    out = os.path.abspath(out)
    engine = os.path.join(repo, "a6000-qemu")
    if not os.path.isdir(engine):
        raise EmulatorError(f"{repo} is not an A6K Emulator checkout: it has no a6000-qemu folder.")
    binary = os.path.abspath(qemu) if qemu else os.path.join(engine, "qemu", "build", qemu_binary_name())
    if not os.path.isfile(binary):
        raise EmulatorError(f"The camera engine is not built: {binary} does not exist. "
                            "Build it with: ninja -C a6000-qemu/qemu/build qemu-system-arm")
    bios = os.path.join(engine, "qemu", "pc-bios")
    standalone = os.path.join(repo, "Standalone")
    mksd = os.path.join(engine, "tools", "mksd.py")
    for path in (bios, mksd):
        if not os.path.exists(path):
            raise EmulatorError(f"The checkout is incomplete: {path} does not exist.")

    loader_source = os.path.join(engine, "provision", "loader.cpio")
    copies = [(os.path.join(engine, _FIRMWARE, "vmlinux.bin"), "vmlinux.bin"),
              (os.path.join(engine, "provision", "prov.cpio"), "prov.cpio"),
              (os.path.join(engine, "data", "handoff_80021000.bin"), "handoff_80021000.bin"),
              (os.path.join(engine, "data", "submicro_frames.bin"), "submicro_frames.bin")]
    missing = [os.path.relpath(path, repo) for path in [loader_source] + [source for source, _ in copies]
               if not os.path.isfile(path)]
    if missing:
        raise EmulatorError("Missing camera data: " + ", ".join(missing) + ". " + _DATA_HELP)
    with open(loader_source, "rb") as handle:
        loaders = _loaders(handle.read())
    template = _card_template(mksd)

    notes: List[str] = []
    os.makedirs(os.path.join(out, "bios"), exist_ok=True)
    # Under the name serve looks for, whatever --qemu was called.
    _copy(binary, os.path.join(out, qemu_binary_name()))
    for name in sorted(os.listdir(bios)):
        path = os.path.join(bios, name)
        if os.path.isfile(path) and os.path.splitext(name)[1] in (".bin", ".rom", ".img", ".fd"):
            _copy(path, os.path.join(out, "bios", name))
    for source, name in copies:
        _copy(source, os.path.join(out, name))
    for name, data in loaders:
        _write(os.path.join(out, name), data)
    _write(os.path.join(out, "sd-template.json"), template)

    seed = os.path.join(out, "camera.nand")
    pristine = os.path.join(engine, "state", "a6000.nand.pristine")
    if os.path.exists(seed):
        if os.name != "nt":
            os.chmod(seed, 0o600)
    elif os.path.isfile(pristine):
        clone_file(pristine, seed)
    else:
        notes.append(f"No seed NAND: {os.path.relpath(pristine, repo)} does not exist, so camera.nand was not "
                     "staged. Prepare it as a6000-qemu/data/README.md describes, or import a NAND in the web page.")

    for name in ("camera-rear.png", "camera-top.png"):
        source = os.path.join(standalone, name)
        if os.path.isfile(source):
            _copy(source, os.path.join(out, name))
        else:
            notes.append(f"No camera render {name} in {standalone}, so it was not staged.")
    for note in notes:
        log(note)
    return notes
