// Plays an object through the bed when the device has no free dynamic object.
#pragma once
#include <algorithm>
#include <cmath>

#include "spatial_player.h"

constexpr int kMaxPassFrames = 4096;

// Directions Windows reports for its own bed channels (metres). LFE is never used.
constexpr Position kBedPosition[kBedChannels] = {
    {-1.22f, 0, -2.50f}, {1.22f, 0, -2.50f}, {0, 0, -2.50f}, {0, 0, 0},
    {-1.83f, 0, 0}, {1.83f, 0, 0}, {-1.17f, 0, 1.52f}, {1.17f, 0, 1.52f},
    {-0.88f, 1.24f, -0.88f}, {0.88f, 1.24f, -0.88f}, {-0.88f, 1.24f, 0.88f}, {0.88f, 1.24f, 0.88f}};

// Constant power: the squares of the gains always sum to 1.
inline void bedGains(Position p, float (&gain)[kBedChannels]) {
    const float length = std::max(1e-6f, std::sqrt(p.x * p.x + p.y * p.y + p.z * p.z));
    float power = 0;
    for (int c = 0; c < kBedChannels; ++c) {
        gain[c] = 0;
        if (c == kLfe) continue;
        const Position& b = kBedPosition[c];
        const float d = (p.x * b.x + p.y * b.y + p.z * b.z) / (length * std::sqrt(b.x * b.x + b.y * b.y + b.z * b.z));
        if (d <= 0) continue;
        const float d2 = d * d, d4 = d2 * d2;
        gain[c] = d4 * d4 * d4;  // narrow enough to keep a clear direction
        power += gain[c] * gain[c];
    }
    const float scale = 1.0f / std::sqrt(std::max(power, 1e-12f));
    for (float& g : gain) g *= scale;
}

inline void addToBed(const float* in, Position p, float from, float to, RenderBlock& block) {
    float gain[kBedChannels];
    bedGains(p, gain);
    for (int c = 0; c < kBedChannels; ++c) {
        if (gain[c] < 1e-4f) continue;
        for (int f = 0; f < block.frames; ++f)
            block.bed[c][f] += in[f] * gain[c] * (from + (to - from) * static_cast<float>(f + 1) / static_cast<float>(block.frames));
    }
}
