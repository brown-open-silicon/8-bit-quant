// NPU firmware for the Caravel management core (RISC-V), C port of
// tb/npu_driver.py. Register map: rtl/wb_npu.sv.
//
// On the chip, registers are plain memory-mapped loads/stores at NPU_BASE.
// For testing on the host, build with -DNPU_HOST: every access then goes
// through two callbacks, which tb/test_firmware.py wires to the RTL simulation,
// so this exact file is checked bit-for-bit against the hardware.
#ifndef NPU_H
#define NPU_H

#include <stdint.h>

#ifndef NPU_BASE
#define NPU_BASE 0x30000000u               // Caravel user-project Wishbone base
#endif

enum {
    NPU_ID = 0x000, NPU_STATUS = 0x004, NPU_CTRL = 0x008, NPU_W_DATA = 0x00C,
    NPU_W_LOAD = 0x010, NPU_A_VEC = 0x014, NPU_PUSH = 0x024, NPU_PP_CFG = 0x028,
    NPU_READ = 0x02C, NPU_W_TILE = 0x030, NPU_ERRCNT = 0x034, NPU_WRCNT = 0x038, NPU_Q = 0x040, NPU_WIDE = 0x080,
    NPU_BIAS = 0x100, NPU_WMEM = 0x400,
};
enum { NPU_BUSY = 1, NPU_ERR = 2, NPU_OVF = 4, NPU_READY = 8,
       NPU_W_ERR = 16,      // weight stored as 11 (bit flip)
       NPU_CFG_ERR = 32,    // PP_CFG copy flipped; TMR already repaired it
       NPU_BIAS_ERR = 64,   // BIAS parity error: rewrite BIAS, then clear
       NPU_WMEM_ERR = 128,  // weight SRAM parity error: re-send the tile, then clear
       NPU_TAG_ERR = 256,   // row-tag copy flipped; TMR already repaired it
       NPU_ACC_ERR = 512,   // accumulator parity error: re-run the layer
       NPU_BUS_ERR = 1024,   // captured bus address failed parity: redo the last writes
       NPU_ARR_ERR = 2048,   // array checksum mismatch: re-run the layer
       NPU_RES_ERR = 4096,   // postproc copies disagree or a result word failed parity: READ the row again
       NPU_ARMED = 8192 };   // set by CTRL[2], cleared by any reset: 0 after a run = state was lost
// Not a hardware bit: npu_dense() ORs this in if the NPU stopped answering
// (busy or not-ready for NPU_POLL_MAX polls). Reset the NPU and retry.
#define NPU_FW_TIMEOUT 0x80000000u
#define NPU_FW_LOST    0x40000000u          // firmware flag: ARMED was 0 after a run (NPU reset mid-run)
#define NPU_FW_DUP     0x20000000u          // firmware flag: WRCNT moved by a different count than we wrote
#define NPU_POLL_MAX   100000
enum { NPU_N = 16, NPU_WMEM_TILES = 16, NPU_ID_VALUE = 0x4E505531 };

#ifdef NPU_HOST
typedef void     (*npu_wr_fn)(uint32_t off, uint32_t data);
typedef uint32_t (*npu_rd_fn)(uint32_t off);
void npu_host_bind(npu_wr_fn wr, npu_rd_fn rd);
#endif

// Weights are pre-packed rows, one uint32 per array row (16 lanes x 2-bit
// codes, lane n in bits [2n+1:2n]; 0 = 0, 1 = +1, 2 = -1). Layout:
//   rows[((g * n_tiles) + t) * 16 + k]   g = output group of 16 neurons,
//                                        t = K-tile (16 inputs), k = row
// n_tiles = ceil(n_in / 16), groups = ceil(n_out / 16).
// Tools: tb/test_firmware.py pack_rows(), firmware/gen_model.py.

// One dense layer for n_vec (<= 16) input vectors.
//   x:      n_vec x n_in int8 activations (row-major)
//   bias:   n_out int64 (only the low 48 bits are used)
//   q_out:  n_vec x n_out int8 results     (NULL to skip)
//   wide_out: n_vec x n_out int32 results  (NULL to skip; e.g. final logits)
// Returns STATUS at the end (check NPU_ERR / NPU_OVF / NPU_FW_TIMEOUT).
// A result row that fails its check (NPU_RES_ERR alone) is READ again here, up
// to NPU_REREAD_MAX times, so a repaired row does not show up in the return value.
uint32_t npu_dense(const int8_t *x, int n_vec, int n_in,
                   const uint32_t *rows, int n_out,
                   int16_t m, uint8_t sh, const int64_t *bias, int relu,
                   int8_t *q_out, int32_t *wide_out);

int  npu_present(void);                    // ID register matches
void npu_clear_errors(void);

// ---------------------------------------------------------------- layers
// The same layer, as a struct (what firmware/gen_model.py emits).
typedef struct {
    int             n_in, n_out;
    const uint32_t *rows;                  // packed weights, layout above
    const int64_t  *bias;                  // n_out entries
    int16_t         m;                     // requantize: (acc * m + bias) >> sh
    uint8_t         sh;
    uint8_t         relu;
    int8_t          slot;                  // first WMEM tile if resident, -1 = streamed
} npu_layer_t;

int npu_layer_tiles(const npu_layer_t *L);  // ceil(n_in/16) * ceil(n_out/16)

// Throughput: a layer whose tiles fit in the 1 KB buffer can be stored once
// and reused for every batch (no WMEM writes per call). Stores the tiles at
// slots slot0.. and sets L->slot. Returns the next free slot, or -1 (L->slot
// = -1, layer stays streamed) if it does not fit in slots slot0..15.
// Several small layers can share the buffer: slot = npu_layer_store(&a, 0);
// slot = npu_layer_store(&b, slot); ...  Streamed layers (slot -1) overwrite
// the buffer from slot 0, so don't mix the two unless the resident ones sit
// above every streamed layer's tiles.
int npu_layer_store(npu_layer_t *L, int slot0);

// One try: resident layers only stream W_TILE, others write WMEM first.
// Same return value as npu_dense().
uint32_t npu_layer_run(const npu_layer_t *L, const int8_t *x, int n_vec,
                       int8_t *q_out, int32_t *wide_out);

// ---------------------------------------------------------------- errors
// What to do about a STATUS value (OR of these; 0 = nothing to do).
// Per bit (rtl/wb_npu.sv, docs/radiation.md):
//   CFG_ERR [5], TAG_ERR [8]      TMR already repaired it        -> CLEAR
//   RES_ERR [12]                  one result word / postproc copy -> REREAD the row
//                                 (npu_dense does this itself; still set after it = give up -> RERUN)
//   W_ERR [4], BIAS_ERR [6], ACC_ERR [9], ARR_ERR [11]
//                                 results of this layer suspect  -> RERUN (rewrites BIAS, reloads tiles)
//   WMEM_ERR [7]                  a stored weight flipped        -> RESEND tiles + RERUN
//   BUS_ERR [10]                  a write went wrong / elsewhere  -> RESEND + RERUN (it may have hit WMEM)
//   NPU_FW_TIMEOUT                NPU stopped answering           -> RESET (caller's job)
//   NPU_FW_LOST                   NPU was reset mid-run (glitch on its reset tree): every
//                                 register and the SRAM parity bits are gone -> RESEND + RERUN
//   NPU_FW_DUP                    WRCNT disagrees with the writes firmware issued: one ran twice
//                                 (a clock glitch: a PUSH added twice is otherwise silent) -> RERUN
//   OVF [2]                       accumulator saturated: data, not an upset. No action;
//                                 a re-run gives the same answer. Reported to the caller.
// Every action except NONE means "write CTRL[0] first".
enum {
    NPU_ACT_NONE = 0, NPU_ACT_CLEAR = 1, NPU_ACT_REREAD = 2,
    NPU_ACT_RERUN = 4, NPU_ACT_RESEND = 8, NPU_ACT_RESET = 16,
};
#define NPU_REREAD_MAX 3                   // READ retries per row inside npu_dense
uint32_t npu_error_action(uint32_t status);

typedef struct {
    uint32_t seen;                         // OR of every STATUS that came back, incl. repaired
    uint16_t runs;                         // layer runs (1 per call when nothing went wrong)
    uint16_t rereads;                      // rows READ again for RES_ERR
} npu_log_t;

// npu_layer_run with recovery: clears errors, re-sends / re-runs up to
// max_tries runs in total. Returns 0 if the outputs are good, NPU_OVF if they
// are good but some accumulator saturated, anything else = gave up (the last
// STATUS, possibly with NPU_FW_TIMEOUT). log may be NULL; it accumulates.
uint32_t npu_layer_run_safe(npu_layer_t *L, const int8_t *x, int n_vec,
                            int8_t *q_out, int32_t *wide_out, int max_tries, npu_log_t *log);
// Same, with the npu_dense() argument list (streamed weights).
uint32_t npu_dense_safe(const int8_t *x, int n_vec, int n_in,
                        const uint32_t *rows, int n_out,
                        int16_t m, uint8_t sh, const int64_t *bias, int relu,
                        int8_t *q_out, int32_t *wide_out, int max_tries, npu_log_t *log);

// ---------------------------------------------------------------- whole MLP
// Runs n_px input vectors (n_px x layers[0].n_in int8) through every layer,
// 16 at a time; hidden layers give int8, the last gives int32 logits and
// pred[i] = argmax (first maximum wins). Caller-provided buffers:
//   scratch: 2 * 16 * (widest hidden layer) int8   wide: 16 * (last n_out) int32
// Each layer is npu_layer_run_safe(max_tries). Returns 0 / NPU_OVF / failure
// like npu_layer_run_safe (stops at the first layer that gives up).
uint32_t npu_mlp_classify(npu_layer_t *layers, int n_layers, const int8_t *x, int n_px,
                          uint8_t *pred, int8_t *scratch, int32_t *wide,
                          int max_tries, npu_log_t *log);

#endif
