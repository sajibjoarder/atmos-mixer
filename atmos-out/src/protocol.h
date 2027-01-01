// Bytes exchanged with the helper. Little-endian. The Python side is
// mirrored in helper/atmos_helper/player.py.
#pragma once
#include <cstdint>

enum class Command : uint32_t { Audio = 0, Flush = 1, Hold = 2, Resume = 3 };

#pragma pack(push, 1)
struct BlockHeader {             // helper -> atmos-out
    uint32_t magic;              // "ATMX"
    Command command;
    uint32_t generation;
    uint32_t sequence;
    int64_t startSample;
    uint32_t frames;             // 1 to 512 for audio, otherwise 0
    uint32_t objects;            // 0 to 20
    uint32_t activeMask;         // bit n: object n is used
    uint32_t reserved;
};                               // then objects x (x, y, z) float32, then frames x (12 + objects) float32

struct Report {                  // atmos-out -> helper, about every 20 ms
    uint32_t magic;              // "ATMR"
    uint32_t generation;
    uint32_t bufferedFrames;
    uint32_t underruns;
    uint64_t playedFrames;
    uint32_t flags;              // 1: sounding, 2: device open
    uint32_t deviceObjects;
};
#pragma pack(pop)
static_assert(sizeof(BlockHeader) == 40 && sizeof(Report) == 32);

constexpr uint32_t kBlockMagic = 0x584D5441;
constexpr uint32_t kReportMagic = 0x524D5441;
