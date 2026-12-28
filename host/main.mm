#import <Cocoa/Cocoa.h>
#include <SDL.h>
#include <dlfcn.h>
#include <filesystem>
#include <stdexcept>
#include <string>
#include <vector>
#include "engine.h"

namespace fs = std::filesystem;

class Engine {
    const Kart64xAPI *api;
    bool started = false;
    std::vector<std::string> args;
    std::vector<char *> argv;

public:
    explicit Engine(const char *library) {
        // Keep both images resident. Each owns static state and can start once.
        fs::path dir = NSBundle.mainBundle.privateFrameworksPath.fileSystemRepresentation;
        void *image = dlopen((dir / library).c_str(), RTLD_NOW | RTLD_LOCAL | RTLD_FIRST);
        if (!image) throw std::runtime_error(dlerror());
        auto get = reinterpret_cast<decltype(&Kart64xGetAPI)>(dlsym(image, "Kart64xGetAPI"));
        if (!get) throw std::runtime_error(dlerror());
        api = get();
        if (!api || api->abi != KART64X_ABI || !api->init || !api->tick ||
            !api->window || !api->ready || !api->shutdown || !api->suspend || !api->activate)
            throw std::runtime_error(std::string("Incompatible engine: ") + library);
    }
    Engine(const Engine &) = delete;
    Engine &operator=(const Engine &) = delete;
    ~Engine() { if (started) api->shutdown(); }

    void start(std::vector<std::string> options, void *window = nullptr) {
        args = std::move(options);
        for (auto &arg : args) argv.push_back(arg.data());
        argv.push_back(nullptr);
        if (api->init(static_cast<int>(args.size()), argv.data(), window) != KX_RUNNING)
            throw std::runtime_error("Could not initialize " + args.front());
        started = true;
        if (!api->window()) throw std::runtime_error("Missing game window");
    }
    const Kart64xAPI *operator->() const { return api; }
    int tick() {
        @autoreleasepool {
            if (int result = api->tick(); result != KX_ERROR) return result;
            throw std::runtime_error("Frame failed in " + args.front());
        }
    }
};

static fs::path prepareData() {
    fs::path resources = NSBundle.mainBundle.resourcePath.fileSystemRepresentation;
    const char *override = getenv("KART64X_DATA");
    fs::path data = override ? fs::absolute(override) :
        fs::path(NSHomeDirectory().fileSystemRepresentation) / "Library/Application Support/Kart64x";
    fs::create_directories(data / "MK64");
    fs::create_directories(data / "SM64");
    fs::copy_file(resources / "sm64.us.z64", data / "SM64/baserom.us.z64",
                  fs::copy_options::skip_existing);
    setenv("SHIP_HOME", (data / "MK64").c_str(), 1);
    setenv("KART64X_DOOR_SOUND", (resources / "sm64-door-open.wav").c_str(), 1);
    fs::current_path(data);
    return data;
}

static void preload(Engine &sm, const fs::path &data) {
    sm.start({"sm64coopdx", "--standby", "embedded", "--savepath", (data / "SM64").string(),
              "--configfile", "sm64config.txt", "--disable-mods", "--enable-mod", "kart64x"});
    const auto start = SDL_GetTicks64();
    while (!sm->ready()) {
        if (sm.tick() != KX_RUNNING || SDL_GetTicks64() - start > 60000)
            throw std::runtime_error("Castle preload interrupted or timed out");
    }
    sm->suspend();
}

// Both engines share one SDL event queue. SM64 drains it during preload, including
// the "added" events MK64 relies on to open gamepads that are already plugged in.
static void announceControllers() {
    const int joystickCount = SDL_NumJoysticks();
    for (int device = 0; device < joystickCount; device++) {
        if (!SDL_IsGameController(device)) continue;
        SDL_Event added = {};
        added.type = SDL_CONTROLLERDEVICEADDED;
        added.cdevice.which = device;
        if (SDL_PushEvent(&added) != 1) throw std::runtime_error(SDL_GetError());
        const char *name = SDL_GameControllerNameForIndex(device);
        fprintf(stderr, "[host] controller %d: %s\n", device, name ? name : "unnamed");
    }
}

static void run() {
    const auto data = prepareData();
    SDL_SetHint(SDL_HINT_VIDEO_MAC_FULLSCREEN_SPACES, "0");
    SDL_SetHint(SDL_HINT_JOYSTICK_ALLOW_BACKGROUND_EVENTS, "1");
    if (SDL_Init(SDL_INIT_VIDEO | SDL_INIT_GAMECONTROLLER) != 0)
        throw std::runtime_error(SDL_GetError());

    Engine sm("libSM64.dylib");
    preload(sm, data);
    if (getenv("KART64X_TEST_PRELOAD")) return;
    // SM64 owns the drawable. Its legacy GL context stays resident while MK64
    // renders through a separate core context. Destroy the borrower first.
    auto *window = static_cast<SDL_Window *>(sm->window());
    const auto castleContext = SDL_GL_GetCurrentContext();
    SDL_SetWindowTitle(window, "Kart64x");
    SDL_SetWindowResizable(window, SDL_FALSE);
    SDL_SetWindowBordered(window, SDL_FALSE);
    if (SDL_SetWindowFullscreen(window, SDL_WINDOW_FULLSCREEN_DESKTOP) != 0)
        throw std::runtime_error(SDL_GetError());
    Engine mk("libSpaghettiKart.dylib");
    mk.start({"SpaghettiKart"}, window);
    if (mk->window() != window)
        throw std::runtime_error("MK64 did not adopt the game window");
    if (mk->activate() != KX_RUNNING)
        throw std::runtime_error("Could not activate MK64");
    if (!castleContext || !SDL_GL_GetCurrentContext() ||
        SDL_GL_GetCurrentContext() == castleContext || SDL_GL_GetCurrentWindow() != window)
        throw std::runtime_error("MK64 did not activate a separate OpenGL context");
    announceControllers();
    SDL_ShowWindow(window);
    SDL_RaiseWindow(window);
    fprintf(stderr, "[host] MK64 running on window %u with SM64 suspended\n", SDL_GetWindowID(window));
    const bool testBoot = getenv("KART64X_TEST_BOOT") != nullptr;
    const bool testHandoff = getenv("KART64X_TEST_HANDOFF") != nullptr;
    unsigned frames = 0;
    for (;;) {
        int result = mk.tick();
        if (result == KX_QUIT) return;
        if (result == KX_SWITCH) break;
        if (testBoot && ++frames == 10) return;
    }

    // The outgoing engine has presented black and finished its audio frame.
    mk->suspend();
    if (sm->activate() != KX_RUNNING)
        throw std::runtime_error("Could not activate SM64");
    if (SDL_GL_GetCurrentWindow() != window || SDL_GL_GetCurrentContext() != castleContext)
        throw std::runtime_error("SM64 did not restore the castle OpenGL context");
    fprintf(stderr, "[host] SM64 active on window %u\n", SDL_GetWindowID(window));
    frames = 0;
    while (sm.tick() == KX_RUNNING) {
        if (testHandoff && ++frames == 100) {
            fprintf(stderr, "[host] handoff test complete\n");
            SDL_Event quit = {};
            quit.type = SDL_QUIT;
            if (SDL_PushEvent(&quit) != 1) throw std::runtime_error(SDL_GetError());
        }
    }
}

int main() {
    @autoreleasepool {
        int status = 0;
        try {
            run();
        } catch (const std::exception &error) {
            fprintf(stderr, "[host] %s\n", error.what());
            status = 1;
        }
        SDL_Quit();
        fflush(nullptr);
        // Upstream MK64 skips unordered static destructors after explicit shutdown.
        std::_Exit(status);
    }
}
