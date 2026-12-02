// Ternary compute core = 16x16 systolic array + int32 accumulator + requant.
//
//   a_vec ──▶ array_ternary ──c_vec──▶ accum_buf ──rd_vec──▶ postproc ──▶ q_vec (int8)
//   (addr, first) ──▶ delay line (LAT cycles) ──┘                    └──▶ wide_vec (int32)
//
// Each input vector is tagged with:
//   in_addr  : which accumulator row its result goes to (e.g. image index)
//   in_first : 1 on the first K-tile (overwrite), 0 afterwards (add)
// The tags ride a LAT-deep delay line so they reach the accumulator on the
// same cycle as the array result they belong to.
//
// Usage for a layer of K inputs, M vectors, N outputs:
//   for t in 0..K/N-1:
//       load weight tile t           (N cycles, w_load)
//       stream M vectors, addr=i, first=(t==0)
//       wait for the pipeline to drain before the next weight load
//   read rows 0..M-1: rd_vec (raw int32) after 1 cycle,
//   q_vec / wide_vec (requantized) when pp_valid pulses (N+4 cycles with the
//   default 1-lane postproc); wait for pp_valid before the next rd_en
//
// Do not load weights while results are still in flight: the PEs would use
// the new weights for vectors already inside the array.
module core_ternary #(
    parameter int N      = 16,
    parameter int PSUM_W = 16,
    parameter int ACC_W  = 32,
    parameter int DEPTH  = 16,
    parameter int B_W    = 48,
    localparam int AW    = $clog2(DEPTH),
    localparam int LAT   = 2 * N - 1
) (
    input  logic                  clk,
    input  logic                  rst_n,
    // weights
    input  logic                  w_load,
    input  logic [$clog2(N)-1:0]  w_row,
    input  logic [2*N-1:0]        w_data,
    // activations
    input  logic                  in_valid,
    input  logic                  in_first,
    input  logic [AW-1:0]         in_addr,
    input  logic [8*N-1:0]        a_vec,
    output logic                  busy,       // results still in flight
    // results
    input  logic                  rd_en,
    input  logic [AW-1:0]         rd_addr,
    output logic                  rd_valid,
    output logic [ACC_W*N-1:0]    rd_vec,
    // post-processing (requantization) config + output
    input  logic signed [15:0]    pp_m,
    input  logic [5:0]            pp_sh,
    input  logic                  pp_relu,
    input  logic signed [15:0]    pp_m_b,     // second copy for postproc's copy b
    input  logic [5:0]            pp_sh_b,
    input  logic                  pp_relu_b,
    input  logic [B_W*N-1:0]      pp_bias,
    output logic                  pp_valid,
    output logic [32*N-1:0]       wide_vec,
    output logic [8*N-1:0]        q_vec,
    output logic [N-1:0]          wide_par,   // parity of each wide_vec / q_vec lane
    output logic [N-1:0]          q_par,
    output logic                  pp_perr,    // pulse: postproc copies disagree (postproc.sv)
    // status
    input  logic                  err_clear,
    output logic                  err,        // bit-flipped weight seen (code 11)
    output logic                  ovf,        // accumulator overflow
    output logic                  tag_err,    // pulse: TMR repaired a flipped row tag
    output logic                  acc_perr,   // pulse: accumulator word failed parity
    output logic                  arr_perr,   // pulse: array checksum mismatch (abft_check)
    input  logic                  arm,        // set every reset domain's alive flop
    output logic                  rows_alive  // no array row or core block was reset since arm
);
    logic                  arr_valid;
    logic [PSUM_W*N-1:0]   arr_c;
    logic                  arr_aperr, abft_perr;

    // ---- reset domains (tmr_reg.sv, rst_domain): tag line, accumulator, checksum and
    // postproc each get a registered copy of rst_n and an alive flag. The array's rows
    // already have theirs.
    logic rst_tag_n, rst_acc_n, rst_abft_n, rst_pp_n;
    logic [3:0] blk_alive;
    logic arr_alive;
    rst_domain u_rd_tag  (.clk, .rst_n, .arm, .rst_q_n (rst_tag_n),  .alive (blk_alive[0]));
    rst_domain u_rd_acc  (.clk, .rst_n, .arm, .rst_q_n (rst_acc_n),  .alive (blk_alive[1]));
    rst_domain u_rd_abft (.clk, .rst_n, .arm, .rst_q_n (rst_abft_n), .alive (blk_alive[2]));
    rst_domain u_rd_pp   (.clk, .rst_n, .arm, .rst_q_n (rst_pp_n),   .alive (blk_alive[3]));
    assign rows_alive = arr_alive & (&blk_alive);

    array_ternary #(.N(N), .PSUM_W(PSUM_W)) u_array (
        .clk, .rst_n,
        .w_load, .w_row, .w_data,
        .in_valid, .a_vec,
        .out_valid (arr_valid),
        .c_vec     (arr_c),
        .err_clear,
        .err,
        .a_perr (arr_aperr),
        .arm, .rows_alive (arr_alive)
    );

    // tag delay line: {valid, first, addr} travels with the data.
    // Triple-redundant per stage (tmr_reg, 3 copies + vote, each stage loads the
    // previous stage's vote): a flipped tag would silently add a result into the
    // wrong accumulator row (docs/radiation.md, rank 2). tag_err pulses on a repair.
    localparam int TW = AW + 2;
    logic [TW-1:0]  tag_q [LAT];
    logic [LAT-1:0] tag_e;
    genvar t;
    generate
        for (t = 0; t < LAT; t++) begin : g_tag
            tmr_reg #(.W(TW)) u_tag (
                .clk, .rst_n (rst_tag_n), .we (1'b1),
                .d   (t == 0 ? {in_valid, in_first, in_addr} : tag_q[t == 0 ? 0 : t - 1]),
                .q   (tag_q[t]),
                .err (tag_e[t])
            );
        end
    endgenerate
    logic [LAT-1:0] inflight;
    always_comb for (int i = 0; i < LAT; i++) inflight[i] = tag_q[i][TW-1];
    assign tag_err = |tag_e;
    logic pp_busy;
    logic acc_busy;
    logic acc_xv;
    logic [ACC_W*N-1:0] acc_xvec;
    assign busy = |inflight | acc_busy | pp_busy;

    accum_buf #(.N(N), .IN_W(PSUM_W), .ACC_W(ACC_W), .DEPTH(DEPTH)) u_acc (
        .clk, .rst_n (rst_acc_n),
        // valid comes from the TMR'd tag line, not the array's own (unprotected)
        // valid shift register: same timing, and a flip there caused silent errors
        // in the fault campaign. The array's out_valid is unused and synthesizes away.
        .in_valid (tag_q[LAT-1][TW-1]),
        .in_first (tag_q[LAT-1][AW]),
        .in_addr  (tag_q[LAT-1][AW-1:0]),
        .in_vec   (arr_c),
        .rd_en, .rd_addr, .rd_valid, .rd_vec, .busy (acc_busy),
        .ovf_clear(err_clear),
        .ovf,
        .perr     (acc_perr),
        .x_valid  (acc_xv),
        .x_vec    (acc_xvec)
    );

    // checksum on the array: sum of the outputs vs. inputs times weight row sums
    abft_check #(.N(N), .PSUM_W(PSUM_W), .ACC_W(ACC_W)) u_abft (
        .clk, .rst_n (rst_abft_n),
        .w_load, .w_row, .w_data,
        .in_valid, .a_vec,
        .chk_valid (acc_xv),          // compared on the accumulator's input register,
        .x_vec     (acc_xvec),        // so a flip there is covered too
        .perr      (abft_perr)
    );

    assign arr_perr = abft_perr | arr_aperr;   // checksum or activation parity

    postproc #(.N(N), .ACC_W(ACC_W), .B_W(B_W)) u_pp (
        .clk, .rst_n (rst_pp_n),
        .m (pp_m), .sh (pp_sh), .relu (pp_relu), .bias_vec (pp_bias),
        .m_b (pp_m_b), .sh_b (pp_sh_b), .relu_b (pp_relu_b),
        .in_valid (rd_valid), .in_vec (rd_vec),
        .busy (pp_busy),
        .out_valid (pp_valid), .wide_vec, .q_vec, .wide_par, .q_par,
        .perr (pp_perr)
    );
endmodule
