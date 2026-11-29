// Sentinel-2 cloud mask on the NPU (docs/models.md): per pixel, 16 int8
// features in, class out (0 clear, 1 cloud, 2 shadow).
#ifndef CLOUD_MASK_H
#define CLOUD_MASK_H

#include "npu.h"

#define CLOUD_MASK_TRIES 3                 // runs per layer before giving up

// Store every layer's weights in the WMEM buffer once (all 15 tiles fit).
// Call again after an NPU reset. Returns the number of tiles stored, or -1 if
// some layer did not fit (all layers are then streamed on every call: slower,
// same result).
int cloud_mask_init(void);

// n_px pixels (n_px x 16 int8, row-major) -> pred[n_px]. Returns 0 (or NPU_OVF)
// when every result is good; anything else = gave up (see npu_layer_run_safe).
// log may be NULL.
uint32_t cloud_mask(const int8_t *x, int n_px, uint8_t *pred, npu_log_t *log);

#endif
