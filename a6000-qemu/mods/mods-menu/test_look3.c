/* Host test for the Look presets of mods_menu3.c.
 *   xcrun clang -I. -o /tmp/test_look3 test_look3.c && /tmp/test_look3 > /tmp/test_look3.txt
 * Prints the C results; test_look3.py compares them with upstream's Python
 * (make_hwmatrix.py semantics and film_sims/classic_chrome/make_data.py). */
#define MM_HOST_TEST 1
#define LK_STATIC
#define LK_PRESET_STATIC
#include "mods_menu3.c"
#include <stdio.h>
static const uint32_t stock_g[96] = {
#include "test_stock_gamma.inc"
};
int main(void) {
    int st[9] = {1292,-180,-88,-44,1340,-272,-24,-108,1156};   /* real ILCE-6000 stock, docs 3.2 */
    uint32_t s[9], o[9];
    for (int i = 0; i < 9; i++) s[i] = (uint32_t)st[i] & 0xffff;
    for (int v = 0; v < LV_N; v++) {
        const struct lk_preset *p = &lk_presets[v];
        printf("preset %d gamma=%d tone=%d mtx=", v, !!p->gamma, !!p->tone);
        if (p->mtx && lk_matrix(p->mtx, p->fix_col, p->keep_sum, s, o))
            for (int i = 0; i < 9; i++) printf("%d%s", (int16_t)o[i], i < 8 ? "," : "");
        else printf("none");
        printf("\n");
    }
    uint32_t g[96];
    lk_tone(lk_chrome_tone, stock_g, g);
    printf("chrome_gamma=");
    for (int i = 0; i < 96; i++) printf("%u%s", g[i], i < 95 ? "," : "\n");
    return 0;
}
