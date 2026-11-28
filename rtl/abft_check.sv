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
//   t+1            products a[k]*wsum[k] registered
//   t+2            expected sum registered, then delayed with the data
//   t+LAT          c_vec comes out (same cycle as the tag line's valid, chk_valid)
//   t+LAT+1        perr pulses on a mismatch
//
// Misses: a flipped activation whose change is multiplied by weights that sum to
// zero further along its row, and flips that land on a zero input. A flip in the
// checker itself (row sums, expected-sum delay) gives a false alarm: a re-run,
// never a silent error.
module abft_check #(
    parameter int N      = 16,
    parameter int PSUM_W = 16,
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
    input  logic                 chk_valid,    // result for a valid input is on c_vec
    input  logic [PSUM_W*N-1:0]  c_vec,
    output logic                 perr          // pulse: checksum mismatch
);
    // ---- row sums, written alongside the PE weights (11 counts as 0, like the PE)
    logic signed [SW-1:0] wsum [N];
    logic signed [SW-1:0] wsum_d;
    always_comb begin
        wsum_d = '0;
        for (int n = 0; n < N; n++)
            case (w_data[2*n +: 2])
                2'b01:   wsum_d = wsum_d + SW'(1);
                2'b10:   wsum_d = wsum_d - SW'(1);
                default: ;
            endcase
    end
    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) for (int k = 0; k < N; k++) wsum[k] <= '0;
        else if (w_load) wsum[w_row] <= wsum_d;
    end

    // ---- t+1: products
    logic signed [PSUM_W-1:0] prod [N];
    logic                     v1;
    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            v1 <= 1'b0;
            for (int k = 0; k < N; k++) prod[k] <= '0;
        end else begin
            v1 <= in_valid;
            if (in_valid)
                for (int k = 0; k < N; k++)
                    prod[k] <= PSUM_W'($signed(a_vec[8*k +: 8]) * wsum[k]);
        end
    end

    // ---- t+2: expected sum, then a delay line to t+LAT
    logic [PSUM_W-1:0] psum_d;
    always_comb begin
        psum_d = '0;
        for (int k = 0; k < N; k++) psum_d = psum_d + prod[k];
    end
    logic [PSUM_W-1:0] exp_sr [LAT-1];          // exp_sr[0] at t+2 ... exp_sr[LAT-2] at t+LAT
    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) for (int i = 0; i < LAT - 1; i++) exp_sr[i] <= '0;
        else begin
            exp_sr[0] <= v1 ? psum_d : '0;
            for (int i = 1; i < LAT - 1; i++) exp_sr[i] <= exp_sr[i-1];
        end
    end

    // ---- t+LAT+1: compare
    logic [PSUM_W-1:0] csum_d;
    always_comb begin
        csum_d = '0;
        for (int n = 0; n < N; n++) csum_d = csum_d + c_vec[PSUM_W*n +: PSUM_W];
    end
    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) perr <= 1'b0;
        else        perr <= chk_valid && (csum_d != exp_sr[LAT-2]);
    end
endmodule
