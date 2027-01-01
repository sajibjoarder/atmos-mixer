// Plays blocks that another thread delivers. The audio thread never waits or allocates.
#pragma once
#include <atomic>
#include <cstdint>
#include <memory>

#include "spatial_player.h"

struct Block {
    uint32_t generation = 0;
    int frames = 0;
    int objects = 0;
    uint32_t activeMask = 0;
    Position position[kMaxObjects]{};
    float audio[kBlockFrames * (kBedChannels + kMaxObjects)]{};  // interleaved: bed, then `objects` channels
};

// Single-producer, single-consumer ring of blocks.
class BlockRing {
public:
    static constexpr uint32_t kSize = 256;  // 2.7 s
    Block* writeSlot() {
        const uint32_t w = write_.load(std::memory_order_relaxed);
        return w - read_.load(std::memory_order_acquire) == kSize ? nullptr : &blocks_[w % kSize];
    }
    void commit() { write_.fetch_add(1, std::memory_order_release); }
    const Block* front() const {
        const uint32_t r = read_.load(std::memory_order_relaxed);
        return r == write_.load(std::memory_order_acquire) ? nullptr : &blocks_[r % kSize];
    }
    void pop() { read_.fetch_add(1, std::memory_order_release); }
    uint32_t count() const { return write_.load(std::memory_order_acquire) - read_.load(std::memory_order_acquire); }

private:
    std::unique_ptr<Block[]> blocks_ = std::make_unique<Block[]>(kSize);
    std::atomic<uint32_t> write_{0}, read_{0};
};

class StreamSource : public AudioSource {
public:
    static constexpr int kFadeFrames = 960;   // 20 ms
    static constexpr uint32_t kLowBlocks = 2; // start fading before the ring runs dry
    explicit StreamSource(int objects, uint32_t prebufferBlocks) : objects_(objects), prebuffer_(prebufferBlocks) {}

    BlockRing ring;

    // Called by the delivering thread.
    void flush(uint32_t generation) { generation_ = generation; held_ = false; }
    void hold(bool on) { held_ = on; }
    void endOfStream() { ended_ = true; }

    // Status, readable from any thread.
    std::atomic<uint64_t> played{0};
    std::atomic<uint32_t> underruns{0};
    std::atomic<bool> playing{false};
    uint32_t bufferedFrames() const { return ring.count() * kBlockFrames; }
    uint32_t generation() const { return generation_; }

    void render(RenderBlock& out) override {
        int done = 0;
        while (done < out.frames) {
            const bool ended = ended_;
            const uint32_t generation = generation_;
            const Block* b = ring.front();
            const bool stale = b && b->generation != generation;

            if (gain_ == 0.0f) {  // silent: safe to drop, wait or restart
                if (stale) { ring.pop(); offset_ = 0; continue; }
                if (!b && ended) { finished_ = true; break; }
                if (held_ || !b || (!ended && !running_ && ring.count() < prebuffer_)) break;
                running_ = true;
                starved_ = false;
            }
            if (!b) {  // the end of the stream; otherwise the fade below finishes first
                gain_ = 0;
                running_ = false;
                if (!ended) ++underruns;
                continue;
            }
            const bool low = !ended && !stale && ring.count() <= kLowBlocks;
            if (low && !starved_ && !held_) { starved_ = true; ++underruns; }
            const float target = stale || held_ || starved_ ? 0.0f : 1.0f;

            const int n = std::min(out.frames - done, b->frames - offset_);
            const int channels = kBedChannels + b->objects;
            for (int i = 0; i < n; ++i) {
                if (gain_ < target) gain_ = std::min(target, gain_ + 1.0f / kFadeFrames);
                else if (gain_ > target) gain_ = std::max(target, gain_ - 1.0f / kFadeFrames);
                const float* frame = b->audio + static_cast<size_t>(offset_ + i) * channels;
                for (int c = 0; c < kBedChannels; ++c) out.bed[c][done + i] = gain_ * frame[c];
                for (int o = 0; o < std::min(b->objects, objects_); ++o)
                    if (b->activeMask >> o & 1) out.object[o][done + i] = gain_ * frame[kBedChannels + o];
            }
            for (int o = 0; o < std::min(b->objects, objects_); ++o) position_[o] = b->position[o];
            if (gain_ == 0.0f && starved_) running_ = false;
            played += static_cast<uint64_t>(n);
            done += n;
            offset_ += n;
            if (offset_ >= b->frames) { ring.pop(); offset_ = 0; }
        }
        for (int o = 0; o < objects_; ++o) out.position[o] = position_[o];
        playing = gain_ > 0;
    }
    bool finished() const override { return finished_; }
    int objectCount() const override { return objects_; }

private:
    int objects_;
    uint32_t prebuffer_;
    std::atomic<uint32_t> generation_{0};
    std::atomic<bool> held_{false}, ended_{false}, finished_{false};
    float gain_ = 0;
    int offset_ = 0;
    bool running_ = false, starved_ = false;
    Position position_[kMaxObjects]{};
};
