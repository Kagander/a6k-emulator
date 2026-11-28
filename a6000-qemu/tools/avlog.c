/*
 * avlog — QEMU TCG plugin for the sony-a6000 machine (debug aid only, the
 * guest cannot see it).
 *   log=PC:REG     print the C string held in register REG when PC executes.
 *                  av-cam 3.21 printf: log=0x435ab89a:4 (buffer after
 *                  vsnprintf) and log=0x4390273c:13 (second printf variant,
 *                  buffer on the stack) turn on the full av-cam debug log.
 *   probes=FILE    lines "ADDR [label] [max]": log r0-r7, lr and the task
 *   words=N        also dump N words at r0 for probes
 * Output goes to the QEMU log: add "-d plugin -D FILE".
 */
#include <glib.h>
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <qemu-plugin.h>

QEMU_PLUGIN_EXPORT int qemu_plugin_version = QEMU_PLUGIN_VERSION;

typedef struct { uint64_t pc; int reg; int hits; int max; char label[64]; int kind; } Probe;
static GHashTable *probes;
static int nwords;
typedef struct { struct qemu_plugin_register *r[16]; } VcpuRegs;
static VcpuRegs vregs[8];

static uint32_t rd_reg(int cpu, int n)
{
    GByteArray *b = g_byte_array_new();
    uint32_t v = 0;
    if (vregs[cpu].r[n] && qemu_plugin_read_register(vregs[cpu].r[n], b) >= 4) {
        memcpy(&v, b->data, 4);
    }
    g_byte_array_free(b, TRUE);
    return v;
}

static uint32_t rd32(uint32_t va)
{
    GByteArray *b = g_byte_array_new();
    uint32_t v = 0;
    if (qemu_plugin_read_memory_vaddr(va, b, 4)) {
        memcpy(&v, b->data, 4);
    }
    g_byte_array_free(b, TRUE);
    return v;
}

static void rdstr(uint32_t va, char *out, int n)
{
    out[0] = 0;
    for (int off = 0; off < n - 1; off += 16) {
        GByteArray *b = g_byte_array_new();
        int k = MIN(16, n - 1 - off);
        if (!qemu_plugin_read_memory_vaddr(va + off, b, k)) {
            g_byte_array_free(b, TRUE);
            out[off] = 0;
            return;
        }
        memcpy(out + off, b->data, k);
        out[off + k] = 0;
        g_byte_array_free(b, TRUE);
        if (memchr(out + off, 0, k)) {
            return;
        }
    }
}

static void comm_of(int cpu, char *comm)
{
    uint32_t sp = rd_reg(cpu, 13);
    comm[0] = 0;
    if (sp >= 0x40000000u) {
        uint32_t task = rd32((sp & ~0x1fffu) + 12);
        if (task) {
            rdstr(task + 0x1e8, comm, 17);
        }
    }
}

static void hit(unsigned int cpu, void *udata)
{
    Probe *p = udata;
    if (p->max && p->hits >= p->max) {
        return;
    }
    p->hits++;
    char comm[20];
    comm_of(cpu, comm);
    GString *g = g_string_new(NULL);
    gint64 t = g_get_monotonic_time() / 1000;
    if (p->kind == 1) {
        char s[400];
        rdstr(rd_reg(cpu, p->reg), s, sizeof(s));
        size_t l = strlen(s);
        while (l && (s[l - 1] == '\n' || s[l - 1] == '\r')) {
            s[--l] = 0;
        }
        g_string_printf(g, "AVL %" PRId64 " [%s] %s\n", t, comm, s);
    } else {
        uint32_t r0 = rd_reg(cpu, 0);
        g_string_printf(g, "AVP %" PRId64 " cpu%u %08" PRIx64 " %s r0=%08x r1=%08x r2=%08x r3=%08x r4=%08x r5=%08x r6=%08x r7=%08x lr=%08x [%s] n=%d",
                        t, cpu, p->pc, p->label, r0, rd_reg(cpu, 1), rd_reg(cpu, 2),
                        rd_reg(cpu, 3), rd_reg(cpu, 4), rd_reg(cpu, 5), rd_reg(cpu, 6), rd_reg(cpu, 7),
                        rd_reg(cpu, 14), comm, p->hits);
        if (nwords && r0 >= 0x1000) {
            g_string_append(g, " w=");
            for (int k = 0; k < nwords; k++) {
                g_string_append_printf(g, "%08x ", rd32(r0 + 4 * k));
            }
        }
        g_string_append_c(g, '\n');
    }
    qemu_plugin_outs(g->str);
    g_string_free(g, TRUE);
}

static void tb_trans(qemu_plugin_id_t id, struct qemu_plugin_tb *tb)
{
    size_t n = qemu_plugin_tb_n_insns(tb);
    for (size_t i = 0; i < n; i++) {
        struct qemu_plugin_insn *in = qemu_plugin_tb_get_insn(tb, i);
        uint64_t pc = qemu_plugin_insn_vaddr(in);
        Probe *p = g_hash_table_lookup(probes, &pc);
        if (p) {
            qemu_plugin_register_vcpu_insn_exec_cb(in, hit, QEMU_PLUGIN_CB_R_REGS, p);
        }
    }
}

static void vcpu_init(qemu_plugin_id_t id, unsigned int cpu)
{
    g_autoptr(GArray) regs = qemu_plugin_get_registers();
    for (guint i = 0; i < regs->len && cpu < 8; i++) {
        qemu_plugin_reg_descriptor *rd = &g_array_index(regs, qemu_plugin_reg_descriptor, i);
        for (int k = 0; k < 16; k++) {
            char nm[8];
            snprintf(nm, sizeof(nm), "r%d", k);
            if ((k < 13 && !strcmp(rd->name, nm)) ||
                (k == 13 && !strcmp(rd->name, "sp")) ||
                (k == 14 && !strcmp(rd->name, "lr")) ||
                (k == 15 && !strcmp(rd->name, "pc"))) {
                vregs[cpu].r[k] = rd->handle;
            }
        }
    }
}

static void add(uint64_t pc, int kind, int reg, int max, const char *label)
{
    Probe *p = g_new0(Probe, 1);
    p->pc = pc & ~1ull;
    p->kind = kind;
    p->reg = reg;
    p->max = max;
    g_strlcpy(p->label, label ? label : "", sizeof(p->label));
    g_hash_table_insert(probes, &p->pc, p);
}

QEMU_PLUGIN_EXPORT int qemu_plugin_install(qemu_plugin_id_t id, const qemu_info_t *info,
                                           int argc, char **argv)
{
    probes = g_hash_table_new(g_int64_hash, g_int64_equal);
    for (int i = 0; i < argc; i++) {
        char *a = argv[i];
        if (g_str_has_prefix(a, "log=")) {
            char *c = strchr(a + 4, ':');
            add(strtoull(a + 4, NULL, 0), 1, c ? atoi(c + 1) : 0, 0, "log");
        } else if (g_str_has_prefix(a, "words=")) {
            nwords = atoi(a + 6);
        } else if (g_str_has_prefix(a, "probes=")) {
            g_autofree char *txt = NULL;
            if (!g_file_get_contents(a + 7, &txt, NULL, NULL)) {
                return -1;
            }
            g_auto(GStrv) lines = g_strsplit(txt, "\n", -1);
            for (int k = 0; lines[k]; k++) {
                g_auto(GStrv) f = g_strsplit_set(g_strstrip(lines[k]), " \t", 3);
                if (!f[0] || !f[0][0] || f[0][0] == '#') {
                    continue;
                }
                int max = 20;
                if (f[1] && f[2]) {
                    max = atoi(f[2]);
                }
                add(strtoull(f[0], NULL, 16), 0, 0, max, f[1]);
            }
        }
    }
    qemu_plugin_register_vcpu_init_cb(id, vcpu_init);
    qemu_plugin_register_vcpu_tb_trans_cb(id, tb_trans);
    return 0;
}
