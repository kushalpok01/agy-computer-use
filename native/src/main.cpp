#include "config.hpp"
#include "lock.hpp"
#include "server.hpp"

#include <fcntl.h>
#include <io.h>

#include <cstdio>
#include <iostream>
#include <string>

int main(int argc, char** argv) {
    // CRITICAL: binary mode for stdio so JSON-RPC framing is never corrupted by CRLF translation.
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);

    std::string config_path;
    bool force_dry_run = false;

    for (int i = 1; i < argc; ++i) {
        std::string arg = argv[i];
        if (arg == "--dry-run") {
            force_dry_run = true;
        } else if (arg == "--config") {
            if (i + 1 >= argc) {
                std::cerr << "Error: --config requires a path argument\n";
                return 2;
            }
            config_path = argv[++i];
        } else if (arg == "--help" || arg == "-h") {
            std::cerr << "Usage: agy-computer-use [--config <path>] [--dry-run]\n";
            return 0;
        } else {
            std::cerr << "Error: unknown argument: " << arg << "\n";
            return 2;
        }
    }

    agy::AppConfig cfg = agy::load_config(config_path);
    if (force_dry_run) {
        cfg.input.dry_run = true;
    }

    agy::ServiceDependencies deps;
    deps.release_hardware_inputs = !cfg.input.dry_run && cfg.input.allow_unapproved;

    agy::ComputerUseService service(cfg, std::move(deps));

    try {
        service.session_lock().acquire();
    } catch (const agy::SessionLockHeldError& exc) {
        std::cerr << "[ERROR] Cannot start server: " << exc.what() << "\n";
        agy::write_startup_diagnostics(service, "refused", exc.what());
        return 1;
    }

    agy::write_startup_diagnostics(service, "acquired");
    service.killswitch().start();

    int exit_code = 0;
    try {
        service.run_stdio_loop(std::cin, std::cout);
    } catch (const std::exception& exc) {
        std::cerr << "[ERROR] Unhandled server exception: " << exc.what() << "\n";
        exit_code = 1;
    }

    service.killswitch().stop();
    service.window_isolator().restore_hidden_windows(!cfg.input.dry_run);
    service.session_lock().release();
    return exit_code;
}
