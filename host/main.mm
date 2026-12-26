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
            !api->window || !api->ready || !api->shutdown || !api->suspend)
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

static void run() {
    const auto data = prepareData();
    SDL_SetHint(SDL_HINT_VIDEO_MAC_FULLSCREEN_SPACES, "0");
    SDL_SetHint(SDL_HINT_JOYSTICK_ALLOW_BACKGROUND_EVENTS, "1");
    if (SDL_Init(SDL_INIT_VIDEO | SDL_INIT_GAMECONTROLLER) != 0)
        throw std::runtime_error(SDL_GetError());

    Engine mk("libSpaghettiKart.dylib");
    Engine sm("libSM64.dylib");
    preload(sm, data);
    if (getenv("KART64X_TEST_PRELOAD")) return;
    mk.start({"SpaghettiKart"});
    if (!mk->activate || mk->activate() != KX_RUNNING)
        throw std::runtime_error("Could not activate MK64");
    fprintf(stderr, "[host] MK64 running with SM64 suspended\n");
    unsigned frames = 0;
    while (mk.tick() == KX_RUNNING) {
        if (getenv("KART64X_TEST_BOOT") && ++frames == 10) break;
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
