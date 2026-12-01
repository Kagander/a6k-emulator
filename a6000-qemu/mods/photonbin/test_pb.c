/* Host harness: run the camera's pb_bin() on a synthetic cRAW file.
 *   xcrun clang -O2 -o /tmp/test_pb test_pb.c && /tmp/test_pb IN.craw SRC.bin ROWS OUT_H KERNEL OUT.u16 */
#define PB_HOST_TEST 1
#define PB_STATIC
#include "photonbin_a6000.c"
#include <stdio.h>
#include <stdlib.h>
int main(int argc, char **argv) {
    if (argc != 7) return 2;
    FILE *f = fopen(argv[1], "rb"); uint32_t rows = (uint32_t)atoi(argv[3]), out_h = (uint32_t)atoi(argv[4]);
    uint8_t *raw = malloc(PB_IN_W * rows); if (fread(raw, 1, PB_IN_W * rows, f) != PB_IN_W * rows) return 3; fclose(f);
    uint8_t src[0x64]; f = fopen(argv[2], "rb"); if (fread(src, 1, 0x64, f) != 0x64) return 4; fclose(f);
    struct pb_work *w = malloc(sizeof *w);
    uint32_t n = pb_bin(raw, src, rows, PB_OUT_W, out_h, (uint32_t)atoi(argv[5]), w);
    f = fopen(argv[6], "wb"); fwrite(raw, 1, n, f); fclose(f);
    printf("pb_bin: %u bytes (%u x %u x 2)\n", n, PB_OUT_W, out_h);
    return 0;
}
