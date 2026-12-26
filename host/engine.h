#pragma once
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define KART64X_ABI 1
enum { KX_RUNNING = 0, KX_SWITCH = 1, KX_QUIT = 2, KX_ERROR = -1 };

typedef struct {
    uint32_t abi;
    int (*init)(int argc, char **argv, void *shared_window); // 0 on success
    int (*tick)(void); // KX_* result, including during preloading
    int (*ready)(void); // nonzero once preloaded
    void *(*window)(void); // SDL_Window *
    void (*suspend)(void);
    int (*activate)(void); // 0 on success
    void (*shutdown)(void);
} Kart64xAPI;

__attribute__((visibility("default"))) const Kart64xAPI *Kart64xGetAPI(void);

#ifdef __cplusplus
}
#endif
