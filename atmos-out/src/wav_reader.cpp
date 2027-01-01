#include "wav_reader.h"

#include <algorithm>
#include <cstring>
#include <filesystem>
#include <stdexcept>

WavReader::WavReader(const std::string& path) : file_(path, std::ios::binary) {
    auto fail = [&](const std::string& why) { throw std::runtime_error(path + ": " + why); };
    if (!file_) fail("cannot open this file.");
    char riff[12];
    if (!file_.read(riff, 12) || std::memcmp(riff, "RIFF", 4) || std::memcmp(riff + 8, "WAVE", 4)) fail("not a WAV file.");
    uint32_t rate = 0;
    for (;;) {
        char id[4];
        uint32_t size = 0;
        if (!file_.read(id, 4) || !file_.read(reinterpret_cast<char*>(&size), 4)) fail("no audio data found.");
        if (!std::memcmp(id, "data", 4)) {
            if (!channels_) fail("the format is missing.");
            frames_ = left_ = size / static_cast<uint32_t>(channels_ * bits_ / 8);
            break;
        }
        std::vector<char> chunk(size + (size & 1));
        if (size > 1 << 20 || !file_.read(chunk.data(), static_cast<std::streamsize>(chunk.size()))) fail("damaged header.");
        if (!std::memcmp(id, "fmt ", 4) && size >= 16) {
            uint16_t tag, channels, bits;
            std::memcpy(&tag, chunk.data(), 2);
            std::memcpy(&channels, chunk.data() + 2, 2);
            std::memcpy(&rate, chunk.data() + 4, 4);
            std::memcpy(&bits, chunk.data() + 14, 2);
            if (tag == 0xFFFE && size >= 26) std::memcpy(&tag, chunk.data() + 24, 2);
            channels_ = channels;
            bits_ = bits;
            isFloat_ = tag == 3;
            if (rate != 48000) fail("must be 48,000 Hz.");
            if (channels < 12 || channels > 32) fail("must have 12 to 32 channels.");
            if (!(isFloat_ ? bits == 32 : tag == 1 && (bits == 16 || bits == 24))) fail("unsupported sample format.");
        }
    }
    last_.resize(static_cast<size_t>(objects()) * 3);
    for (size_t i = 2; i < last_.size(); i += 3) last_[i] = -1.8f;  // front, until told otherwise
    if (objects()) {
        positions_.open(std::filesystem::path(path).replace_extension(".positions.txt"));
        if (!positions_) fail("the matching .positions.txt file is missing.");
    }
}

int WavReader::read(float* out, int frames) {
    const int n = static_cast<int>(std::min<uint64_t>(left_, static_cast<uint64_t>(frames)));
    const size_t samples = static_cast<size_t>(n) * channels_, bytes = samples * bits_ / 8;
    raw_.resize(bytes);
    if (!n || !file_.read(raw_.data(), static_cast<std::streamsize>(bytes))) return 0;
    left_ -= static_cast<uint64_t>(n);
    const auto* p = reinterpret_cast<const uint8_t*>(raw_.data());
    for (size_t i = 0; i < samples; ++i) {
        if (isFloat_) std::memcpy(out + i, p + 4 * i, 4);
        else if (bits_ == 16) out[i] = static_cast<float>(static_cast<int16_t>(p[2 * i] | p[2 * i + 1] << 8)) / 32768.0f;
        else out[i] = static_cast<float>(static_cast<int32_t>(static_cast<uint32_t>(p[3 * i]) << 8 | static_cast<uint32_t>(p[3 * i + 1]) << 16 |
                                                              static_cast<uint32_t>(p[3 * i + 2]) << 24)) / 2147483648.0f;
    }
    return n;
}

void WavReader::positions(float* xyz) {
    std::vector<float> next(last_.size());
    bool ok = true;
    for (float& v : next) ok = ok && static_cast<bool>(positions_ >> v);
    if (ok) last_ = next;
    std::copy(last_.begin(), last_.end(), xyz);
}
