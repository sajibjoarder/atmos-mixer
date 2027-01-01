// The one C++ definition of the bed order and the position convention.
// Must match helper/ (Python).
#pragma once
#include <windows.h>
#include <spatialaudioclient.h>

#include <array>
#include <cmath>
#include <numbers>

constexpr int kSampleRate = 48000;

struct BedChannel {
    const char* name;
    AudioObjectType type;
};

constexpr int kBedChannels = 12;
constexpr int kLfe = 3;
constexpr std::array<BedChannel, kBedChannels> kBed{{
    {"Front left", AudioObjectType_FrontLeft},
    {"Front right", AudioObjectType_FrontRight},
    {"Centre", AudioObjectType_FrontCenter},
    {"LFE (subwoofer)", AudioObjectType_LowFrequency},
    {"Side left", AudioObjectType_SideLeft},
    {"Side right", AudioObjectType_SideRight},
    {"Rear left", AudioObjectType_BackLeft},
    {"Rear right", AudioObjectType_BackRight},
    {"Top front left", AudioObjectType_TopFrontLeft},
    {"Top front right", AudioObjectType_TopFrontRight},
    {"Top rear left", AudioObjectType_TopBackLeft},
    {"Top rear right", AudioObjectType_TopBackRight},
}};

constexpr AudioObjectType bedMask() {
    unsigned mask = 0;
    for (const auto& c : kBed) mask |= static_cast<unsigned>(c.type);
    return static_cast<AudioObjectType>(mask);
}

constexpr int kMaxObjects = 20;
constexpr int kBlockFrames = 512;  // must match STEP in helper/atmos_helper/layout.py

// Metres, listener at the origin: +x right, +y up, -z front.
struct Position {
    float x = 0, y = 0, z = -1;
};

// Windows places its own ear-level side speakers 1.83 m away and the top speakers 1.75 m away.
constexpr float kObjectDistance = 1.8f;

// Azimuth: 0 front, positive right, 180 behind. Elevation: 0 ear level, 90 overhead.
inline Position fromAngles(float azimuthDeg, float elevationDeg, float distance = kObjectDistance) {
    constexpr float rad = std::numbers::pi_v<float> / 180.0f;
    const float az = azimuthDeg * rad, el = elevationDeg * rad;
    return {distance * std::cos(el) * std::sin(az), distance * std::sin(el),
            -distance * std::cos(el) * std::cos(az)};
}
