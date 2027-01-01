#pragma once
#include <cstdint>
#include <fstream>
#include <string>
#include <vector>

// Reads 48 kHz WAV files with 12 to 32 channels (16, 24-bit or float), plus object positions
// from "name.positions.txt": one line per 512 frames, x y z for each object.
class WavReader {
public:
    explicit WavReader(const std::string& path);
    int objects() const { return channels_ - 12; }
    double seconds() const { return static_cast<double>(frames_) / 48000.0; }
    int read(float* interleaved, int frames);           // returns frames read, 0 at the end
    void positions(float* xyz);                         // the next line; keeps the last one at the end

private:
    std::ifstream file_, positions_;
    int channels_ = 0, bits_ = 0;
    bool isFloat_ = false;
    uint64_t frames_ = 0, left_ = 0;
    std::vector<char> raw_;
    std::vector<float> last_;
};
