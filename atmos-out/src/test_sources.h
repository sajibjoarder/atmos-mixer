#pragma once
#include <array>
#include <atomic>

#include "spatial_player.h"
#include "test_signal.h"

// Plays one burst per bed channel, in order.
class BedTest : public AudioSource {
public:
    static constexpr int64_t kBurst = kSampleRate * 3 / 2, kGap = kSampleRate / 2, kFade = kSampleRate / 20;

    BedTest(int first, int last, float levelDb) : first_(first), last_(last), gain_(dbToGain(levelDb)) {}

    void render(RenderBlock& b) override {
        for (int i = 0; i < b.frames; ++i, ++sample_) {
            const int64_t step = sample_ / (kBurst + kGap), pos = sample_ % (kBurst + kGap);
            const int channel = first_ + static_cast<int>(step);
            if (channel > last_) { finished_ = true; return; }
            current = channel;
            const float envelope = gain_ * burstEnvelope(pos, kBurst, kFade);
            if (channel == kLfe) {
                // Playback systems usually add about 10 dB to LFE, so send 10 dB less.
                const float phase = static_cast<float>(pos % 960) / 960.0f;  // 50 Hz
                b.bed[channel][i] = 0.447f * envelope * std::sin(2 * std::numbers::pi_v<float> * phase);
            } else {
                b.bed[channel][i] = envelope * noise_.next();
            }
        }
    }
    bool finished() const override { return finished_; }
    int objectCount() const override { return 0; }

    std::atomic<int> current{-1};

private:
    int first_, last_;
    float gain_;
    int64_t sample_ = 0;
    Noise noise_;
    std::atomic<bool> finished_{false};
};

struct ObjectStep {
    const char* name;
    float azimuth, elevation, turn;  // turn: degrees travelled clockwise during the step
    int seconds;
};

constexpr std::array<ObjectStep, 11> kObjectSteps{{
    {"Front", 0, 0, 0, 2},
    {"Right", 90, 0, 0, 2},
    {"Behind", 180, 0, 0, 2},
    {"Left", -90, 0, 0, 2},
    {"Above, front left", -45, 45, 0, 2},
    {"Above, front right", 45, 45, 0, 2},
    {"Above, rear right", 135, 45, 0, 2},
    {"Above, rear left", -135, 45, 0, 2},
    {"Directly overhead", 0, 90, 0, 2},
    {"Circle at ear level: front, right, behind, left", 0, 0, 360, 12},
    {"Circle overhead: front, right, behind, left", 0, 45, 360, 12},
}};

inline Position stepPosition(const ObjectStep& s, float progress) { return fromAngles(s.azimuth + s.turn * progress, s.elevation); }

// Plays one dynamic object at fixed positions, then in two circles.
class ObjectTest : public AudioSource {
public:
    explicit ObjectTest(float levelDb) : gain_(dbToGain(levelDb)) {}

    void render(RenderBlock& b) override {
        if (step_ >= static_cast<int>(kObjectSteps.size())) { finished_ = true; return; }
        const ObjectStep& s = kObjectSteps[static_cast<size_t>(step_)];
        const int64_t length = static_cast<int64_t>(s.seconds) * kSampleRate, sound = length - kSampleRate / 2;
        current = step_;
        b.position[0] = stepPosition(s, std::min(1.0f, static_cast<float>(pos_) / static_cast<float>(sound)));
        // The position only changes between steps while the sound is silent.
        for (int i = 0; i < b.frames && pos_ < length; ++i, ++pos_) {
            const float v = gain_ * burstEnvelope(pos_, sound, kSampleRate / 20) * noise_.next();
            b.object[0][i] = v;
        }
        if (pos_ >= length) { pos_ = 0; ++step_; }
    }
    bool finished() const override { return finished_; }
    int objectCount() const override { return 1; }

    std::atomic<int> current{-1};

private:
    float gain_;
    int step_ = 0;
    int64_t pos_ = 0;
    Noise noise_;
    std::atomic<bool> finished_{false};
};
