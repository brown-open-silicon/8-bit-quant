// Checksum check on the systolic array (algorithm-based fault tolerance).
//
// The array computes c[n] = sum_k a[k] * W[k][n]. Summing over n:
//
//     sum_n c[n] = sum_k a[k] * wsum[k],   wsum[k] = sum_n W[k][n]
//
// The left side comes out of the array; the right side is computed here from the
// input vector and a copy of the row sums taken when the weights load. They are
// compared mod 2^PSUM_W (the array's own adders wrap at that width, so the identity
// holds exactly). A mismatch means something inside the array changed: a partial
// sum, an activation passing through, a skew/deskew register, or a stored weight.
//
//   cycle t        a_vec, in_valid enter the array (and this checker)
//   t+1            a[k] and its row sum wsum[k] registered side by side
//   t+2            products a[k]*wsum[k] registered (r12: row sum + forward + multiply
//                  in one cycle was 13 ns, -4.8 ns at the slow corner)
//   t+3            expected sum registered, then delayed with the data
//   t+LAT          c_vec comes out of the array
//   t+LAT+1        the accumulator has registered it (x_vec, chk_valid): compared here,
//                  so that register is covered too, upper (sign) bits included
//   t+LAT+2        perr pulses on a mismatch
//
// Misses: a flipped activation whose change is multiplied by weights that sum to
// zero further along its row, and flips that land on a zero input. A flip in the
// checker itself (row sums, expected-sum delay) gives a false alarm: a re-run,
// never a silent error.
module abft_check #(
    parameter int N      = 16,
    parameter int PSUM_W = 16,
    parameter int ACC_W  = 32,
    localparam int LAT   = 2 * N - 1,
    localparam int SW    = $clog2(N) + 2       // row sum in [-N, N]
) (
    input  logic                 clk,
    input  logic                 rst_n,
    input  logic                 w_load,
    input  logic [$clog2(N)-1:0] w_row,
    input  logic [2*N-1:0]       w_data,
    input  logic                 in_valid,
    input  logic [8*N-1:0]       a_vec,
    input  logic                 chk_valid,    // result for a valid input is on x_vec
    input  logic [ACC_W*N-1:0]   x_vec,        // array result, sign-extended to ACC_W
    output logic                 perr          // pulse: checksum mismatch
);
    // ---- row sums. The weight row is registered first and summed the next cycle: in
    // tile-stream mode w_data comes straight out of the SRAM, and SRAM read + adder in
    // one cycle failed the slow corner (r10). A row sum being written this cycle is
    // forwarded to the products, so an input right after the last row still checks.
    // (11 counts as 0, like the PE.)
    logic                 wl_q;
    logic [$clog2(N)-1:0] wr_q;
    logic [2*N-1:0]       wd_q;
    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin wl_q <= 1'b0; wr_q <= '0; wd_q <= '0; end
        else begin
            wl_q <= w_load;
            if (w_load) begin wr_q <= w_row; wd_q <= w_data; end
        end
    end
    logic signed [SW-1:0] wsum [N];
    logic signed [SW-1:0] wsum_d;
    always_comb begin
        wsum_d = '0;
        for (int n = 0; n < N; n++)
            case (wd_q[2*n +: 2])
                2'b01:   wsum_d = wsum_d + SW'(1);
                2'b10:   wsum_d = wsum_d - SW'(1);
                default: ;
            endcase
    end
    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) for (int k = 0; k < N; k++) wsum[k] <= '0;
        else if (wl_q) wsum[wr_q] <= wsum_d;
    end

    // ---- t+1: activation and its row sum, registered side by side
    logic signed [7:0]        a1  [N];
    logic signed [SW-1:0]     ws1 [N];
    logic                     v1, v2;
    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            v1 <= 1'b0;
            for (int k = 0; k < N; k++) begin a1[k] <= '0; ws1[k] <= '0; end
        end else begin
            v1 <= in_valid;
            if (in_valid)
                for (int k = 0; k < N; k++) begin
                    a1[k]  <= $signed(a_vec[8*k +: 8]);
                    ws1[k] <= (wl_q && wr_q == k) ? wsum_d : wsum[k];   // forward a row written this cycle
                end
        end
    end

    // ---- t+2: products
    logic signed [PSUM_W-1:0] prod [N];
    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            v2 <= 1'b0;
            for (int k = 0; k < N; k++) prod[k] <= '0;
        end else begin
            v2 <= v1;
            if (v1)
                for (int k = 0; k < N; k++)
                    prod[k] <= PSUM_W'(a1[k] * ws1[k]);
        end
    end

    // ---- t+3: expected sum, then a delay line to t+LAT+1
    logic [PSUM_W-1:0] psum_d;
    always_comb begin
        psum_d = '0;
        for (int k = 0; k < N; k++) psum_d = psum_d + prod[k];
    end
    logic [PSUM_W-1:0] exp_sr [LAT-1];          // exp_sr[0] at t+3 ... exp_sr[LAT-2] at t+LAT+1
    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) for (int i = 0; i < LAT - 1; i++) exp_sr[i] <= '0;
        else begin
            exp_sr[0] <= v2 ? psum_d : '0;
            for (int i = 1; i < LAT - 1; i++) exp_sr[i] <= exp_sr[i-1];
        end
    end

    // ---- t+LAT+1: compare
    logic [PSUM_W-1:0] csum_d;
    logic              ext_bad;                 // upper bits not a copy of the sign bit
    always_comb begin
        csum_d  = '0;
        ext_bad = 1'b0;
        for (int n = 0; n < N; n++) begin
            csum_d  = csum_d + x_vec[ACC_W*n +: PSUM_W];
            ext_bad = ext_bad | (x_vec[ACC_W*n + PSUM_W - 1 +: ACC_W - PSUM_W + 1] != '0 &&
                                 x_vec[ACC_W*n + PSUM_W - 1 +: ACC_W - PSUM_W + 1] != '1);
        end
    end
    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) perr <= 1'b0;
        else        perr <= chk_valid && (csum_d != exp_sr[LAT-2] || ext_bad);
    end
endmodule
