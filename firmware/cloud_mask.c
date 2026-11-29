// Sentinel-2 cloud mask: the exported model (cloud_model.h, made by
// gen_model.py from tb/vectors/cloud_mlp.json) run through npu_mlp_classify.
#include "cloud_mask.h"
#include "cloud_model.h"

// ping-pong hidden activations for one batch of 16 pixels, and its logits
static int8_t  scratch[2 * NPU_N * CLOUD_MAX_HID];     // 1,536 bytes
static int32_t logits[NPU_N * CLOUD_N_CLASS];          //   192 bytes

int cloud_mask_init(void) {
    int slot = 0;
    for (int l = 0; l < CLOUD_N_LAYERS; l++) {
        int next = npu_layer_store(&cloud_layers[l], slot);
        if (next < 0) {                    // streamed layers reuse slot 0 up: none may be resident
            for (int i = 0; i < CLOUD_N_LAYERS; i++) cloud_layers[i].slot = -1;
            return -1;
        }
        slot = next;
    }
    return slot;
}

uint32_t cloud_mask(const int8_t *x, int n_px, uint8_t *pred, npu_log_t *log) {
    return npu_mlp_classify(cloud_layers, CLOUD_N_LAYERS, x, n_px, pred,
                            scratch, logits, CLOUD_MASK_TRIES, log);
}
