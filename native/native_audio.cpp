#include <foobar2000/SDK/foobar2000.h>

#include "native_audio.h"
#include "search.h"

#include <algorithm>
#include <cmath>
#include <fstream>
#include <locale>
#include <stdexcept>
#include <vector>

namespace fs = std::filesystem;

namespace sonic {
namespace {

constexpr double silence_peak = 1e-7;
constexpr double audible_peak = 1e-5;
constexpr size_t max_pcm_bytes = 64 * 1024 * 1024;
constexpr unsigned clip_seconds = 15;

std::string decode(const fs::path& request, abort_callback& abort) {
    std::ifstream source(request / L"request.txt", std::ios::binary);
    if (!source) throw std::runtime_error("Could not read the native decoder request.");
    std::string filename;
    std::getline(source, filename);
    if (filename.find('\0') != std::string::npos || !utf8_path(filename).is_absolute()) {
        throw std::runtime_error("The foobar2000 decoder requires an absolute file path.");
    }
    // Older engines send only the path. New engines also send the Opus output gain.
    double gain = 1.0;
    source.imbue(std::locale::classic());
    if (source.peek() != std::char_traits<char>::eof() &&
        (!(source >> gain) || !std::isfinite(gain) || gain <= 0)) {
        throw std::runtime_error("Invalid gain in the native decoder request.");
    }

    pfc::string8 canonical;
    filesystem::g_get_canonical_path(filename.c_str(), canonical);
    input_decoder::ptr input;
    input_entry::g_open_for_decoding(input, nullptr, canonical.c_str(), abort);
    input->initialize(0, input_flag_no_seeking | input_flag_no_looping, abort);
    audio_chunk_impl chunk;
    std::ofstream pcm;
    std::vector<float> converted;
    unsigned rate = 0, channels = 0;
    size_t written = 0, target = 0;
    bool has_samples = false;
    double peak = 0;
    const auto deadline = GetTickCount64() + 120000;
    while (input->run(chunk, abort)) {
        abort.check();
        if (GetTickCount64() >= deadline) throw std::runtime_error("foobar2000 decoding timed out.");
        if (chunk.is_empty()) continue;
        has_samples = true;
        const auto* samples = chunk.get_data();
        const auto sample_count = chunk.get_data_length();
        if (rate == 0) {
            double chunk_peak = 0;
            for (size_t i = 0; i < sample_count; ++i) {
                if (!std::isfinite(samples[i])) throw std::runtime_error("Non-finite PCM from foobar2000.");
                chunk_peak = std::max(chunk_peak, static_cast<double>(std::abs(samples[i])));
            }
            peak = std::max(peak, chunk_peak);
            if (peak * gain <= audible_peak) continue;
            // Start the fallback excerpt at the first audible block, including hidden tracks.
            rate = chunk.get_srate();
            channels = chunk.get_channels();
            if (rate > 1536000 || channels > 32) throw std::runtime_error("Unsupported foobar2000 PCM format.");
            target = std::min(max_pcm_bytes / sizeof(float), size_t(rate) * channels * clip_seconds);
            target -= target % channels;
            pcm.open(request / L"pcm.f32", std::ios::binary);
        }
        if (chunk.get_srate() != rate || chunk.get_channels() != channels) {
            throw std::runtime_error("The PCM format changed during the foobar2000 excerpt.");
        }
        const auto size = std::min(sample_count, target - written);
        converted.resize(size);
        std::transform(samples, samples + size, converted.begin(), [gain](audio_sample sample) {
            return static_cast<float>(sample * gain);
        });
        if (!std::all_of(converted.begin(), converted.end(), [](float value) { return std::isfinite(value); })) {
            throw std::runtime_error("Non-finite PCM from foobar2000.");
        }
        pcm.write(reinterpret_cast<const char*>(converted.data()), size * sizeof(float));
        if (!pcm) throw std::runtime_error("Could not write the foobar2000 excerpt.");
        written += size;
        if (written == target) break;
    }
    if (written) {
        pcm.close();
        if (!pcm) throw std::runtime_error("Could not finish the foobar2000 excerpt.");
        return "audio " + std::to_string(rate) + " " + std::to_string(channels);
    }
    if (has_samples && peak * gain <= silence_peak) return "silent";
    throw std::runtime_error(has_samples ? "No usable audio in the foobar2000 decode."
                                         : "foobar2000 decoded no audio samples.");
}

}

void serve_native_decode(const fs::path& directory, abort_callback& abort) {
    for (const auto& entry : fs::directory_iterator(directory)) {
        abort.check();
        const auto request = entry.path();
        const auto response = request / L"response.txt";
        std::error_code ignored;
        if (!fs::is_regular_file(request / L"request.txt", ignored) || fs::exists(response, ignored)) continue;
        std::string result;
        try {
            result = decode(request, abort);
        } catch (const exception_aborted&) {
            throw;
        } catch (const std::exception& error) {
            result = std::string("error ") + error.what();
        }
        const auto staged = request / L"reply.txt";
        std::ofstream out(staged, std::ios::binary);
        out << result;
        out.close();
        if (out) fs::rename(staged, response, ignored);
        // The native caller waits on Python, so service at most one request per poll.
        return;
    }
}

}
