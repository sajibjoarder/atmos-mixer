#include <windows.h>

#include <atomic>
#include <cstdio>
#include <cstdlib>
#include <stdexcept>
#include <string>
#include <string_view>
#include <thread>
#include <vector>

#include "protocol.h"
#include "stream_source.h"
#include "test_sources.h"
#include "wav_reader.h"

static std::atomic<bool> g_stop{false};
static BOOL WINAPI onConsoleEvent(DWORD) {
    g_stop = true;
    return TRUE;
}

static const char* const kUsage =
    "atmos-out: plays spatial audio through Dolby Atmos\n\n"
    "  --info               show the output device and its spatial features\n"
    "  --test               play a sound through each of the 12 bed channels\n"
    "  --test --channel N   play one bed channel only (0 to 11)\n"
    "  --test-objects       play one sound around and above you\n"
    "  --wav FILE           play a 12 to 32 channel WAV made by the sound lab\n"
    "  --pipe               play live audio from the helper (started by the helper)\n"
    "  --level DB           test loudness, -80 to -12 (default -30)\n";

static double number(const char* text, double low, double high, const char* option) {
    char* end = nullptr;
    const double v = std::strtod(text, &end);
    if (end == text || *end || !(v >= low && v <= high))
        throw std::runtime_error(std::string(option) + " needs a number from " + std::to_string(static_cast<int>(low)) + " to " +
                                 std::to_string(static_cast<int>(high)) + ".");
    return v;
}

template <class Source>
struct Progress {
    Source& source;
    int shown = -1;
    static void tick(void* self) {
        auto& p = *static_cast<Progress*>(self);
        const int now = p.source.current;
        if (now == p.shown) return;
        p.shown = now;
        if constexpr (std::is_same_v<Source, BedTest>) std::printf("  %2d  %s\n", now, kBed[static_cast<size_t>(now)].name);
        else std::printf("  %s\n", kObjectSteps[static_cast<size_t>(now)].name);
        std::fflush(stdout);
    }
};

// Opens the default device and plays; reopens when the device changes.
static int playOnDevice(AudioSource& source, void (*tick)(void*), void* context, std::atomic<uint32_t>* deviceObjects = nullptr) {
    PlayStats stats;
    for (bool first = true;; first = false) {
        SpatialDevice device;
        try {
            device = openDefaultDevice();
        } catch (const std::exception&) {
            if (first) throw;
            tick(context);      // the device is still away: keep waiting
            if (g_stop || source.finished()) return 0;
            Sleep(500);
            continue;
        }
        if (!device.atmos) {
            std::fprintf(stderr, "Dolby Atmos is not active on '%s' (spatial format: %s).\n%s", device.name.c_str(),
                         device.spatialFormat.c_str(), kSpatialHelp);
            return 2;
        }
        std::fprintf(stderr, "Playing on %s (%s).\n", device.name.c_str(), device.spatialFormat.c_str());
        if (deviceObjects) *deviceObjects = device.maxObjects;
        const PlayResult result = play(device, source, g_stop, stats, tick, context);
        if (deviceObjects) *deviceObjects = 0;
        if (result != PlayResult::DeviceChanged) {
            std::fprintf(stderr, "%s %.1f s, %llu late, longest pass %.2f ms, %llu object passes in the bed\n",
                         result == PlayResult::Finished ? "Done." : "Stopped.", static_cast<double>(stats.frames) / kSampleRate,
                         stats.timeouts, stats.longestPassMs, stats.objectsInBed);
            return 0;
        }
        std::fprintf(stderr, "The output device changed. Reopening...\n");
        Sleep(500);
    }
}

template <class Source>
static int runTest(Source& source) {
    Progress<Source> progress{source};
    return playOnDevice(source, &Progress<Source>::tick, &progress);
}

static Block* waitForSlot(StreamSource& source) {
    for (;;) {
        if (g_stop || source.finished()) return nullptr;
        if (Block* b = source.ring.writeSlot()) return b;
        Sleep(5);
    }
}

static int runWav(const std::string& path) {
    WavReader wav(path);
    std::fprintf(stderr, "%s: %.1f s, 12 bed channels and %d objects. Ctrl+C stops.\n", path.c_str(), wav.seconds(), wav.objects());
    StreamSource source(wav.objects(), 20);
    std::thread reader([&] {
        while (Block* b = waitForSlot(source)) {
            b->generation = 0;
            b->objects = wav.objects();
            b->activeMask = (1u << b->objects) - 1;
            b->frames = wav.read(b->audio, kBlockFrames);
            if (!b->frames) break;
            wav.positions(&b->position[0].x);
            source.ring.commit();
        }
        source.endOfStream();
    });
    struct Join {
        std::thread& t;
        ~Join() { g_stop = true; t.join(); }
    } join{reader};
    return playOnDevice(source, [](void*) {}, nullptr);
}

static bool readAll(HANDLE h, void* data, size_t bytes) {
    auto* p = static_cast<char*>(data);
    while (bytes) {
        DWORD got = 0;
        if (!ReadFile(h, p, static_cast<DWORD>(bytes), &got, nullptr) || !got) return false;
        p += got;
        bytes -= got;
    }
    return true;
}

static void readPipe(StreamSource& source) {
    const HANDLE in = GetStdHandle(STD_INPUT_HANDLE);
    Block spare;
    BlockHeader h;
    while (readAll(in, &h, sizeof h)) {
        if (h.magic != kBlockMagic || h.frames > kBlockFrames || h.objects > kMaxObjects) {
            std::fprintf(stderr, "Error: damaged data from the helper.\n");
            break;
        }
        if (h.command == Command::Flush) source.flush(h.generation);
        else if (h.command == Command::Hold) source.hold(true);
        else if (h.command == Command::Resume) source.hold(false);
        if (h.command != Command::Audio || !h.frames) continue;

        // When the ring is full (held, or the device is away) wait, but keep commands flowing by
        // dropping audio only if it is already out of date.
        Block* b = h.generation == source.generation() ? waitForSlot(source) : &spare;
        if (!b) break;
        b->generation = h.generation;
        b->frames = static_cast<int>(h.frames);
        b->objects = static_cast<int>(h.objects);
        b->activeMask = h.activeMask;
        if (!readAll(in, b->position, h.objects * sizeof(Position)) ||
            !readAll(in, b->audio, size_t{h.frames} * (kBedChannels + h.objects) * sizeof(float)))
            break;
        if (b != &spare) source.ring.commit();
    }
    source.endOfStream();
}

struct PipeStatus {
    StreamSource& source;
    std::atomic<uint32_t> deviceObjects{0};
    static void send(void* self) {
        auto& s = *static_cast<PipeStatus*>(self);
        const uint32_t objects = s.deviceObjects;
        const Report r{kReportMagic, s.source.generation(), s.source.bufferedFrames(), s.source.underruns, s.source.played,
                       (s.source.playing ? 1u : 0u) | (objects ? 2u : 0u), objects};
        DWORD sent = 0;
        if (!WriteFile(GetStdHandle(STD_OUTPUT_HANDLE), &r, sizeof r, &sent, nullptr)) g_stop = true;  // the helper is gone
    }
};

static int runPipe() {
    auto source = std::make_unique<StreamSource>(kMaxObjects, 12);
    PipeStatus status{*source};
    std::thread reader(readPipe, std::ref(*source));
    int code = 1;
    try {
        code = playOnDevice(*source, &PipeStatus::send, &status, &status.deviceObjects);
    } catch (const std::exception& e) {
        std::fprintf(stderr, "Error: %s\n", e.what());
    }
    std::fflush(stderr);
    ExitProcess(static_cast<UINT>(code));  // the reader may be blocked on stdin
}

// For automated tests: pipe data in, rendered 32-channel float audio out, without a device.
static int runDecode() {
    auto source = std::make_unique<StreamSource>(kMaxObjects, 1);
    std::thread reader(readPipe, std::ref(*source));
    constexpr int frames = 480, channels = kBedChannels + kMaxObjects;
    std::vector<float> planar(frames * channels), mixed(frames * channels);
    const HANDLE out = GetStdHandle(STD_OUTPUT_HANDLE);
    while (!source->finished()) {
        if (source->ring.count() < 8 && !g_stop) Sleep(1);
        RenderBlock b;
        b.frames = frames;
        std::fill(planar.begin(), planar.end(), 0.0f);
        for (int c = 0; c < channels; ++c) (c < kBedChannels ? b.bed[c] : b.object[c - kBedChannels]) = &planar[static_cast<size_t>(c) * frames];
        source->render(b);
        for (int f = 0; f < frames; ++f)
            for (int c = 0; c < channels; ++c) mixed[static_cast<size_t>(f) * channels + c] = planar[static_cast<size_t>(c) * frames + f];
        DWORD sent = 0;
        WriteFile(out, mixed.data(), static_cast<DWORD>(mixed.size() * 4), &sent, nullptr);
    }
    reader.join();
    return 0;
}

int main(int argc, char** argv) {
    SetConsoleOutputCP(CP_UTF8);
    SetConsoleCtrlHandler(onConsoleEvent, TRUE);
    try {
        std::string mode, file;
        int channel = -1;
        float level = -30;
        for (int i = 1; i < argc; ++i) {
            const std::string_view a = argv[i];
            if (a == "--info" || a == "--test" || a == "--test-objects" || a == "--wav" || a == "--pipe" || a == "--decode") {
                if (!mode.empty()) throw std::runtime_error("Choose one mode only.");
                mode = a;
                if (a == "--wav") {
                    if (i + 1 >= argc) throw std::runtime_error("--wav needs a file name.");
                    file = argv[++i];
                }
            } else if (a == "--channel" && i + 1 < argc) channel = static_cast<int>(number(argv[++i], 0, kBedChannels - 1, "--channel"));
            else if (a == "--level" && i + 1 < argc) level = static_cast<float>(number(argv[++i], -80, -12, "--level"));
            else throw std::runtime_error("Unknown or incomplete option: " + std::string(a) + "\n\n" + kUsage);
        }
        if (mode.empty()) {
            std::printf("%s", kUsage);
            return 1;
        }
        if (channel >= 0 && mode != "--test") throw std::runtime_error("--channel only works with --test.");

        const HRESULT hr = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
        if (FAILED(hr)) throw std::runtime_error("Could not start COM (" + hresultText(hr) + ").");
        if (mode == "--info") {
            printInfo(openDefaultDevice());
            return 0;
        }
        if (mode == "--wav") return runWav(file);
        if (mode == "--pipe") return runPipe();
        if (mode == "--decode") return runDecode();
        if (mode == "--test") {
            BedTest test(channel < 0 ? 0 : channel, channel < 0 ? kBedChannels - 1 : channel, level);
            return runTest(test);
        }
        ObjectTest test(level);
        return runTest(test);
    } catch (const std::exception& e) {
        std::fprintf(stderr, "Error: %s\n", e.what());
        return 1;
    }
}
