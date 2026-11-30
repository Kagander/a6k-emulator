#!/bin/bash
# Build the PhotonBin payload for one boot.   build.sh OUTDIR CAVE STATE CONT   (hex)
#   CAVE  where the code goes (r-x), STATE  struct pb_state (rw), CONT  libmpr base + 0x381a20
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
OUT=$1 CAVE=$2 STATE=$3 CONT=$4
LLVM=/opt/homebrew/opt/llvm/bin
mkdir -p "$OUT"
cflags=(--target=armv7a-none-eabi -mthumb -mcpu=cortex-a5 -mfloat-abi=soft
        -Os -ffreestanding -fno-builtin -nostdlib -fno-pic -fno-stack-protector
        -fomit-frame-pointer -fno-unwind-tables -fno-asynchronous-unwind-tables
        -mno-unaligned-access -Wall -Wextra -Werror)
xcrun clang "${cflags[@]}" -c "$here/photonbin_a6000.c" -o "$OUT/pb.o"
xcrun clang --target=armv7a-none-eabi -mthumb -mcpu=cortex-a5 -c "$here/photonbin_tramp.S" -o "$OUT/tramp.o"
/opt/homebrew/bin/ld.lld --build-id=none -T "$here/payload.ld" \
  --defsym=pb_cave="$CAVE" --defsym=pb_state_addr="$STATE" --defsym=pb_cont="$(printf '0x%x' $(( CONT | 1 )))" \
  "$OUT/tramp.o" "$OUT/pb.o" -o "$OUT/payload.elf"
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
