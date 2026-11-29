# npu_top (the Caravel macro) constraints, 40 MHz. Same as pnr/wb_npu/wb_npu.sdc, plus
# the tie-off outputs, which are constants (no timing).
# Boundary delays are the Wishbone numbers from caravel_user_project's signoff.sdc
# (docs/research.md, section 3), used here in place of LibreLane's default 5 ns
# input/output delay. They are measured at the wrapper pins, so they leave out the
# wire from the wrapper edge to this macro; re-check once wb_npu sits in the wrapper.
create_clock -name wb_clk_i -period 25 [get_ports wb_clk_i]
set_clock_uncertainty 0.25 [get_clocks wb_clk_i]
set_clock_transition 0.61 [get_clocks wb_clk_i]
set_clock_latency -source -max 5.57 [get_clocks wb_clk_i]
set_clock_latency -source -min 4.65 [get_clocks wb_clk_i]


proc io_in {port max min} {
    set_input_delay -max $max -clock wb_clk_i [get_ports $port]
    set_input_delay -min $min -clock wb_clk_i [get_ports $port]
}
proc io_out {port max min} {
    set_output_delay -max $max -clock wb_clk_i [get_ports $port]
    set_output_delay -min $min -clock wb_clk_i [get_ports $port]
}
io_in  wbs_cyc_i    4.74 1.69
io_in  wbs_stb_i    4.13 1.86
io_in  wbs_we_i     3.74 1.65
io_in  {wbs_adr_i[*]} 3.89 0.79
io_in  {wbs_dat_i[*]} 4.61 1.04
io_in  {wbs_sel_i[*]} 3.17 1.19
io_in  wb_rst_i     4.74 1.69   ;# not in the template: same as cyc
io_out wbs_ack_o    8.41 1.37
io_out {wbs_dat_o[*]} 3.62 1.13
io_out {user_irq[*]} 0.7  0.7    ;# the template's user_irq number

set_false_path -to [get_ports {la_data_out[*] io_out[*] io_oeb[*]}]

set_driving_cell -lib_cell sky130_fd_sc_hd__inv_2 -pin Y [all_inputs]
set_load 0.19 [all_outputs]
set_max_transition 1.5 [current_design]
