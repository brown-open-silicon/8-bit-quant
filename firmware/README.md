# NPU code

![Memory map](../docs/img/memory_map.png)

## Purpose
- C code that runs on Caravel's RISC-V CPU and drives the NPU
- CPU is the boss and npu.c holds the instructions to control it
- Talks to the NPU by reading/writing registers
```
*(volatile uint32_t *)(0x30000000 + off) = v;  // write a register
```
- Writing to address 0x3000_0024 (PUSH) (for example) tells the NPU "run these inputs through the array"

## Semantics
- wr()/rd(): read or write 1 register
- npu_present(): read the ID register; NPU should answer w/ 0x4E505531 ("NPU1")
- wait_idle(): loop until STATUS says not busy
- push(): pack 16 int8 inputs into 4 words and PUSH them to the NPU to process them
- configure(): set the weight, bias, ReLU, scale, and shift for post-processing
- npu_dense(): runs one dense layer (streamed weights); npu_layer_run() is the same for an npu_layer_t

```
for each group of 16 outputs:
    copy up to 16 weight tiles into the NPU's SRAM
    for each tile: load it into the array, push every image's inputs through
    wait until done, set scale/bias
    for each image: ask for the result, read it back
```

## Files
- npu.h / npu.c: the driver (registers, layers, error recovery, whole-MLP classify)
- gen_model.py: exported model JSON -> C header (`python3 firmware/gen_model.py` makes cloud_model.h from tb/vectors/cloud_mlp.json)
- cloud_model.h: generated, do not edit (tb/test_firmware.py fails if it is stale)
- cloud_mask.h / cloud_mask.c: the Sentinel-2 cloud-mask example (docs/models.md)

## Layers and resident weights
- npu_layer_t holds one layer: sizes, packed rows, bias, m/sh/relu, and `slot`
- slot = -1: streamed. Every call writes the layer's tiles into WMEM first (npu_dense() does this)
- npu_layer_store(&L, slot0): write the tiles once into slots slot0.. and keep them there
  - only if they fit (16 tiles = 1 KB). Returns the next free slot, or -1
  - then every npu_layer_run() only sends W_TILE: no WMEM writes per batch
  - the cloud model is 3 + 9 + 3 = 15 tiles, so all 3 layers stay resident (cloud_mask_init())

## Errors (STATUS bits, rtl/wb_npu.sv)
- npu_error_action(status) says what to do. Every action starts with CTRL[0] (clear)

| bit | meaning | action |
|---|---|---|
| [5] CFG_ERR, [8] TAG_ERR | TMR copy flipped, already repaired | clear |
| [12] RES_ERR | one result word / postproc copy bad | READ that row again (done inside npu_dense, up to NPU_REREAD_MAX) |
| [4] W_ERR, [6] BIAS_ERR, [9] ACC_ERR, [11] ARR_ERR | this layer's results are suspect | re-run the layer |
| [7] WMEM_ERR, [10] BUS_ERR | a stored weight flipped / a write went wrong (maybe into WMEM) | re-send tiles + re-run |
| NPU_FW_TIMEOUT | NPU stopped answering a poll | give up, caller resets the NPU |
| NPU_FW_DUP (WRCNT, 0x038) | the NPU executed a different number of writes than firmware issued: one ran twice (clock glitch) | re-run |
| NPU_FW_LOST ([13] ARMED read 0) | the NPU was reset mid-run (a glitch on its reset tree): registers and WMEM parity bits are gone | re-send tiles + re-run |
| [2] OVF | accumulator saturated: the data, not an upset | none (a re-run gives the same answer); reported |

- npu_layer_run_safe() / npu_dense_safe(): run, check, clear, re-send / re-run, at most max_tries runs
  - writes CTRL[2] (arm) before every run; any reset clears STATUS[13], so 0 after the run = NPU_FW_LOST
  - returns 0 = good, NPU_OVF = good but saturated, anything else = gave up
  - npu_log_t (optional) counts runs and re-reads and ORs every STATUS seen (telemetry)
- npu_mlp_classify(): every layer of an MLP, 16 pixels per batch, each layer through npu_layer_run_safe; argmax -> class

## Other
- We don't have a chip right now so we're faking it w/ NPU_HOST. Call Python -> cootb turns each test into a real bus cycle on the simulated chip. That's how we proved the C code works against the actual RTL design
