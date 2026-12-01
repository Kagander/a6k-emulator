/* Host unit test for the LogC3 matrix step of mods_menu2.c.
 *   xcrun clang -I. -o /tmp/test_matrix test_matrix.c && /tmp/test_matrix
 * Expected values: a real ILCE-6000 stock matrix and the AWG3 matrix the upstream look kit
 * applied on that camera (docs/A6000_ISP_REGISTER_MAP.md section 3.2). */
#define MM_HOST_TEST 1
#define LK_STATIC
#include "mods_menu2.c"
#include <stdio.h>
int main(void) {
    /* real ILCE-6000 stock (Standard, daylight) and the AWG3 result applied on that camera,
     * docs/A6000_ISP_REGISTER_MAP.md 3.2 */
    int st[9] = {1292,-180,-88,-44,1340,-272,-24,-108,1156};
    int hw[9] = {801,239,-16,9,1037,-22,-4,106,922};
    uint32_t s[9], o[9] = {0}; int bad = 0, maxd = 0;
    for (int i = 0; i < 9; i++) s[i] = (uint32_t)st[i] & 0xffff;
    if (!lk_matrix(s, o)) { puts("FAIL returned 0"); return 1; }
    for (int i = 0; i < 9; i++) { int v = (int16_t)o[i], d = v - hw[i]; if (d < 0) d = -d; if (d > maxd) maxd = d; printf("%5d(%5d) ", v, hw[i]); if (i % 3 == 2) puts(""); }
    for (int r = 0; r < 3; r++) { int sum = 0; for (int c = 0; c < 3; c++) sum += (int16_t)o[r*3+c]; if (sum != 1024) bad = 1; }
    uint32_t z[9] = {0}, o2[9] = {7,7,7,7,7,7,7,7,7};
    int zr = lk_matrix(z, o2);
    printf("max |diff| vs camera = %d, rows sum 1024: %s, zero stock -> %d (out untouched: %s)\n", maxd, bad ? "NO" : "yes", zr, o2[0] == 7 ? "yes" : "no");
    return (maxd > 1 || bad || zr) ? 1 : 0;
}
