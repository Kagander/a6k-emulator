#!/bin/bash
# Build the PerfFix a6000 payload as a flat binary linked for one boot.
#   build.sh OUTDIR CAVE_VA LIBOBJ_BASE STATE_VA      (hex, e.g. 0x0401a9f0)
# Outputs OUTDIR/payload.elf, payload.bin, payload.sym, payload.dis.
# Reference build (addresses only for review): build.sh OUTDIR 0x10000 0x5936000 0x6a18be0
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
OUT=$1 CAVE=$2 LIBOBJ=$3 STATE=$4
LLVM=/opt/homebrew/opt/llvm/bin
mkdir -p "$OUT"
cflags=(--target=armv7a-none-eabi -mthumb -mcpu=cortex-a5 -mfloat-abi=soft
        -Os -ffreestanding -fno-builtin -nostdlib -fno-pic -fno-stack-protector
        -fomit-frame-pointer -fno-unwind-tables -fno-asynchronous-unwind-tables
        -mno-unaligned-access -Wall -Wextra -Werror)
xcrun clang "${cflags[@]}" -c "$here/perf_fix_a6000.c" -o "$OUT/perf_fix.o"
xcrun clang "${cflags[@]}" -c "$here/perf_fix_a6000_tramp.S" -o "$OUT/tramp.o"
/opt/homebrew/bin/ld.lld --build-id=none -T "$here/payload.ld" \
  --defsym=pf_cave="$CAVE" --defsym=pf_libobj_base="$LIBOBJ" --defsym=pf_state="$STATE" \
  "$OUT/perf_fix.o" "$OUT/tramp.o" -o "$OUT/payload.elf"
if "$LLVM/llvm-nm" "$OUT/payload.elf" | grep -E ' [Uu] |memcpy|memset|__aeabi'; then
  echo "unexpected undefined symbol or runtime helper" >&2; exit 1
fi
"$LLVM/llvm-objcopy" -O binary --only-section=.text "$OUT/payload.elf" "$OUT/payload.bin"
"$LLVM/llvm-nm" -n "$OUT/payload.elf" > "$OUT/payload.sym"
"$LLVM/llvm-objdump" -d --triple=thumbv7 "$OUT/payload.elf" > "$OUT/payload.dis"
# VFP/NEON must not appear (the hooks run on the UI thread between softfp calls)
if grep -E '\b(v[a-z]+\.(f32|f64|i32|32|64)|vpush|vpop|vldr|vstr|vmov)\b' "$OUT/payload.dis"; then
  echo "VFP instruction in payload" >&2; exit 1
fi
echo "payload $(wc -c < "$OUT/payload.bin" | tr -d ' ') bytes at $CAVE"
