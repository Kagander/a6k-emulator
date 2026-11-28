#!/bin/sh
# Build a6000-qemu/firmware/ida/av-cam.i64 from the unpacked av-cam.bin.
set -e
root=$(cd "$(dirname "$0")/../.." && pwd)
ida=$(ls -d /Applications/IDA*/Contents/MacOS | head -1)
src="$root/a6000-qemu/firmware/unpacked/firmware.tar_unpacked/0700_part_image/dev/nflasha3_unpacked_unpacked/av-cam.bin"
out="$root/a6000-qemu/firmware/ida"
mkdir -p "$out"
cp "$src" "$out/av-cam.bin"
rm -f "$out/av-cam.bin.i64" "$out/av-cam.i64" "$out"/av-cam.id? "$out/av-cam.nam" "$out/av-cam.til"
cd "$out"
exec "$ida/idat" -A -parm:ARMv7-A -L"$out/build.log" \
    -S"\"$root/Tools/ida/build_db.py\" \"$root/Tools/ida/names.py\"" av-cam.bin
