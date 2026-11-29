// npu_top: the one hardened macro that sits in Caravel's user_project_wrapper.
//
// Caravel hardens the wrapper "elaborate only": the wrapper may hold macro instances
// and wires, no standard cells. So everything with logic lives here: wb_npu, the
// address decode, a default slave, and the constant tie-offs for pins we don't use.
//
// Address plan (docs/interfaces.md): Caravel sends every 0x3xxx_xxxx access here.
//   0x3000_0000 - 0x3000_07FF  wb_npu
//   everything else            default slave: acks next cycle, reads 0
//                              (pvt_sensor 0x3001_xxxx / sram_test 0x3002_xxxx go here
//                              once those blocks exist)
// stb/cyc are gated so wb_npu only ever sees its own addresses: wb_npu ignores
// address bits above [10] and would otherwise answer at every alias.
//
// The weight SRAM is a separate macro next to this one in the wrapper (see wb_npu,
// NPU_EXT_SRAM, which this macro is built with); its ports pass straight through.
//
// IRQs: user_irq[0] = NPU error/overflow. GPIOs: all inputs (io_oeb = 1), outputs 0.
// la_data_in, la_oenb, io_in, analog_io and user_clock2 are unused, so they have no
// pins here (the wrapper leaves them unconnected).
module npu_top #(
    parameter int IO_PADS = 38
) (
`ifdef USE_POWER_PINS
    inout  wire               vccd1,
    inout  wire               vssd1,
`endif
    input  logic              wb_clk_i,
    input  logic              wb_rst_i,
    input  logic              wbs_stb_i,
    input  logic              wbs_cyc_i,
    input  logic              wbs_we_i,
    input  logic [3:0]        wbs_sel_i,
    input  logic [31:0]       wbs_dat_i,
    input  logic [31:0]       wbs_adr_i,
    output logic              wbs_ack_o,
    output logic [31:0]       wbs_dat_o,
    output logic [127:0]      la_data_out,
    output logic [IO_PADS-1:0] io_out,
    output logic [IO_PADS-1:0] io_oeb,
    output logic [2:0]        user_irq,
    // weight SRAM (sky130_sram_1kbyte_1rw1r_32x256_8 in the wrapper)
    output logic              sram_csb0,
    output logic              sram_web0,
    output logic [3:0]        sram_wmask0,
    output logic [7:0]        sram_addr0,
    output logic [31:0]       sram_din0,
    input  logic [31:0]       sram_dout0,
    output logic              sram_csb1,
    output logic [7:0]        sram_addr1,
    input  logic [31:0]       sram_dout1
);
    // ---- address decode
    logic acc, npu_sel;
    assign acc     = wbs_stb_i && wbs_cyc_i;
    assign npu_sel = (wbs_adr_i[31:16] == 16'h3000) && (wbs_adr_i[15:11] == 5'd0);

    // ---- wb_npu
    logic        npu_ack, npu_irq;
    logic [31:0] npu_dat;
    wb_npu u_npu (
        .wb_clk_i  (wb_clk_i),
        .wb_rst_i  (wb_rst_i),
        .wbs_stb_i (wbs_stb_i && npu_sel),
        .wbs_cyc_i (wbs_cyc_i && npu_sel),
        .wbs_we_i  (wbs_we_i),
        .wbs_sel_i (wbs_sel_i),
        .wbs_dat_i (wbs_dat_i),
        .wbs_adr_i (wbs_adr_i),
        .wbs_ack_o (npu_ack),
        .wbs_dat_o (npu_dat),
        .irq       (npu_irq),
        .sram_csb0, .sram_web0, .sram_wmask0, .sram_addr0, .sram_din0, .sram_dout0,
        .sram_csb1, .sram_addr1, .sram_dout1
    );

    // ---- default slave: every other address acks one cycle later and reads 0,
    // so a stray access can never hang the CPU
    logic dflt_ack;
    always_ff @(posedge wb_clk_i) begin
        if (wb_rst_i) dflt_ack <= 1'b0;
        else          dflt_ack <= acc && !npu_sel && !dflt_ack;
    end

    assign wbs_ack_o = npu_ack | dflt_ack;
    assign wbs_dat_o = npu_ack ? npu_dat : 32'h0;

    // ---- IRQs and tie-offs
    assign user_irq    = {2'b00, npu_irq};
    assign la_data_out = '0;
    assign io_out      = '0;
    assign io_oeb      = '1;      // all pads are inputs
endmodule
