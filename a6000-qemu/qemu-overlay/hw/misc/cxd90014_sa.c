/*
 * CXD90014 SA DSP core, "null SA" model (register analysis: docs/reference/).
 *
 * Spec: docs/reference/RE_SA_DSP.md §5 (context: RE_LIVEVIEW_REQUEST.md §3-§4,
 * RE_SD_MEDIA_SERVICE.md §3.3 / §7.2).  Addresses below are av-cam.bin
 * VAs (load address 0x43541000).
 *
 * Four instances, one per core (av-cam accessors 43923E74..43924660):
 *   core 0  0xF34A0000  IRQ A/B/C = GIC 51 / 52 / 53  ID "ZMA0V1.0SA5_V1.0"
 *   core 1  0xF34B0000  IRQ A/B/C = GIC 54 / 55 / 56  ID "ZMA1V1.0SA5_V1.0"
 *   core 2  0xF34C0000  IRQ A/B/C = GIC 61 / 62 / 63  ID "SA0_V1.0SA5_V1.0"
 *   core 3  0xF35C0000  IRQ A/B/C = GIC 64 / 65 / 66  ID "SA1_V1.0SA5_V1.0"
 * Region size 0x1000 (hypothesis: the highest offset av-cam uses is +0x22C).
 * The clock/reset block 0xF3400000 stays on the catch-all register file and
 * does not gate this model (RE_SA_DSP §5.1, [?] which register gates).
 *
 * Registers (per core):
 *   +0x000         RW latch, bit0 = run enable (43923E74)
 *   +0x004         RW latch, bit0 = GO (43923EE0).  Writing bit0 = 1 while
 *                  +0x000 bit0 = 1 starts a "function" (below).  Bit0 reads
 *                  1 while running and 0 after completion (hypothesis: the
 *                  read site 43923EAC was not traced; 0 after completion is
 *                  the safe choice, RE_SA_DSP §5.2)
 *   +0x008 +0x00C  RW latches (+0x008 = 0x80000000 for DRAM programs,
 *   +0x01C +0x030  43923F18; +0x030 = program entry PA, 43924070)
 *   +0x084 +0x088  read 0 (only printed with the result, 439240A0/D4)
 *   +0x0F0..+0x0FF read-only 16-byte core ID, compared at task-44 init
 *                  (4391B334); 4 little-endian words of the ASCII string
 *   +0x100/140/200 source A/B/C status byte: read 0 (ISR 4391A4C4 copies it
 *                  into the event)
 *   +0x104/144/204 source A/B/C interrupt factor (byte).  Write = clear the
 *                  written bits (W1C): the ISR writes back the value it read,
 *                  the arm step 43925FB4 writes 0xFF.  The 0xFF must not read
 *                  back, or the 0x41 result carries int_fact 0xFF and ZIT
 *                  rejects it (RE_SA_DSP §5.2 pitfall)
 *   +0x108/148/208 source A/B/C factor enable mask (byte), RW latch.  Arming
 *                  writes 0xFF, the ISR writes 0 (43924214)
 *   +0x110..+0x11C, +0x150..+0x15C, +0x210..+0x21C
 *                  host->SA mailboxes A/B/C, RW latches (43924284)
 *   +0x120..+0x12C, +0x160..+0x16C, +0x220..+0x22C
 *                  SA->host mailboxes A/B/C: read 0 (copied into the 0x41
 *                  result by 43AC864E, only printed on error)
 *   anything else  RW latch + LOG_UNIMP
 * IRQ line X = (factor_X & mask_X & 0xFF) != 0, level (RE_SA_DSP §1.3).
 *
 * Start behaviour (HLE, AI_WORKFLOW §1.5: the SA program ISA is unknown):
 * a GO write logs the entry PA, +0x008 and the source-A host->SA mailbox
 * (trace event cxd_sa_start plus a LOG_UNIMP line, so later SA clients can
 * be identified), then arms a one-shot timer.  The completion cannot happen
 * inside the MMIO write: the ISR posts to SA manager task 44, which is the
 * task doing the write.  On expiry factor A |= 0x01 ("finished": int_fact 1,
 * SDF WrapSaCalcBase 436532D0, ZIT 4398EA3C) and GO bit0 clears.  +0x000 is
 * left as written (hypothesis, RE_SA_DSP §5.3 [?]).  Sources B and C are
 * wired but never raised.  The model never reads or writes guest RAM: every
 * result message is built by av-cam (4391D3BC).
 *
 * Open questions (RE_SA_DSP §7): real run time (the 100 us default is a
 * placeholder), semantics of +0x004 read-back, +0x008/+0x00C/+0x01C,
 * +0x084/+0x088 and the status bytes; which clients use sources B/C.
 */

#include "qemu/osdep.h"
#include "hw/sysbus.h"
#include "hw/irq.h"
#include "hw/qdev-properties.h"
#include "qapi/error.h"
#include "qemu/timer.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qemu/error-report.h"
#include "qemu/cutils.h"
#include "qemu/bswap.h"
#include "system/address-spaces.h"
#include "cxd90014_jpeg.h"
#include "qom/object.h"
#include "trace.h"

#define TYPE_CXD_SA "cxd90014-sa"
OBJECT_DECLARE_SIMPLE_TYPE(CxdSaState, CXD_SA)

#define SA_SIZE     0x1000
#define SA_NSRC     3               /* sources A, B, C */
#define SA_IDLEN    16

#define SA_RUN      0x000
#define SA_GO       0x004
#define SA_PROG     0x008
#define SA_ENTRY    0x030
#define SA_ID       0x0F0
#define SA_MBOX_A   0x110

/* per-source register block: A = +0x100, B = +0x140, C = +0x200 */
static const hwaddr sa_src_base[SA_NSRC] = { 0x100, 0x140, 0x200 };

struct CxdSaState {
    SysBusDevice parent_obj;
    MemoryRegion mr;
    QEMUTimer *done;
    qemu_irq irq[SA_NSRC];

    uint32_t r[SA_SIZE / 4];        /* latches */
    uint8_t factor[SA_NSRC];
    uint8_t mask[SA_NSRC];
    bool running;
    uint32_t starts;
    QEMUTimer *cmd_done;
    uint32_t cmd_pending;
    uint32_t cmd_op[SA_NSRC], cmd_desc[SA_NSRC];
    uint32_t cmds;
    uint8_t jq[2][64];              /* JPEG quantiser tables, zigzag */
    uint32_t tanz_w;                /* strip widths so far */
    char *still_source;

    /* properties */
    uint32_t index;
    uint64_t base;                  /* log only */
    char *core_id;
    uint32_t delay_us;
    uint8_t id[SA_IDLEN];
};

#define R(o) (s->r[(o) / 4])

static void sa_update(CxdSaState *s)
{
    for (int i = 0; i < SA_NSRC; i++) {
        qemu_set_irq(s->irq[i], (s->factor[i] & s->mask[i]) != 0);
    }
}

/* Classify a word offset: source index and register within it, or -1. */
static int sa_src_reg(hwaddr w, hwaddr *reg)
{
    for (int i = 0; i < SA_NSRC; i++) {
        if (w >= sa_src_base[i] && w < sa_src_base[i] + 0x30) {
            *reg = w - sa_src_base[i];
            return i;
        }
    }
    return -1;
}

static void sa_done(void *opaque)
{
    CxdSaState *s = opaque;

    s->running = false;
    R(SA_GO) &= ~1u;
    if (s->mask[0] && !(s->mask[0] & 0x01)) {
        /* A6000 still JPEG (SDF CCNR_ENCODE, ZMA0): the client arms only
         * factor bit 7 (mask 0x80), so "finished" alone raises no IRQ and
         * the encode waits forever.  hypothesis: the job reports through
         * the factor bits it armed. */
        s->factor[0] |= s->mask[0];
    } else {
        s->factor[0] |= 0x01;       /* source A: "finished" */
    }
    trace_cxd_sa_done(s->index, s->factor[0], s->mask[0]);
    sa_update(s);
}

static void sa_start(CxdSaState *s)
{
    s->starts++;
    trace_cxd_sa_start(s->index, s->starts, R(SA_ENTRY), R(SA_PROG),
                       R(SA_MBOX_A), R(SA_MBOX_A + 4), R(SA_MBOX_A + 8),
                       R(SA_MBOX_A + 12));
    qemu_log_mask(LOG_UNIMP, "cxd90014-sa%u: start #%u entry 0x%08x "
                  "+0x008 0x%08x mbox %08x %08x %08x %08x (null SA: "
                  "completes with factor A 0x01, no data)\n",
                  s->index, s->starts, R(SA_ENTRY), R(SA_PROG),
                  R(SA_MBOX_A), R(SA_MBOX_A + 4), R(SA_MBOX_A + 8),
                  R(SA_MBOX_A + 12));
    s->running = true;
    timer_mod(s->done, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
              (int64_t)s->delay_us * SCALE_US);
}

/*
 * ZIMA still JPEG codec, high level (cores 0 / 1 = "ZMA0" / "ZMA1").
 *
 * +0x00C = "send": bit 0 = a command for the running program is in the
 * source-A host->SA mailbox (+0x110), bit 16 = one is in the source-B
 * mailbox (+0x150), bit 1 = one is in the source-C mailbox (+0x210).
 * Mailbox word 0 = uid << 24 | operation << 8, word 1 = descriptor PA.
 * The answer is factor bit 0 of the same source; the send bit clears.
 * av-cam's DGI JPEG layer (tsk_jpeg, "src/dgi_jpeg_*.c") sends:
 *   0x11  decode a picture for Playback
 *   0x13  fill a YC surface (thumbnail letterbox bars)
 *   0x16  encode one picture (screennail 1616x1080, thumbnail 160x120)
 *   0x18  "tanz ready": start of a strip ("tanzaku") encode
 *   0x19  "tanz encode": one vertical strip of the 24M still; 125 strips,
 *         alternating between sources A and B
 *   0x1A  "tanz sort" (source C): merge the strips into the final scan
 * Descriptor (0x16 / 0x18 / 0x19), little endian:
 *   +0x04  bits 0-6 = byte offset of the scan data in its first 0x80 block
 *   +0x18  width in MCUs, +0x1C height, +0x20 width in pixels
 *   +0x44  scan data bus address (0x80 aligned), +0x48 space left
 *   +0x54  (0x19) per-strip row table, +0x5C report bus address
 *   +0x80 / +0xC0  quantiser tables, zigzag order, as big-endian words
 *   +0x110 extent count, +0x120.. extents {length | 1, bus address}
 * Sort descriptor: +0x00 strips, +0x04 MCU rows, +0x08 / +0x0C lists of
 * the strip scan / row-table addresses, +0x10 output address (just behind
 * the header av-cam wrote: DQT, DHT, SOF0, SOS), +0x14 space, +0x24
 * report address.  Bus address + 0x80000000 = PA.
 * Report: { 0, status, code length }; av-cam accepts status 1 or 2
 * (dgis_jpeg_tanz_sort_check_zima_rpt 4393B0D2, field +4).
 *
 * Model: no picture data exists in the guest (the develop / resize chain
 * moves none), so the pictures are rendered from still-source: a binary
 * PGM / PPM file (P5 / P6, 8 bit), cropped to the frame's 3:2, or colour
 * bars when the property is empty.  0x16 writes a real scan; the strips
 * only report a length and 0x1A writes the whole scan of the picture
 * described by the header in the output buffer.  hypothesis: the strip
 * lengths (only their sum against +0x48 seems to matter), the fill report
 * and that EOI belongs to the codec's output.
 */
static const uint32_t sa_send_bit[SA_NSRC] = {
    0x00000001, 0x00010000, 0x00000002
};

#define SA_BUS(a)   ((hwaddr)(a) | 0x80000000u)

typedef struct { unsigned w, h, ch; uint8_t *px; } SaPic;

/* binary PGM / PPM, maxval 255 */
static bool sa_load_pnm(const char *path, SaPic *p)
{
    g_autofree char *buf = NULL;
    gsize len, pos = 2;
    unsigned v[3];

    if (!g_file_get_contents(path, &buf, &len, NULL) || len < 8 ||
        buf[0] != 'P' || (buf[1] != '5' && buf[1] != '6')) {
        return false;
    }
    for (int i = 0; i < 3; i++) {
        while (pos < len && (g_ascii_isspace(buf[pos]) || buf[pos] == '#')) {
            if (buf[pos] == '#') {
                while (pos < len && buf[pos] != '\n') {
                    pos++;
                }
            } else {
                pos++;
            }
        }
        v[i] = 0;
        while (pos < len && g_ascii_isdigit(buf[pos])) {
            v[i] = v[i] * 10 + (buf[pos++] - '0');
        }
    }
    pos++;                              /* single whitespace */
    p->ch = buf[1] == '6' ? 3 : 1;
    if (!v[0] || !v[1] || v[0] > 16384 || v[1] > 16384 || v[2] != 255 ||
        pos + (gsize)v[0] * v[1] * p->ch > len) {
        return false;
    }
    p->w = v[0];
    p->h = v[1];
    p->px = g_memdup2(buf + pos, (gsize)v[0] * v[1] * p->ch);
    return true;
}

/* 75 % colour bars over a grey ramp */
static void sa_test_pic(SaPic *p)
{
    static const uint8_t bar[8][3] = {
        { 191, 191, 191 }, { 191, 191, 0 }, { 0, 191, 191 }, { 0, 191, 0 },
        { 191, 0, 191 }, { 191, 0, 0 }, { 0, 0, 191 }, { 16, 16, 16 }
    };

    p->w = 768;
    p->h = 512;
    p->ch = 3;
    p->px = g_malloc(p->w * p->h * 3);
    for (unsigned y = 0; y < p->h; y++) {
        for (unsigned x = 0; x < p->w; x++) {
            uint8_t *o = p->px + (y * p->w + x) * 3;
            if (y < p->h * 3 / 4) {
                memcpy(o, bar[x * 8 / p->w], 3);
            } else {
                o[0] = o[1] = o[2] = x * 255 / (p->w - 1);
            }
        }
    }
}

/* Render the still source into a w x h 4:2:2 frame: the centre crop of the
 * source with the frame's 3:2 aspect, bilinear, between two black bars of
 * `bar` lines (the thumbnail's letterbox). */
static void sa_render(CxdSaState *s, unsigned w, unsigned h, unsigned bar,
                      uint8_t *yp, uint8_t *cb, uint8_t *cr)
{
    SaPic p = { 0 };
    const char *path;
    unsigned ch = h - 2 * bar, cw, chh, x0, y0;
    g_autofree uint8_t *row = g_malloc(w * 3);

    if (!s->still_source || !strstart(s->still_source, "file:", &path) ||
        !sa_load_pnm(path, &p)) {
        sa_test_pic(&p);
    }
    /* crop to w : ch */
    cw = p.w;
    chh = (uint64_t)p.w * ch / w;
    if (chh > p.h) {
        chh = p.h;
        cw = (uint64_t)p.h * w / ch;
    }
    x0 = (p.w - cw) / 2;
    y0 = (p.h - chh) / 2;

    memset(yp, 16, (size_t)w * h);
    memset(cb, 128, (size_t)(w / 2) * h);
    memset(cr, 128, (size_t)(w / 2) * h);
    for (unsigned y = 0; y < ch; y++) {
        uint32_t fy = (uint64_t)y * (chh - 1) * 256 / (ch > 1 ? ch - 1 : 1);
        unsigned sy = y0 + (fy >> 8), sy1 = MIN(sy + 1, p.h - 1);
        unsigned wy = fy & 255;
        uint8_t *oy = yp + (size_t)(y + bar) * w;
        uint8_t *ocb = cb + (size_t)(y + bar) * (w / 2);
        uint8_t *ocr = cr + (size_t)(y + bar) * (w / 2);

        for (unsigned x = 0; x < w; x++) {
            uint32_t fx = (uint64_t)x * (cw - 1) * 256 / (w - 1);
            unsigned sx = x0 + (fx >> 8), sx1 = MIN(sx + 1, p.w - 1);
            unsigned wx = fx & 255;
            const uint8_t *a = p.px + ((size_t)sy * p.w + sx) * p.ch;
            const uint8_t *b = p.px + ((size_t)sy * p.w + sx1) * p.ch;
            const uint8_t *c = p.px + ((size_t)sy1 * p.w + sx) * p.ch;
            const uint8_t *d = p.px + ((size_t)sy1 * p.w + sx1) * p.ch;

            for (unsigned k = 0; k < 3; k++) {
                unsigned kk = p.ch == 3 ? k : 0;
                unsigned t = (a[kk] * (256 - wx) + b[kk] * wx) * (256 - wy) +
                             (c[kk] * (256 - wx) + d[kk] * wx) * wy;
                row[x * 3 + k] = t >> 16;
            }
        }
        for (unsigned x = 0; x < w; x += 2) {
            const uint8_t *r = row + x * 3;
            int rr = r[0] + r[3], gg = r[1] + r[4], bb = r[2] + r[5];

            oy[x] = (77 * r[0] + 150 * r[1] + 29 * r[2] + 128) >> 8;
            oy[x + 1] = (77 * r[3] + 150 * r[4] + 29 * r[5] + 128) >> 8;
            ocb[x / 2] = 128 + ((-43 * rr - 85 * gg + 128 * bb) >> 9);
            ocr[x / 2] = 128 + ((128 * rr - 107 * gg - 21 * bb) >> 9);
        }
    }
    g_free(p.px);
}

static void sa_report(uint32_t bus, uint32_t len)
{
    uint8_t rpt[12];

    if (!bus) {
        return;
    }
    stl_le_p(rpt + 0, 0);
    stl_le_p(rpt + 4, 1);
    stl_le_p(rpt + 8, len);
    address_space_write(&address_space_memory, SA_BUS(bus),
                        MEMTXATTRS_UNSPECIFIED, rpt, sizeof(rpt));
}

/* quantiser tables of a descriptor: zigzag order, big-endian words */
static void sa_desc_qtables(CxdSaState *s, const uint8_t *d)
{
    for (int t = 0; t < 2; t++) {
        for (int i = 0; i < 64; i++) {
            s->jq[t][i] = d[0x80 + 0x40 * t + (i & ~3) + 3 - (i & 3)];
        }
    }
}

/* Encode a w x h picture and write its scan to bus address `out`;
 * returns the length, 0 if it does not fit into `space`. */
/*
 * The picture source does not change while the machine runs, so a scan is
 * kept per (size, bars, quantiser tables).  Encoding 24 megapixels takes
 * seconds of host time with the guest stopped; in continuous shooting the
 * firmware saw the clock jump by that much for every frame and the fourth
 * frame of a burst never got its read-out.
 */
typedef struct SaScan {
    CxdSaState *s;
    unsigned w, h, bar;
    uint8_t jq[2][64];
    GByteArray *ecs;
} SaScan;

static uint32_t sa_encode(CxdSaState *s, unsigned w, unsigned h,
                          unsigned bar, uint32_t out, uint32_t space)
{
    static SaScan cache[4];
    static unsigned next;
    SaScan *c = NULL;
    uint32_t len;

    if (!w || !h || (w & 15) || (h & 7) || w > 8192 || h > 8192 ||
        2 * bar >= h) {
        return 0;
    }
    for (unsigned i = 0; i < ARRAY_SIZE(cache); i++) {
        if (cache[i].ecs && cache[i].s == s && cache[i].w == w &&
            cache[i].h == h && cache[i].bar == bar &&
            !memcmp(cache[i].jq, s->jq, sizeof(cache[i].jq))) {
            c = &cache[i];
        }
    }
    if (!c) {
        g_autofree uint8_t *y = g_malloc((size_t)w * h);
        g_autofree uint8_t *cb = g_malloc((size_t)(w / 2) * h);
        g_autofree uint8_t *cr = g_malloc((size_t)(w / 2) * h);

        c = &cache[next++ % ARRAY_SIZE(cache)];
        if (c->ecs) {
            g_byte_array_unref(c->ecs);
        }
        sa_render(s, w, h, bar, y, cb, cr);
        c->ecs = cxd90014_jpeg_encode_422(y, cb, cr, w, h, s->jq[0],
                                          s->jq[1]);
        c->s = s;
        c->w = w;
        c->h = h;
        c->bar = bar;
        memcpy(c->jq, s->jq, sizeof(c->jq));
    }
    len = c->ecs->len;
    if (len > space ||
        address_space_write(&address_space_memory, SA_BUS(out),
                            MEMTXATTRS_UNSPECIFIED, c->ecs->data,
                            len) != MEMTX_OK) {
        len = 0;
    }
    return len;
}

/* tanz sort: the picture is described by the header av-cam wrote in front
 * of the output address */
static uint32_t sa_sort(CxdSaState *s, const uint8_t *d)
{
    uint32_t out = ldl_le_p(d + 0x10), base = ldl_le_p(d + 0x30);
    uint32_t space = ldl_le_p(d + 0x14);
    unsigned w = s->tanz_w, h = ldl_le_p(d + 0x04) * 8;
    uint8_t hdr[0x400];
    uint32_t hl = out - base;

    if (hl >= 4 && hl <= sizeof(hdr) &&
        address_space_read(&address_space_memory, SA_BUS(base),
                           MEMTXATTRS_UNSPECIFIED, hdr, hl) == MEMTX_OK) {
        for (uint32_t i = 0; i + 4 <= hl && hdr[i] == 0xFF; ) {
            uint32_t sl = lduw_be_p(hdr + i + 2);

            if (i + 2 + sl > hl) {
                break;
            }
            if (hdr[i + 1] == 0xDB) {           /* DQT, 8 bit tables */
                for (uint32_t k = i + 4; k + 65 <= i + 2 + sl; k += 65) {
                    if (hdr[k] < 2) {
                        memcpy(s->jq[hdr[k]], hdr + k + 1, 64);
                    }
                }
            } else if (hdr[i + 1] == 0xC0 && sl >= 8) {
                h = lduw_be_p(hdr + i + 5);
                w = lduw_be_p(hdr + i + 7);
            }
            i += 2 + sl;
        }
    }
    return sa_encode(s, w, h, 0, out, space);
}

static void sa_jpeg_command(CxdSaState *s, uint32_t op, uint32_t desc)
{
    uint8_t d[0x180];
    uint32_t len;

    if (s->index > 1 ||
        address_space_read(&address_space_memory, desc,
                           MEMTXATTRS_UNSPECIFIED, d, sizeof(d)) != MEMTX_OK) {
        return;
    }
    switch ((op >> 8) & 0xFF) {
    case 0x11: {                        /* decode (Playback) */
        /* +0x18 width in MCUs, +0x1C height, +0x20 output pitch in pixels,
         * +0x34 / +0x38 scan data block and its length (the data starts
         * +0x04 & 0x7F bytes in, just behind SOS), +0x44
         * output: packed U Y V Y.  The picture is reduced by the smallest
         * power of two that fits the pitch (6000 wide into 3008 = 1/2).
         * hypothesis: the reduction rule and the byte order. */
        unsigned w = ldl_le_p(d + 0x18) * 16, h = ldl_le_p(d + 0x1C);
        unsigned pitch = ldl_le_p(d + 0x20) & 0xFFFF, scale = 1;
        uint32_t slen = ldl_le_p(d + 0x38) & 0x3FFFFFFF;
        uint32_t sofs = ldl_le_p(d + 0x04) & 0x7F;
        g_autofree uint8_t *scan = NULL, *out = NULL;
        size_t osz;
        bool ok = false;

        while (scale < 8 && w / scale > pitch) {
            scale *= 2;
        }
        osz = (size_t)pitch * 2 * (h / scale);
        if (w && h && w <= 8192 && h <= 8192 && pitch >= w / scale &&
            slen > sofs && slen <= (64u << 20)) {
            scan = g_malloc(slen);
            out = g_malloc0(osz);
            sa_desc_qtables(s, d);
            if (address_space_read(&address_space_memory,
                                   SA_BUS(ldl_le_p(d + 0x34)),
                                   MEMTXATTRS_UNSPECIFIED, scan,
                                   slen) == MEMTX_OK &&
                (ok = cxd90014_jpeg_decode_422(scan + sofs, slen - sofs, w,
                                               h, s->jq[0], s->jq[1], scale,
                                               out, pitch * 2))) {
                address_space_write(&address_space_memory,
                                    SA_BUS(ldl_le_p(d + 0x44)),
                                    MEMTXATTRS_UNSPECIFIED, out, osz);
            }
        }
        info_report("cxd90014-sa%u: JPEG decode %ux%u 1/%u, pitch %u, to "
                    "0x%08x%s", s->index, w, h, scale, pitch,
                    ldl_le_p(d + 0x44), ok ? "" : " FAILED");
        if (!ok && getenv("A6K_M2M_LOG")) {
            fprintf(stderr, "decode fail: slen %u sofs %u blk 0x%08x "
                    "d[0..0x60]:", slen, sofs, ldl_le_p(d + 0x34));
            for (int i = 0; i < 0x60; i += 4) {
                fprintf(stderr, " %08x", ldl_le_p(d + i));
            }
            fprintf(stderr, "\n");
        }
        sa_report(ldl_le_p(d + 0x5C), slen);
        break;
    }
    case 0x13:                          /* fill */
        sa_report(ldl_le_p(d + 0x5C), 0);
        break;
    case 0x16: {                        /* encode one picture */
        unsigned w = ldl_le_p(d + 0x20), h = ldl_le_p(d + 0x1C);
        /* a 4:3 frame (the thumbnail) letterboxes the 3:2 picture */
        unsigned bar = h * 3 > w * 2 ? (h * 3 - w * 2 + 5) / 6 : 0;
        uint32_t ofs = ldl_le_p(d + 0x04) & 0x7F;
        uint32_t space = ldl_le_p(d + 0x48);

        sa_desc_qtables(s, d);
        len = sa_encode(s, w, h, bar, ldl_le_p(d + 0x44) + ofs,
                        space > ofs ? space - ofs : 0);
        info_report("cxd90014-sa%u: JPEG %ux%u, %u bytes", s->index, w, h,
                    len);
        sa_report(ldl_le_p(d + 0x5C), len);
        break;
    }
    case 0x18:                          /* tanz ready */
        sa_desc_qtables(s, d);
        s->tanz_w = 0;
        sa_report(ldl_le_p(d + 0x5C), 0);
        break;
    case 0x19:                          /* tanz encode: one strip */
        s->tanz_w += ldl_le_p(d + 0x20);
        /* 24 bytes per MCU, in whole 0x80 blocks */
        len = ROUND_UP(ldl_le_p(d + 0x18) * (ldl_le_p(d + 0x1C) / 8) * 24,
                       0x80);
        sa_report(ldl_le_p(d + 0x5C), len);
        break;
    case 0x1A:                          /* tanz sort */
        len = sa_sort(s, d);
        info_report("cxd90014-sa%u: JPEG %u strips, %u bytes", s->index,
                    ldl_le_p(d + 0x00), len);
        sa_report(ldl_le_p(d + 0x24), len);
        break;
    default:
        qemu_log_mask(LOG_UNIMP, "cxd90014-sa%u: command 0x%08x desc 0x%08x "
                      "not modelled\n", s->index, op, desc);
        break;
    }
}

static void sa_command(CxdSaState *s, int src)
{
    hwaddr mb = sa_src_base[src] + 0x10;

    s->cmds++;
    s->cmd_pending |= 1u << src;
    s->cmd_op[src] = R(mb);
    s->cmd_desc[src] = R(mb + 4);
    trace_cxd_sa_command(s->index, s->cmds, 'A' + src, R(mb), R(mb + 4));
    if (!timer_pending(s->cmd_done)) {
        timer_mod(s->cmd_done, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
                  (int64_t)s->delay_us * SCALE_US);
    }
}

static void sa_cmd_done(void *opaque)
{
    CxdSaState *s = opaque;

    for (int src = 0; src < SA_NSRC; src++) {
        if (!(s->cmd_pending & (1u << src))) {
            continue;
        }
        s->cmd_pending &= ~(1u << src);
        R(0x00C) &= ~sa_send_bit[src];
        sa_jpeg_command(s, s->cmd_op[src], s->cmd_desc[src]);
        s->factor[src] |= 0x01;
    }
    sa_update(s);
}

static uint32_t sa_read_word(CxdSaState *s, hwaddr w)
{
    hwaddr reg;
    int src;

    switch (w) {
    case SA_RUN:
    case SA_GO:
    case SA_PROG:
    case 0x00C:
    case 0x01C:
    case SA_ENTRY:
        return R(w);
    case 0x084:
    case 0x088:
        return 0;
    case SA_ID ... SA_ID + 0xC:
        return ldl_le_p(&s->id[w - SA_ID]);
    }
    src = sa_src_reg(w, &reg);
    if (src >= 0) {
        switch (reg) {
        case 0x00:                  /* status byte */
            return 0;
        case 0x04:
            return s->factor[src];
        case 0x08:
            return s->mask[src];
        case 0x10 ... 0x1C:         /* host->SA mailbox */
            return R(w);
        case 0x20 ... 0x2C:         /* SA->host mailbox */
            return 0;
        }
    }
    qemu_log_mask(LOG_UNIMP, "cxd90014-sa%u: rd 0x%08" HWADDR_PRIx
                  " -> 0x%x\n", s->index, s->base + w, R(w));
    return R(w);
}

static void sa_write_word(CxdSaState *s, hwaddr w, uint32_t v, uint32_t m)
{
    hwaddr reg;
    int src;

    switch (w) {
    case SA_GO:
        R(w) = (R(w) & ~m) | (v & m);
        if ((m & 1) && (v & 1) && !s->running) {
            if (R(SA_RUN) & 1) {
                sa_start(s);
            } else {
                qemu_log_mask(LOG_UNIMP, "cxd90014-sa%u: GO while +0x000 "
                              "bit0 = 0 (ignored)\n", s->index);
            }
        }
        return;
    case 0x00C:
        R(w) = (R(w) & ~m) | (v & m);
        for (int i = 0; i < SA_NSRC; i++) {
            if ((m & v & sa_send_bit[i]) && !(s->cmd_pending & (1u << i))) {
                sa_command(s, i);
            }
        }
        return;
    case SA_RUN:
    case SA_PROG:
    case 0x01C:
    case SA_ENTRY:
        R(w) = (R(w) & ~m) | (v & m);
        return;
    }
    src = sa_src_reg(w, &reg);
    if (src >= 0) {
        switch (reg) {
        case 0x04:                  /* factor: W1C of the low byte */
            s->factor[src] &= ~(v & m & 0xFF);
            sa_update(s);
            return;
        case 0x08:
            s->mask[src] = (s->mask[src] & ~(m & 0xFF)) | (v & m & 0xFF);
            sa_update(s);
            return;
        case 0x10 ... 0x1C:
            R(w) = (R(w) & ~m) | (v & m);
            return;
        }
    }
    qemu_log_mask(LOG_UNIMP, "cxd90014-sa%u: wr 0x%08" HWADDR_PRIx
                  " = 0x%x (mask 0x%x)\n", s->index, s->base + w, v, m);
    R(w) = (R(w) & ~m) | (v & m);
}

static uint64_t sa_read(void *opaque, hwaddr off, unsigned size)
{
    CxdSaState *s = opaque;
    unsigned sh = (off & 3) * 8;
    uint32_t v = sa_read_word(s, off & ~3);

    trace_cxd_sa_reg(s->index, 0, (uint32_t)off, v);
    return size == 4 ? v : (v >> sh) & ((1u << (size * 8)) - 1);
}

static void sa_write(void *opaque, hwaddr off, uint64_t v, unsigned size)
{
    CxdSaState *s = opaque;
    unsigned sh = (off & 3) * 8;
    uint32_t m = size == 4 ? 0xFFFFFFFFu : ((1u << (size * 8)) - 1) << sh;

    trace_cxd_sa_reg(s->index, 1, (uint32_t)off, (uint32_t)v);
    sa_write_word(s, off & ~3, (uint32_t)v << sh, m);
}

static const MemoryRegionOps sa_ops = {
    .read = sa_read, .write = sa_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 4 },
    .impl = { .min_access_size = 1, .max_access_size = 4 },
};

static void sa_reset(DeviceState *dev)
{
    CxdSaState *s = CXD_SA(dev);

    timer_del(s->done);
    timer_del(s->cmd_done);
    s->cmd_pending = 0;
    memset(s->r, 0, sizeof(s->r));
    memset(s->factor, 0, sizeof(s->factor));
    memset(s->mask, 0, sizeof(s->mask));
    s->running = false;
    sa_update(s);
}

static void sa_realize(DeviceState *dev, Error **errp)
{
    CxdSaState *s = CXD_SA(dev);

    if (!s->core_id || strlen(s->core_id) != SA_IDLEN) {
        error_setg(errp, "cxd90014-sa: core-id must be %d characters",
                   SA_IDLEN);
        return;
    }
    memcpy(s->id, s->core_id, SA_IDLEN);
}

static void sa_init(Object *obj)
{
    CxdSaState *s = CXD_SA(obj);

    memory_region_init_io(&s->mr, obj, &sa_ops, s, "cxd90014-sa", SA_SIZE);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->mr);
    for (int i = 0; i < SA_NSRC; i++) {
        sysbus_init_irq(SYS_BUS_DEVICE(obj), &s->irq[i]);
    }
    s->done = timer_new_ns(QEMU_CLOCK_VIRTUAL, sa_done, s);
    s->cmd_done = timer_new_ns(QEMU_CLOCK_VIRTUAL, sa_cmd_done, s);
}

static const Property sa_props[] = {
    DEFINE_PROP_UINT32("index", CxdSaState, index, 0),
    DEFINE_PROP_UINT64("base", CxdSaState, base, 0),    /* log only */
    DEFINE_PROP_STRING("core-id", CxdSaState, core_id),
    /* hypothesis: real SA run time unknown (RE_SA_DSP §7 q1) */
    DEFINE_PROP_UINT32("delay-us", CxdSaState, delay_us, 100),
    /* picture for the still JPEG codec: file:PATH (PGM / PPM), or empty */
    DEFINE_PROP_STRING("still-source", CxdSaState, still_source),
};

static void sa_class_init(ObjectClass *klass, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->realize = sa_realize;
    device_class_set_legacy_reset(dc, sa_reset);
    device_class_set_props(dc, sa_props);
}

static const TypeInfo sa_info = {
    .name = TYPE_CXD_SA,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(CxdSaState),
    .instance_init = sa_init,
    .class_init = sa_class_init,
};

static void sa_register(void)
{
    type_register_static(&sa_info);
}
type_init(sa_register)
