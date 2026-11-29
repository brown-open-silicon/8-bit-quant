// Caravel user_project_wrapper: plugs wb_npu into the Caravel harness (issue #4).
//
// Port list matches the template in chipfoundry/caravel_user_project
// (verilog/rtl/user_project_wrapper.v): Wishbone slave, 128 logic-analyzer bits,
// MPRJ_IO_PADS GPIOs, analog_io, user_clock2, user_irq[2:0], power pins.
//
// It holds one instance, npu_top (rtl/npu_top.sv): the NPU, the address decode,
// the default slave and the tie-offs. The address plan is documented there.
`default_nettype none
`ifndef MPRJ_IO_PADS
`define MPRJ_IO_PADS 38
`endif

module user_project_wrapper #(
    parameter BITS = 32
) (
`ifdef USE_POWER_PINS
    inout vdda1,        // user area 1 3.3V supply
    inout vdda2,        // user area 2 3.3V supply
    inout vssa1,        // user area 1 analog ground
    inout vssa2,        // user area 2 analog ground
    inout vccd1,        // user area 1 1.8V supply
    inout vccd2,        // user area 2 1.8v supply
    inout vssd1,        // user area 1 digital ground
    inout vssd2,        // user area 2 digital ground
`endif

    // Wishbone Slave ports (WB MI A)
    input  wire        wb_clk_i,
    input  wire        wb_rst_i,
    input  wire        wbs_stb_i,
    input  wire        wbs_cyc_i,
    input  wire        wbs_we_i,
    input  wire [3:0]  wbs_sel_i,
    input  wire [31:0] wbs_dat_i,
    input  wire [31:0] wbs_adr_i,
    output wire        wbs_ack_o,
    output wire [31:0] wbs_dat_o,

    // Logic Analyzer Signals
    input  wire [127:0] la_data_in,
    output wire [127:0] la_data_out,
    input  wire [127:0] la_oenb,

    // IOs
    input  wire [`MPRJ_IO_PADS-1:0] io_in,
    output wire [`MPRJ_IO_PADS-1:0] io_out,
    output wire [`MPRJ_IO_PADS-1:0] io_oeb,

    // Analog (direct connection to GPIO pad---use with caution)
    // Note that analog I/O is not available on the 7 lowest-numbered
    // GPIO pads, and so the analog_io indexing is offset from the
    // GPIO indexing by 7 (also upper 2 GPIOs do not have analog_io).
    inout  wire [`MPRJ_IO_PADS-10:0] analog_io,

    // Independent clock (on independent integer divider)
    input  wire user_clock2,

    // User maskable interrupt signals
    output wire [2:0] user_irq
);
    // Everything with logic is inside npu_top (Caravel hardens this wrapper
    // elaborate-only: macro instances and wires, no standard cells).
    npu_top #(.IO_PADS(`MPRJ_IO_PADS)) mprj (
`ifdef USE_POWER_PINS
        .vccd1       (vccd1),
        .vssd1       (vssd1),
`endif
        .wb_clk_i    (wb_clk_i),
        .wb_rst_i    (wb_rst_i),
        .wbs_stb_i   (wbs_stb_i),
        .wbs_cyc_i   (wbs_cyc_i),
        .wbs_we_i    (wbs_we_i),
        .wbs_sel_i   (wbs_sel_i),
        .wbs_dat_i   (wbs_dat_i),
        .wbs_adr_i   (wbs_adr_i),
        .wbs_ack_o   (wbs_ack_o),
        .wbs_dat_o   (wbs_dat_o),
        .la_data_out (la_data_out),
        .io_out      (io_out),
        .io_oeb      (io_oeb),
        .user_irq    (user_irq)
    );
endmodule
`default_nettype wire
