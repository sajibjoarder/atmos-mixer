// Tests that need no audio device.
#include <cstdio>
#include <cstring>
#include <memory>
#include <vector>

#include "bed_pan.h"
#include "stream_source.h"
#include "test_sources.h"

static int failures = 0;
#define CHECK(c) \
    do { if (!(c)) { ++failures; std::printf("FAILED line %d: %s\n", __LINE__, #c); } } while (0)
static bool isNear(float a, float b, float tolerance = 1e-5f) { return std::abs(a - b) <= tolerance; }

static void bedOrder() {
    // Written out separately from layout.h on purpose: this is the order that Windows expects.
    const AudioObjectType expected[] = {
        AudioObjectType_FrontLeft, AudioObjectType_FrontRight, AudioObjectType_FrontCenter, AudioObjectType_LowFrequency,
        AudioObjectType_SideLeft, AudioObjectType_SideRight, AudioObjectType_BackLeft, AudioObjectType_BackRight,
        AudioObjectType_TopFrontLeft, AudioObjectType_TopFrontRight, AudioObjectType_TopBackLeft, AudioObjectType_TopBackRight};
    CHECK(std::size(expected) == kBed.size());
    for (size_t i = 0; i < kBed.size(); ++i) CHECK(kBed[i].type == expected[i]);
    CHECK(static_cast<unsigned>(bedMask()) == 0x1FFEu);
}

static void directions() {
    auto is = [](Position p, float x, float y, float z) { return isNear(p.x, x) && isNear(p.y, y) && isNear(p.z, z); };
    CHECK(is(fromAngles(0, 0, 1), 0, 0, -1));     // front
    CHECK(is(fromAngles(90, 0, 1), 1, 0, 0));     // right
    CHECK(is(fromAngles(180, 0, 1), 0, 0, 1));    // behind
    CHECK(is(fromAngles(-90, 0, 1), -1, 0, 0));   // left
    CHECK(is(fromAngles(0, 90, 1), 0, 1, 0));     // overhead
    const Position p = fromAngles(-135, 45);   // above, rear left
    CHECK(p.x < 0 && p.y > 0 && p.z > 0);
}

struct Buffers {
    std::vector<std::vector<float>> data{kBedChannels + kMaxObjects, std::vector<float>(480)};
    RenderBlock next() {
        RenderBlock b;
        b.frames = 480;
        for (auto& d : data) std::fill(d.begin(), d.end(), 0.0f);
        for (size_t i = 0; i < kBedChannels; ++i) b.bed[i] = data[i].data();
        for (size_t i = 0; i < kMaxObjects; ++i) b.object[i] = data[kBedChannels + i].data();
        return b;
    }
};

static void bedTestPlaysOneChannelAtATime() {
    BedTest test(0, kBedChannels - 1, -30);
    Buffers buffers;
    double energy[kBedChannels]{};
    float peak = 0;
    int64_t frame = 0;
    while (!test.finished() && frame < 60 * kSampleRate) {
        RenderBlock b = buffers.next();
        test.render(b);
        for (int i = 0; i < b.frames; ++i, ++frame) {
            const int64_t expected = frame / (BedTest::kBurst + BedTest::kGap);
            for (int c = 0; c < kBedChannels; ++c) {
                const float v = b.bed[c][i];
                if (v != 0.0f && c != expected) { CHECK(!"sound in the wrong channel"); return; }
                energy[c] += static_cast<double>(v) * v;
                peak = std::max(peak, std::abs(v));
            }
        }
    }
    CHECK(test.finished());
    for (double e : energy) CHECK(e > 0);
    CHECK(peak < 0.25f);  // stays quiet and far from clipping
    const double rms = 10 * std::log10(energy[0] / BedTest::kBurst);
    std::printf("bed noise level: %.1f dBFS RMS, peak %.3f\n", rms, peak);
    CHECK(rms > -36 && rms < -27);
}

static void objectTestMovesSmoothly() {
    ObjectTest test(-30);
    Buffers buffers;
    Position last{};
    bool lastSilent = true;
    int passes = 0;
    while (!test.finished() && passes++ < 6000) {
        RenderBlock b = buffers.next();
        test.render(b);
        if (test.finished()) break;
        float peak = 0;
        for (int i = 0; i < b.frames; ++i) peak = std::max(peak, std::abs(b.object[0][i]));
        const Position p = b.position[0];
        const float moved = std::hypot(p.x - last.x, p.y - last.y, p.z - last.z);
        if (!lastSilent) CHECK(moved < 0.02f);  // no jump while sounding
        CHECK(isNear(std::hypot(p.x, p.y, p.z), kObjectDistance, 1e-4f));
        last = p;
        lastSilent = peak == 0;
    }
    CHECK(test.finished());
    const ObjectStep& circle = kObjectSteps[9];
    CHECK(stepPosition(circle, 0.25f).x > 0.99f * kObjectDistance);   // clockwise: right comes first
    CHECK(stepPosition(circle, 0.75f).x < -0.99f * kObjectDistance);
}

static void bedFallback() {
    for (int c = 0; c < kBedChannels; ++c) {
        if (c == kLfe) continue;
        float g[kBedChannels];
        bedGains(kBedPosition[c], g);
        CHECK(std::max_element(std::begin(g), std::end(g)) - std::begin(g) == c);  // loudest in its own direction
    }
    for (int az = -180; az < 180; az += 7)
        for (int el = 0; el <= 90; el += 9) {
            float g[kBedChannels], power = 0;
            bedGains(fromAngles(static_cast<float>(az), static_cast<float>(el)), g);
            for (float v : g) power += v * v;
            CHECK(isNear(power, 1.0f, 1e-3f));
            CHECK(g[kLfe] == 0);
        }
}

// Feeds a constant level and watches the output: it must never step by more than the fade allows.
struct StreamRig {
    StreamSource source{kMaxObjects, 4};
    Buffers buffers;
    float last = 0, largestStep = 0;
    uint32_t generation = 0;
    void feed(int blocks, float value) {
        for (int i = 0; i < blocks; ++i) {
            Block* b = source.ring.writeSlot();
            CHECK(b != nullptr);
            b->generation = generation;
            b->frames = kBlockFrames;
            b->objects = 2;
            b->activeMask = 3;
            b->position[1] = {1, 0, 0};
            for (float& v : b->audio) v = value;
            source.ring.commit();
        }
    }
    float run(int passes) {
        for (int p = 0; p < passes; ++p) {
            RenderBlock b = buffers.next();
            source.render(b);
            for (int i = 0; i < b.frames; ++i) {
                largestStep = std::max(largestStep, std::abs(b.bed[0][i] - last));
                CHECK(b.bed[0][i] == b.object[1][i]);
                last = b.bed[0][i];
            }
        }
        return last;
    }
};

static void streamControls() {
    auto rig = std::make_unique<StreamRig>();
    auto& r = *rig;
    r.feed(3, 1);
    CHECK(r.run(3) == 0);                       // waits for the prebuffer
    r.feed(60, 1);
    CHECK(r.run(10) == 1);
    r.source.hold(true);
    CHECK(r.run(3) == 0);                       // pause: silent within 30 ms
    const uint32_t kept = r.source.ring.count();
    r.run(20);
    CHECK(r.source.ring.count() == kept);       // and nothing is lost
    r.source.hold(false);
    CHECK(r.run(4) == 1);
    r.source.flush(++r.generation);
    r.feed(40, 0.5f);
    CHECK(r.run(3) < 0.5f);                     // seek: old sound fades within 30 ms
    CHECK(r.run(4) == 0.5f);                    // then only new sound
    CHECK(r.source.underruns == 0);
    CHECK(r.run(60) == 0);                      // running dry fades out, once
    CHECK(r.source.underruns == 1);
    r.feed(30, 1);
    CHECK(r.run(5) == 1);                       // and recovers
    r.source.endOfStream();
    r.run(60);
    CHECK(r.source.finished());
    CHECK(r.source.underruns == 1);
    std::printf("largest step during controls: %.5f\n", r.largestStep);
}

static void streamNeverClicks() {
    auto rig = std::make_unique<StreamRig>();
    auto& r = *rig;
    r.feed(40, 1);
    r.run(10);
    r.source.hold(true);
    r.run(10);
    r.source.hold(false);
    r.run(10);
    r.source.flush(++r.generation);
    r.run(10);
    r.feed(20, 1);
    r.run(60);  // includes running dry
    CHECK(r.largestStep < 0.0011f);
}

int main() {
    bedFallback();
    streamControls();
    streamNeverClicks();
    bedOrder();
    directions();
    bedTestPlaysOneChannelAtATime();
    objectTestMovesSmoothly();
    std::printf(failures ? "%d check(s) failed\n" : "All tests passed\n", failures);
    return failures ? 1 : 0;
}
