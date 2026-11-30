#!/bin/bash
# Build the Mods-menu payload as a flat binary linked for one boot.
#   build3.sh OUTDIR CAVE STATE VU2_BASE WS_SLOT LOOK_DATA TABLES PB_STATE      (hex)
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
OUT=$1 CAVE=$2 STATE=$3 VU=$4 WS=$5 LOOK=$6 TABLES=$7 PB=$8
LLVM=/opt/homebrew/opt/llvm/bin
mkdir -p "$OUT"
h(){ printf '0x%x' $(( VU + $1 )); }   # viewUnified2 base + offset (Thumb bit included in offset)
cflags=(--target=armv7a-none-eabi -mthumb -mcpu=cortex-a5 -mfloat-abi=soft
        -Os -ffreestanding -fno-builtin -nostdlib -fno-pic -fno-stack-protector
        -fomit-frame-pointer -fno-unwind-tables -fno-asynchronous-unwind-tables
        -mno-unaligned-access -Wall -Wextra -Werror)
xcrun clang "${cflags[@]}" -I"$here" -c "$here/mods_menu3.c" -o "$OUT/mods_menu3.o"
/opt/homebrew/bin/ld.lld --build-id=none -T "$here/payload.ld" \
  --defsym=mm_cave="$CAVE" --defsym=mm_state_addr="$STATE" --defsym=mm_ws_slot="$WS" --defsym=mm_look_addr="$LOOK" --defsym=mm_tables_addr="$TABLES" --defsym=mm_pb_addr="$PB" \
  --defsym=mm_orig_get="$(h 0x1b475b)" --defsym=mm_orig_gray="$(h 0x1b4697)" \
  --defsym=mm_orig_vgray="$(h 0x1b467f)" --defsym=mm_orig_inval="$(h 0x1b463f)" \
  --defsym=mm_orig_set="$(h 0x1b460f)" \
  "$OUT/mods_menu3.o" -o "$OUT/payload.elf"
if "$LLVM/llvm-nm" "$OUT/payload.elf" | grep -E ' [Uu] |memcpy|memset|__aeabi'; then
  echo "unexpected undefined symbol or runtime helper" >&2; exit 1
fi
"$LLVM/llvm-objcopy" -O binary --only-section=.text "$OUT/payload.elf" "$OUT/payload.bin"
"$LLVM/llvm-nm" -n "$OUT/payload.elf" > "$OUT/payload.sym"
"$LLVM/llvm-objdump" -d --triple=thumbv7 "$OUT/payload.elf" > "$OUT/payload.dis"
if grep -E '\b(v[a-z]+\.(f32|f64|i32|32|64)|vpush|vpop|vldr|vstr|vmov)\b' "$OUT/payload.dis"; then
  echo "VFP instruction in payload" >&2; exit 1
fi
echo "payload $(wc -c < "$OUT/payload.bin" | tr -d ' ') bytes at $CAVE"
