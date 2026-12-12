#pragma once

#include <freerdp/types.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct YcnAvc444Gpu YcnAvc444Gpu;

YcnAvc444Gpu* ycn_avc444_gpu_new(void);
void ycn_avc444_gpu_retain(YcnAvc444Gpu* gpu);
void ycn_avc444_gpu_release(YcnAvc444Gpu* gpu);
void ycn_avc444_gpu_reset(YcnAvc444Gpu* gpu);
void ycn_avc444_gpu_disable(YcnAvc444Gpu* gpu);
void ycn_avc444_gpu_finish_fallback(YcnAvc444Gpu* gpu);
BOOL ycn_avc444_gpu_active(YcnAvc444Gpu* gpu);
BOOL ycn_avc444_gpu_enabled(YcnAvc444Gpu* gpu);
BOOL ycn_avc444_gpu_take_refresh(YcnAvc444Gpu* gpu);
BOOL ycn_avc444_gpu_update(YcnAvc444Gpu* gpu, void* texture, UINT32 slice,
                           UINT32 frame_width, UINT32 frame_height, UINT32 width, UINT32 height,
                           UINT32 codec, BOOL chroma, const RECTANGLE_16* rects, UINT32 count);
void ycn_avc444_gpu_update_error(YcnAvc444Gpu* gpu, char* error, size_t size);
BOOL ycn_avc444_gpu_publish(YcnAvc444Gpu* gpu);
BOOL ycn_avc444_gpu_copy(YcnAvc444Gpu* gpu, BYTE* pixels, UINT32 stride, UINT32 width, UINT32 height);
int ycn_avc444_gpu_present(YcnAvc444Gpu* gpu, void** presenter, void** swap_chain,
                            UINT32* width, UINT32* height);
void ycn_avc444_gpu_free_presenter(void* presenter);

#ifdef __cplusplus
}
#endif
