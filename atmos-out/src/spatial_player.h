#pragma once
#include <atomic>
#include <cstdint>

#include "device_info.h"
#include "layout.h"

// One render pass. All buffers exist and start as silence. Objects that the device cannot
// play are panned into the bed by the player.
struct RenderBlock {
    int frames = 0;
    float* bed[kBedChannels]{};
    float* object[kMaxObjects]{};
    Position position[kMaxObjects]{};
};

// Called on the audio thread: no locks, allocation, file access or logging.
class AudioSource {
public:
    virtual ~AudioSource() = default;
    virtual void render(RenderBlock& block) = 0;
    virtual bool finished() const = 0;
    virtual int objectCount() const = 0;
};

struct PlayStats {
    uint64_t passes = 0;
    uint64_t frames = 0;
    uint64_t timeouts = 0;
    uint64_t objectsInBed = 0;  // object passes that had to use the bed
    double longestPassMs = 0;
};

enum class PlayResult { Finished, Stopped, DeviceChanged };

// Plays until the source finishes, `stop` is set, or the device changes.
// `onTick` runs on the calling thread about every 20 ms, for printing.
PlayResult play(SpatialDevice& device, AudioSource& source, const std::atomic<bool>& stop, PlayStats& stats,
                void (*onTick)(void*), void* context);
