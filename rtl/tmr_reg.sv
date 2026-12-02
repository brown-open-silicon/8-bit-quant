// no vnc needed

(* keep_hierarchy *)
module tmr_copy #(
    parameter int W = 8
) (
    input  logic         clk,
    input  logic         rst_n,
    input  logic         we,
    input  logic [W-1:0] d,
    input  logic [W-1:0] vote,
    output logic [W-1:0] r
);
    always_ff @(posedge clk) begin
        // can i replace r and load w/ params that we alr have?
        // -> yes, those were buffers
        // what is posedge and negedge?'
        // -> posedge is like the edge of 1 bit sig and opposite for negedge
        if (!rst_n)  r <= '0; // reset: all bits 0. is rst_n just rst & what is begin?
        else if (we) r <= d; // store new val
        else         r <= vote; // keep as old val
        // assign vote = a&b + a&c + b&c;
        // -> this is permenant
    end
endmodule

module tmr_reg #(
    parameter int W = 8 // how many bits wide for TMR
) (
    input  logic         clk,
    input  logic         rst_n,
    input  logic         we,
    input  logic [W-1:0] d, // W bits, from W-1 to 0
    output logic [W-1:0] q,
    output logic         err // default 1 bit
);

// logic is the type for every signal
// -> what is a signal? Is it just I/O?
// --> any bundle of wires carrying bits. It's either ports (external signals that the module can see) or internal signals that only this module can see (the a/b/c copies and vote)
// why only 3 parameters? We have rst, clk, d, q, we, err
// -> before was just a buffer

    logic [W-1:0] a, b, c, vote;

    tmr_copy #(.W(W)) ua (.clk(clk), .rst_n(rst_n), .we(we), .d(d), .vote(vote), .r(a));
    tmr_copy #(.W(W)) ub (.clk(clk), .rst_n(rst_n), .we(we), .d(d), .vote(vote), .r(b));
    tmr_copy #(.W(W)) uc (.clk(clk), .rst_n(rst_n), .we(we), .d(d), .vote(vote), .r(c));

    assign vote = (a & b) | (a & c) | (b & c); // majority rule
    assign q    = vote; // shouldn't this be the majority though? why specifically a? -yes
    //assign err = 1'b0; // is this just 1? 1 bit of 0
    assign err  = (a != b) || (b != c);
endmodule

// break down this compile command: scripts/eda.sh "iverilog -g2012 -o build/tmr.vvp rtl/tmr_reg.sv"
// scripts/eda.sh -> whole file that is used to run the command inside of the docker terminal
// iverilog - icarus verilog compilers
// -g2012 - just the standard (like C++17)
// -o build/tmr.vvp - the compiled version (git ignores build)
// rtl/tmr_reg.sv - file to compile

// Reset synchronizer, triple-redundant. Asserts asynchronously with arst, releases on
// the second clock edge after it, so the reset tree is an internal flop-to-flop path
// with a whole cycle (r12: wb_rst_i straight from the pin to ~25k flops missed
// recovery by 2.6 ns at the slow corner, and failed removal on the input side).
// Three chains, majority-voted: one flipped flop can't reset the chip.
(* keep_hierarchy *)
module rst_sync_copy (
    input  logic clk,
    input  logic arst,
    output logic q
);
    logic s1;
    always_ff @(posedge clk or posedge arst) begin
        if (arst) begin s1 <= 1'b0; q <= 1'b0; end
        else      begin s1 <= 1'b1; q <= s1;   end
    end
endmodule

module rst_sync_tmr (
    input  logic clk,
    input  logic arst,       // active high, asynchronous
    output logic rst_n       // active low, released synchronously
);
    logic a, b, c;
    rst_sync_copy ua (.clk, .arst, .q (a));
    rst_sync_copy ub (.clk, .arst, .q (b));
    rst_sync_copy uc (.clk, .arst, .q (c));
    assign rst_n = (a & b) | (a & c) | (b & c);
endmodule

// A plain register that synthesis must keep separate from an identical one (a second
// copy for a duplicate-and-compare check; without keep_hierarchy the two would merge).
(* keep_hierarchy *)
module keep_reg #(
    parameter int W = 8
) (
    input  logic         clk,
    input  logic         rst_n,
    input  logic [W-1:0] d,
    output logic [W-1:0] q
);
    always_ff @(posedge clk) begin
        if (!rst_n) q <= '0;
        else        q <= d;
    end
endmodule

// One reset domain: a triple-voted registered copy of rst_n, plus an alive flag on the
// copy's own net. Synchronous reset puts rst_n on every flop's data path; one net to
// ~17k flops across the die was the worst setup path in r23 (+0.14 ns at max_ss, ~24 ns
// of buffers). A registered copy per block gives the block's net a whole cycle of its
// own. The block enters and leaves reset 1 cycle after rst_n. A glitch on this copy's
// tree resets the block but not wb_npu's armed bit, so alive (set by arm, cleared by
// this copy) goes into STATUS.armed (docs/radiation.md, *Reset-tree transients*).
module rst_domain (
    input  logic clk,
    input  logic rst_n,
    input  logic arm,
    output logic rst_q_n,
    output logic alive
);
    tmr_reg #(.W(1)) u_r (.clk, .rst_n, .we (1'b1), .d (1'b1), .q (rst_q_n), .err ());
    always_ff @(posedge clk) begin
        if (!rst_q_n) alive <= 1'b0;
        else if (arm) alive <= 1'b1;
    end
endmodule
