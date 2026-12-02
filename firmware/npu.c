// NPU firmware, C port of tb/npu_driver.py (SRAM weight-buffer path).
// See npu.h for the API and how it is tested.
#include "npu.h"

static uint32_t fw_writes;                  // writes issued, compared with WRCNT (npu_layer_run_safe)

#ifdef NPU_HOST
static npu_wr_fn host_wr;
static npu_rd_fn host_rd;
void npu_host_bind(npu_wr_fn wr, npu_rd_fn rd) { host_wr = wr; host_rd = rd; }
static inline void     wr(uint32_t off, uint32_t v) { fw_writes++; host_wr(off, v); }
static inline uint32_t rd(uint32_t off)             { return host_rd(off); }
#else
static inline void wr(uint32_t off, uint32_t v) {
    fw_writes++;
    *(volatile uint32_t *)(NPU_BASE + off) = v;
}
static inline uint32_t rd(uint32_t off) {
    return *(volatile uint32_t *)(NPU_BASE + off);
}
#endif

int  npu_present(void)      { return rd(NPU_ID) == NPU_ID_VALUE; }
void npu_clear_errors(void) { wr(NPU_CTRL, 1); }

// Radiation can leave a flag stuck; never spin forever (docs/radiation.md).
static uint32_t fw_timeout;

static void wait_status(uint32_t mask, uint32_t want) {
    for (int i = 0; i < NPU_POLL_MAX; i++)
        if ((rd(NPU_STATUS) & mask) == want) return;
    fw_timeout = NPU_FW_TIMEOUT;
}

static void wait_idle(void) { wait_status(NPU_BUSY, 0); }

// Copy one 16-input slice of a vector into A_VEC0..3 and push it into acc row `row`.
static void push(const int8_t *a, int n_valid, int row, int first) {
    for (int i = 0; i < 4; i++) {
        uint32_t w = 0;
        for (int j = 0; j < 4; j++) {
            int idx = 4 * i + j;
            uint8_t v = idx < n_valid ? (uint8_t)a[idx] : 0;   // zero-pad the last tile
            w |= (uint32_t)v << (8 * j);
        }
        wr(NPU_A_VEC + 4 * i, w);
    }
    wr(NPU_PUSH, (uint32_t)(row & 0xF) | ((uint32_t)(first != 0) << 4));
}

static void configure(int16_t m, uint8_t sh, int relu, const int64_t *bias, int n0, int n_out) {
    wr(NPU_PP_CFG, (uint16_t)m | ((uint32_t)(sh & 0x3F) << 16) | ((uint32_t)(relu != 0) << 24));
    for (int n = 0; n < NPU_N; n++) {
        uint64_t b = n0 + n < n_out ? (uint64_t)bias[n0 + n] : 0;
        wr(NPU_BIAS + 8 * n,     (uint32_t)b);
        wr(NPU_BIAS + 8 * n + 4, (uint32_t)(b >> 32) & 0xFFFF);
    }
}

int npu_layer_tiles(const npu_layer_t *L) {
    return ((L->n_in + NPU_N - 1) / NPU_N) * ((L->n_out + NPU_N - 1) / NPU_N);
}

int npu_layer_store(npu_layer_t *L, int slot0) {
    int n = npu_layer_tiles(L);
    if (slot0 < 0 || slot0 + n > NPU_WMEM_TILES) { L->slot = -1; return -1; }
    for (int i = 0; i < n * NPU_N; i++)
        wr(NPU_WMEM + 4 * (NPU_N * slot0 + i), L->rows[i]);
    L->slot = (int8_t)slot0;
    return slot0 + n;
}

static uint32_t fw_ovf;                    // OVF seen before a CTRL clear in the READ loop
static uint16_t fw_rereads;                // rows READ again (RES_ERR), for npu_log_t

// Bits that make the whole layer suspect: no point re-reading a row.
#define NPU_RERUN_BITS (NPU_W_ERR | NPU_BIAS_ERR | NPU_WMEM_ERR | NPU_ACC_ERR | NPU_BUS_ERR | NPU_ARR_ERR)

// READ one accumulator row and copy out its results. A word that fails its
// parity (or the two postproc copies disagreeing) sets RES_ERR: if that is the
// only real problem, clear it and READ the row again (non-destructive).
static void read_row(int v, int n0, int keep, int n_out, int8_t *q_out, int32_t *wide_out) {
    for (int tries = 0; ; tries++) {
        wr(NPU_READ, (uint32_t)v);
        wait_status(NPU_READY, NPU_READY);
        if (wide_out)
            for (int n = 0; n < keep; n++)
                wide_out[v * n_out + n0 + n] = (int32_t)rd(NPU_WIDE + 4 * n);
        if (q_out)
            for (int i = 0; i < 4 && 4 * i < keep; i++) {
                uint32_t w = rd(NPU_Q + 4 * i);
                for (int j = 0; j < 4 && 4 * i + j < keep; j++)
                    q_out[v * n_out + n0 + 4 * i + j] = (int8_t)(w >> (8 * j));
            }
        uint32_t st = rd(NPU_STATUS);
        if (!(st & NPU_RES_ERR) || (st & NPU_RERUN_BITS) || fw_timeout || tries == NPU_REREAD_MAX)
            return;
        fw_ovf |= st & NPU_OVF;            // CTRL clears OVF too: keep it
        npu_clear_errors();                // also drops repaired TMR bits (CFG/TAG): fine
        fw_rereads++;
    }
}

uint32_t npu_layer_run(const npu_layer_t *L, const int8_t *x, int n_vec,
                       int8_t *q_out, int32_t *wide_out) {
    fw_timeout = 0;
    fw_ovf = 0;
    const int n_in = L->n_in, n_out = L->n_out;
    const int n_tiles = (n_in + NPU_N - 1) / NPU_N;
    for (int n0 = 0; n0 < n_out; n0 += NPU_N) {
        const int g = n0 / NPU_N;
        const uint32_t *grp = L->rows + g * n_tiles * NPU_N;
        for (int c0 = 0; c0 < n_tiles; c0 += NPU_WMEM_TILES) {
            int nc = n_tiles - c0 < NPU_WMEM_TILES ? n_tiles - c0 : NPU_WMEM_TILES;
            int base = L->slot >= 0 ? L->slot + g * n_tiles : 0;
            // streamed: stage up to 16 tiles in the SRAM buffer (resident: already there)
            if (L->slot < 0)
                for (int i = 0; i < nc * NPU_N; i++)
                    wr(NPU_WMEM + 4 * i, grp[c0 * NPU_N + i]);
            // stream each tile into the array, then push every vector through it.
            // The bus itself stalls W_TILE / PUSH until it is safe: no polling.
            for (int s = 0; s < nc; s++) {
                int t = c0 + s, k0 = NPU_N * t;
                wr(NPU_W_TILE, (uint32_t)(base + s));
                for (int v = 0; v < n_vec; v++)
                    push(x + v * n_in + k0, n_in - k0, v, t == 0);
            }
        }
        wait_idle();
        configure(L->m, L->sh, L->relu, L->bias, n0, n_out);
        int keep = n_out - n0 < NPU_N ? n_out - n0 : NPU_N;
        for (int v = 0; v < n_vec; v++)
            read_row(v, n0, keep, n_out, q_out, wide_out);
    }
    return rd(NPU_STATUS) | fw_ovf | fw_timeout;
}

uint32_t npu_dense(const int8_t *x, int n_vec, int n_in,
                   const uint32_t *rows, int n_out,
                   int16_t m, uint8_t sh, const int64_t *bias, int relu,
                   int8_t *q_out, int32_t *wide_out) {
    npu_layer_t L = { n_in, n_out, rows, bias, m, sh, (uint8_t)(relu != 0), -1 };
    return npu_layer_run(&L, x, n_vec, q_out, wide_out);
}

// ---------------------------------------------------------------- errors
uint32_t npu_error_action(uint32_t st) {
    uint32_t a = NPU_ACT_NONE;
    if (st & NPU_FW_TIMEOUT)                      a |= NPU_ACT_RESET;
    if (st & (NPU_CFG_ERR | NPU_TAG_ERR))         a |= NPU_ACT_CLEAR;
    if (st & NPU_RES_ERR)                         a |= NPU_ACT_CLEAR | NPU_ACT_REREAD;
    if (st & (NPU_W_ERR | NPU_BIAS_ERR | NPU_ACC_ERR | NPU_ARR_ERR))
                                                  a |= NPU_ACT_CLEAR | NPU_ACT_RERUN;
    if (st & (NPU_WMEM_ERR | NPU_BUS_ERR))        a |= NPU_ACT_CLEAR | NPU_ACT_RESEND | NPU_ACT_RERUN;
    if (st & NPU_FW_LOST)                         a |= NPU_ACT_CLEAR | NPU_ACT_RESEND | NPU_ACT_RERUN;
    if (st & NPU_FW_DUP)                          a |= NPU_ACT_CLEAR | NPU_ACT_RERUN;
    // ERR with no source bit (should not happen): treat as suspect results
    if ((st & NPU_ERR) && !(st & 0x1FF0u))        a |= NPU_ACT_CLEAR | NPU_ACT_RERUN;
    return a;
}

uint32_t npu_layer_run_safe(npu_layer_t *L, const int8_t *x, int n_vec,
                            int8_t *q_out, int32_t *wide_out, int max_tries, npu_log_t *log) {
    uint32_t st = 0;
    npu_clear_errors();                    // start clean: bits from earlier work are not ours
    for (int run = 0; run < max_tries; run++) {
        fw_rereads = 0;
        uint32_t cnt0 = rd(NPU_WRCNT), w0 = fw_writes;
        wr(NPU_CTRL, 4);                   // arm: any reset during the run clears STATUS.armed
        st = npu_layer_run(L, x, n_vec, q_out, wide_out);
        if (!(st & NPU_FW_TIMEOUT) && !(st & NPU_ARMED))
            st |= NPU_FW_LOST;             // the NPU was reset under us
        if (!(st & NPU_FW_TIMEOUT) && ((rd(NPU_WRCNT) - cnt0 - (fw_writes - w0)) & 0xFFFFu))
            st |= NPU_FW_DUP;              // a write ran twice (or the count was reset)
        st &= ~(uint32_t)NPU_ARMED;
        uint32_t a = npu_error_action(st);
        if (log) { log->seen |= st; log->runs++; log->rereads += fw_rereads; }
        if (a & NPU_ACT_RESET)
            return st;                     // hung: only a reset helps
        if (a & NPU_ACT_CLEAR)
            npu_clear_errors();
        // REREAD left over means npu_dense ran out of READ retries: re-run the layer
        if (!(a & (NPU_ACT_RERUN | NPU_ACT_RESEND | NPU_ACT_REREAD)))
            return st & NPU_OVF;           // good (repaired TMR bits are just cleared)
        if ((a & NPU_ACT_RESEND) && L->slot >= 0)
            npu_layer_store(L, L->slot);   // resident tiles: write them again
        // streamed layers re-send their tiles on every run anyway
    }
    return st ? st : NPU_ERR;              // gave up (st is never 0 here)
}

uint32_t npu_dense_safe(const int8_t *x, int n_vec, int n_in,
                        const uint32_t *rows, int n_out,
                        int16_t m, uint8_t sh, const int64_t *bias, int relu,
                        int8_t *q_out, int32_t *wide_out, int max_tries, npu_log_t *log) {
    npu_layer_t L = { n_in, n_out, rows, bias, m, sh, (uint8_t)(relu != 0), -1 };
    return npu_layer_run_safe(&L, x, n_vec, q_out, wide_out, max_tries, log);
}

// ---------------------------------------------------------------- whole MLP
uint32_t npu_mlp_classify(npu_layer_t *layers, int n_layers, const int8_t *x, int n_px,
                          uint8_t *pred, int8_t *scratch, int32_t *wide,
                          int max_tries, npu_log_t *log) {
    int hid = 0;                           // widest hidden layer: size of each ping-pong half
    for (int l = 0; l < n_layers - 1; l++)
        if (layers[l].n_out > hid) hid = layers[l].n_out;
    int8_t *buf[2] = { scratch, scratch + NPU_N * hid };
    const int n_cls = layers[n_layers - 1].n_out;
    uint32_t ovf = 0;
    for (int p0 = 0; p0 < n_px; p0 += NPU_N) {
        int nv = n_px - p0 < NPU_N ? n_px - p0 : NPU_N;
        const int8_t *in = x + p0 * layers[0].n_in;
        for (int l = 0; l < n_layers; l++) {
            int last = l == n_layers - 1;
            int8_t *out = last ? 0 : buf[l & 1];
            uint32_t st = npu_layer_run_safe(&layers[l], in, nv, out, last ? wide : 0,
                                             max_tries, log);
            if (st & ~(uint32_t)NPU_OVF)
                return st;
            ovf |= st;
            in = out;
        }
        for (int v = 0; v < nv; v++) {
            const int32_t *r = wide + v * n_cls;
            int best = 0;
            for (int c = 1; c < n_cls; c++)
                if (r[c] > r[best]) best = c;
            pred[p0 + v] = (uint8_t)best;
        }
    }
    return ovf;
}
