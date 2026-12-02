"""Build + run cocotb tests with Icarus Verilog.

  python3 tb/run.py                 # all
  python3 tb/run.py array_ternary   # one
"""
import os
import sys
from pathlib import Path

from cocotb_tools.runner import get_results, get_runner

ROOT = Path(__file__).resolve().parents[1]
RTL = ROOT / "rtl"

# name -> (rtl sources, cocotb test module[, top, parameters, defines])
TESTS = {
    "mac_int8":      (["mac_int8.sv"], "test_pe"),
    "tmr_reg": (["tmr_reg.sv"], "test_tmr"),
    "pe_ternary":    (["pe_ternary.sv"], "test_pe"),
    "array_ternary": (["tmr_reg.sv", "pe_ws_ternary.sv", "array_ternary.sv"], "test_array"),
    "core_ternary":  (["pe_ws_ternary.sv", "array_ternary.sv", "accum_buf.sv",
                       "postproc.sv", "tmr_reg.sv", "abft_check.sv", "core_ternary.sv"], "test_core"),
    "wb_npu":        (["pe_ws_ternary.sv", "array_ternary.sv", "accum_buf.sv",
                       "postproc.sv", "tmr_reg.sv", "abft_check.sv", "core_ternary.sv", "wb_npu.sv",
                       "macros/sky130_sram_1kbyte_1rw1r_32x256_8.v"], "test_wb"),
    "firmware":      (["pe_ws_ternary.sv", "array_ternary.sv", "accum_buf.sv",
                       "postproc.sv", "tmr_reg.sv", "abft_check.sv", "core_ternary.sv", "wb_npu.sv",
                       "macros/sky130_sram_1kbyte_1rw1r_32x256_8.v"], "test_firmware", "wb_npu"),
    "fault":         (["pe_ws_ternary.sv", "array_ternary.sv", "accum_buf.sv",
                       "postproc.sv", "tmr_reg.sv", "abft_check.sv", "core_ternary.sv", "wb_npu.sv",
                       "macros/sky130_sram_1kbyte_1rw1r_32x256_8.v"], "test_fault", "wb_npu"),
    "set":           (["pe_ws_ternary.sv", "array_ternary.sv", "accum_buf.sv",
                       "postproc.sv", "tmr_reg.sv", "abft_check.sv", "core_ternary.sv", "wb_npu.sv",
                       "macros/sky130_sram_1kbyte_1rw1r_32x256_8.v"], "test_set", "wb_npu"),
    "clk":           (["pe_ws_ternary.sv", "array_ternary.sv", "accum_buf.sv",
                       "postproc.sv", "tmr_reg.sv", "abft_check.sv", "core_ternary.sv", "wb_npu.sv",
                       "macros/sky130_sram_1kbyte_1rw1r_32x256_8.v"], "test_clk", "wb_npu"),
    "wrapper":       (["pe_ws_ternary.sv", "array_ternary.sv", "accum_buf.sv",
                       "postproc.sv", "tmr_reg.sv", "abft_check.sv", "core_ternary.sv", "wb_npu.sv",
                       "macros/sky130_sram_1kbyte_1rw1r_32x256_8.v", "npu_top.sv", "user_project_wrapper.v"],
                      "test_wrapper", "user_project_wrapper", {}, {"NPU_EXT_SRAM": 1}),
    "postproc":      (["postproc.sv"], "test_postproc"),              # P=1 (default)
    "postproc_p4":   (["postproc.sv"], "test_postproc", "postproc", {"P": 4}),
    "postproc_p16":  (["postproc.sv"], "test_postproc", "postproc", {"P": 16}),
    "accum_narrow":  (["accum_buf.sv"], "test_accum", "accum_buf",
                      {"N": 4, "IN_W": 16, "ACC_W": 16, "DEPTH": 4}),
}

failed = 0
for name in sys.argv[1:] or TESTS:
    sources, module, *rest = TESTS[name]
    top = rest[0] if rest else name
    params = rest[1] if len(rest) > 1 else {}
    defines = rest[2] if len(rest) > 2 else {}
    runner = get_runner("icarus")
    build_dir = ROOT / "build" / "sim" / name
    runner.build(
        sources=[RTL / s for s in sources],
        hdl_toplevel=top,
        build_dir=build_dir,
        parameters=params,
        defines=defines,
        timescale=("1ns", "1ps"),
        always=True,
    )
    results = runner.test(
        hdl_toplevel=top,
        test_module=module,
        test_dir=Path(__file__).parent,
        build_dir=build_dir,
        extra_env={"COCOTB_TOPLEVEL": top, "PP_P": str(params.get("P", 1)),
                   **{k: v for k, v in os.environ.items() if k.startswith("FI_")}},
    )
    failed += get_results(results)[1]
sys.exit(1 if failed else 0)
