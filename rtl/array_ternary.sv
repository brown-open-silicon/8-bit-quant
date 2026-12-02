// N x N weight-stationary ternary systolic array.
//
// Computes, for each input vector a (length N):   c[n] = sum_k a[k] * W[k][n]
// i.e. one row of C = A x W, where W is an N x N ternary weight tile.
//
//              a[0] ─▶ PE(0,0) ─▶ PE(0,1) ─▶ ... ─▶ PE(0,N-1)
//                         │          │                 │       activations move RIGHT
//   (skewed)   a[1] ─▶ PE(1,0) ─▶ PE(1,1) ─▶ ... ─▶ PE(1,N-1)
//                         │          │                 │       partial sums move DOWN
//                        ...        ...               ...
//              a[N-1]▶ PE(N-1,0) ─▶ ...           ─▶ PE(N-1,N-1)
//                         ▼          ▼                 ▼
//                       c[0]       c[1]     ...      c[N-1]    (deskewed)
//
// Row k's input is delayed k cycles (skew) so it meets the partial sum coming
// down from row k-1 at the right time. Column n's output is delayed N-1-n
// cycles (deskew) so all N results come out on the same cycle.
//
// Throughput: one input vector per cycle.  Latency: 2N-1 cycles.
//
// Weights: load one row per cycle: w_load=1, w_row=k, w_data[2n+1:2n] = W[k][n].
module array_ternary #(
    parameter int N      = 16,
    parameter int PSUM_W = 16   // |c| <= N*128 = 2048 for N=16, fits in 13 bits
) (
    input  logic                       clk,
    input  logic                       rst_n,
    // weight load
    input  logic                       w_load,
    input  logic [$clog2(N)-1:0]       w_row,
    input  logic [2*N-1:0]             w_data,
    // activation stream
    input  logic                       in_valid,
    input  logic [8*N-1:0]             a_vec,     // a[k] = a_vec[8k+7:8k], signed
    output logic                       out_valid,
    output logic [PSUM_W*N-1:0]        c_vec,     // c[n] = c_vec[PSUM_W*n +: PSUM_W], signed
    // radiation / bit-flip monitor
    input  logic                       err_clear,
    output logic                       err,       // sticky: some stored weight read as 11
    output logic                       a_perr,    // pulse: an activation changed on its way across
    // reset detection: arm sets one flop per row, the row's reset clears it
    input  logic                       arm,
    output logic                       rows_alive // every row still armed (no row reset since)
);
    localparam int LAT = 2 * N - 1;

    // a_h[k][n]: activation entering PE(k,n) from the left
    // p_v[k][n]: partial sum entering PE(k,n) from above
    logic signed [7:0]        a_h [N][N+1];
    logic signed [PSUM_W-1:0] p_v [N+1][N];
    logic [N*N-1:0]           bad;

    // ---- per-row reset copy. rst_n reaches every flop in the array; as one net across
    // the die it became a chain of ~36 buffers once long wires were capped (r18c). Each
    // row gets a triple-voted registered copy, so a row's reset net stays local and one
    // flipped flop can't reset a row. All resets here are synchronous: a glitch on the
    // reset tree only matters if it overlaps a clock edge (docs/radiation.md, SET).
    // The array enters and leaves reset 1 cycle after rst_n.
    logic [N-1:0] rst_row_n;
    logic [N-1:0] alive;
    assign rows_alive = &alive;

    genvar k, n;
    generate
        for (k = 0; k < N; k++) begin : g_rst
            tmr_reg #(.W(1)) u_rs (.clk (clk), .rst_n (rst_n), .we (1'b1), .d (1'b1),
                                   .q (rst_row_n[k]), .err ());
            // a glitch on this row's reset alone clears the row's activations and
            // weights but not wb_npu's armed bit, and the checksum misses it when the
            // row's weights sum to 0: this flop is on the row's own reset net
            always_ff @(posedge clk) begin
                if (!rst_row_n[k]) alive[k] <= 1'b0;
                else if (arm)      alive[k] <= 1'b1;
            end
        end

        // ---- input skew: row k delayed k cycles
        for (k = 0; k < N; k++) begin : g_skew
            if (k == 0) begin : g_nodelay
                assign a_h[0][0] = a_vec[7:0];
            end else begin : g_delay
                logic signed [7:0] sr [k];
                always_ff @(posedge clk) begin
                    if (!rst_row_n[k]) for (int i = 0; i < k; i++) sr[i] <= '0;
                    else begin
                        sr[0] <= a_vec[8*k +: 8];
                        for (int i = 1; i < k; i++) sr[i] <= sr[i-1];
                    end
                end
                assign a_h[k][0] = sr[k-1];
            end
        end

        // ---- the PE grid
        for (n = 0; n < N; n++) begin : g_top
            assign p_v[0][n] = '0;
        end
        for (k = 0; k < N; k++) begin : g_row
            for (n = 0; n < N; n++) begin : g_col
                pe_ws_ternary #(.PSUM_W(PSUM_W)) pe (
                    .clk     (clk),
                    .rst_n   (rst_row_n[k]),
                    .w_load  (w_load && (w_row == k)),
                    .w_in    (w_data[2*n +: 2]),
                    .a_in    (a_h[k][n]),
                    .psum_in (p_v[k][n]),
                    .a_out   (a_h[k][n+1]),
                    .psum_out(p_v[k+1][n]),
                    .w_bad   (bad[k*N+n])
                );
            end
        end

        // ---- output deskew: column n delayed N-1-n cycles
        for (n = 0; n < N; n++) begin : g_deskew
            if (n == N - 1) begin : g_nodelay
                assign c_vec[PSUM_W*n +: PSUM_W] = p_v[N][n];
            end else begin : g_delay
                localparam int D = N - 1 - n;
                logic signed [PSUM_W-1:0] sr [D];
                always_ff @(posedge clk) begin
                    if (!rst_n) for (int i = 0; i < D; i++) sr[i] <= '0;
                    else begin
                        sr[0] <= p_v[N][n];
                        for (int i = 1; i < D; i++) sr[i] <= sr[i-1];
                    end
                end
                assign c_vec[PSUM_W*n +: PSUM_W] = sr[D-1];
            end
        end
    endgenerate

    // ---- activation parity: a 1-bit chain beside each row's activation path (skew
    // delay, then one register per PE), checked where the activation leaves the east
    // edge. The array checksum misses an activation flip when the weights after it sum
    // to zero; this catches any single flip in those registers. (A flip in the parity
    // chain itself is a false alarm.) Checked only when the activation at the edge
    // belongs to a valid input: the array shifts every cycle, and a flip in a stale
    // activation while idle reaches no result (it was half the alarms in campaign 3).
    // vsr[i] = in_valid from i+1 cycles ago, so row kp's edge lines up with vsr[L-1].
    logic [LAT-1:0] vsr;
    always_ff @(posedge clk) begin
        if (!rst_n) vsr <= '0;
        else        vsr <= {vsr[LAT-2:0], in_valid};
    end
    assign out_valid = vsr[LAT-1];

    logic [N-1:0] row_bad;
    genvar kp;
    generate
        for (kp = 0; kp < N; kp++) begin : g_apar
            localparam int L = N + kp;            // row kp's skew (kp), then one per PE
            logic [L-1:0] ph;
            always_ff @(posedge clk) begin
                if (!rst_n) ph <= '0;
                else        ph <= {ph[L-2:0], ^a_vec[8*kp +: 8]};
            end
            assign row_bad[kp] = vsr[L-1] && ((^a_h[kp][N]) != ph[L-1]);
        end
    endgenerate
    always_ff @(posedge clk) begin
        if (!rst_n) a_perr <= 1'b0;
        else        a_perr <= |row_bad;
    end

    // ---- sticky error flag
    always_ff @(posedge clk) begin
        if (!rst_n)         err <= 1'b0;
        else if (err_clear) err <= 1'b0;
        else if (|bad)      err <= 1'b1;
    end
endmodule
