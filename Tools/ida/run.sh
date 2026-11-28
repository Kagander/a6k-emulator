#!/bin/sh
# Run an IDAPython script on the av-cam database:  run.sh SCRIPT [ARGS...]
# The script's print output is written to stdout.
root=$(cd "$(dirname "$0")/../.." && pwd)
ida=$(ls -d /Applications/IDA*/Contents/MacOS | head -1)
db="$root/a6000-qemu/firmware/ida/av-cam.bin.i64"
log=$(mktemp -t idarun)
s="\"$1\""; shift
for a in "$@"; do s="$s \"$a\""; done
TERM=dumb "$ida/idat" -A -L"$log" -S"$s" "$db" >/dev/null 2>&1
sed -n '/^\[\[out\]\]$/,$p' "$log" | sed 1d
rm -f "$log"
