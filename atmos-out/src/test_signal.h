// Test sounds. No allocation or locks: safe on the audio thread.
#pragma once
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <numbers>

#include "layout.h"

inline float dbToGain(float db) { return std::pow(10.0f, db / 20.0f); }

// Raised-cosine fade in and out. Zero at both ends, so bursts never click.
inline float burstEnvelope(int64_t pos, int64_t length, int64_t fade) {
    if (pos < 0 || pos >= length) return 0.0f;
    const int64_t edge = std::min(pos, length - 1 - pos);
    if (edge >= fade) return 1.0f;
    return 0.5f - 0.5f * std::cos(std::numbers::pi_v<float> * static_cast<float>(edge) / static_cast<float>(fade));
}

// Band-limited noise, about 300 Hz to 6 kHz: easy to locate and free of bass.
class Noise {
public:
    float next() {
        state_ ^= state_ << 13;
        state_ ^= state_ >> 17;
        state_ ^= state_ << 5;
        const float white = static_cast<float>(static_cast<int32_t>(state_)) / 2147483648.0f;
        low_ += 0.544f * (white - low_);    // low-pass, 6 kHz
        base_ += 0.0385f * (low_ - base_);  // removed below 300 Hz
        return 2.5f * (low_ - base_);       // about 0 dB RMS relative to a full-scale sine
    }

private:
    uint32_t state_ = 0x9E3779B9;
    float low_ = 0, base_ = 0;
};
