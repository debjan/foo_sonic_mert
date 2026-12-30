#include "search.h"

#include <windows.h>
#include <objbase.h>

#include <cmath>
#include <fstream>
#include <iomanip>
#include <limits>
#include <locale>
#include <sstream>
#include <stdexcept>
#include <string_view>
#include <system_error>

namespace fs = std::filesystem;

namespace sonic {
namespace {

fs::path extended_windows_path(const fs::path& path) {
    if (path.native().size() < MAX_PATH || !path.is_absolute() ||
        path.native().starts_with(LR"(\\?\)") || path.native().starts_with(LR"(\\.\)")) {
        return path;
    }
    // An extended path works even when the host executable has no longPathAware manifest.
    const auto normal = path.lexically_normal().make_preferred().native();
    if (normal.starts_with(LR"(\\)")) return fs::path(LR"(\\?\UNC\)" + normal.substr(2));
    return fs::path(LR"(\\?\)" + normal);
}

class Handle {
public:
    explicit Handle(HANDLE value) : value_(value) {}
    ~Handle() { if (value_) CloseHandle(value_); }
    Handle(const Handle&) = delete;
    Handle& operator=(const Handle&) = delete;
    HANDLE get() const { return value_; }
private:
    HANDLE value_;
};

[[noreturn]] void fail_windows(const char* operation) {
    throw std::system_error(static_cast<int>(GetLastError()), std::system_category(), operation);
}

class BackendFiles {
public:
    explicit BackendFiles(const wchar_t* output_name) {
        GUID id{};
        wchar_t suffix[40]{};
        if (FAILED(CoCreateGuid(&id)) || !StringFromGUID2(id, suffix, 40)) {
            throw std::runtime_error("Could not reserve a temporary Foo Sonic MERT directory.");
        }
        const auto directory = fs::temp_directory_path() / (std::wstring(L"foo_sonic_mert-") + suffix);
        manifest = directory / L"library.txt";
        seeds = directory / L"seeds.txt";
        durations = directory / L"durations.txt";
        tags = directory / L"tags.txt";
        decode = directory / L"native-decode";
        output = directory / output_name;
        log = directory / L"backend.log";
        if (!fs::create_directory(directory)) {
            throw std::runtime_error("Could not create a temporary Foo Sonic MERT directory.");
        }
    }

    ~BackendFiles() {
        std::error_code ignored;
        fs::remove(manifest, ignored);
        fs::remove(seeds, ignored);
        fs::remove(durations, ignored);
        fs::remove(tags, ignored);
        fs::remove_all(decode, ignored);
        fs::remove(output, ignored);
        fs::remove(log, ignored);
        fs::remove(output.parent_path(), ignored);
    }

    fs::path manifest;
    fs::path seeds;
    fs::path durations;
    fs::path tags;
    fs::path decode;
    fs::path output;
    fs::path log;
};

class BackendLog {
public:
    explicit BackendLog(const fs::path& path) : path_(path) {}

    void poll(const std::function<void(const std::string&)>& update, bool force = false) {
        const auto now = GetTickCount64();
        if (!force && now < next_read_) return;
        next_read_ = now + 750;
        std::ifstream log(path_, std::ios::binary);
        log.seekg(offset_);
        std::string line;
        while (std::getline(log, line) && !log.eof()) {
            offset_ += static_cast<std::streamoff>(line.size()) + 1;
            update(line);
        }
    }

private:
    const fs::path& path_;
    std::streamoff offset_ = 0;
    ULONGLONG next_read_ = 0;
};

void report_search_progress(const std::string& line, const SearchProgress& report) {
    constexpr std::string_view prefix = "Search progress ";
    if (report && line.starts_with(prefix)) report(line.substr(prefix.size()));
}

void report_analysis_device(const std::string& line, const DeviceReport& report) {
    constexpr std::string_view prefix = "Analysis device ";
    if (report && line.starts_with(prefix)) report(line.substr(prefix.size()));
}

void append_device_option(std::vector<std::wstring>& options, const std::wstring& device) {
    if (device.empty()) return;
    options.emplace_back(L"--device");
    options.push_back(device);
}

std::wstring quote_argument(const std::wstring& value) {
    std::wstring quoted = L"\"";
    size_t backslashes = 0;
    for (const wchar_t ch : value) {
        if (ch == L'\\') {
            ++backslashes;
            continue;
        }
        quoted.append(ch == L'"' ? backslashes * 2 + 1 : backslashes, L'\\');
        quoted.push_back(ch);
        backslashes = 0;
    }
    quoted.append(backslashes * 2, L'\\');
    quoted.push_back(L'"');
    return quoted;
}

void run_backend(const fs::path& python, const fs::path& root, const fs::path& database,
                 const fs::path& input, const BackendFiles& files, const char* operation,
                 const std::function<void()>& guard,
                 const std::vector<std::wstring>& options = {}, const NativeDecode& decode = {}) {
    guard();
    std::wstring command = quote_argument(python.native()) + L" -X utf8 -m foo_sonic.foobar_bridge";
    for (const auto& option : options) command += L" " + quote_argument(option);
    if (decode) {
        fs::create_directory(files.decode);
        command += L" --native-decoder " + quote_argument(files.decode.native());
    }
    for (const auto* argument : {&database, &input, &files.output, &files.log}) {
        command += L" " + quote_argument(argument->native());
    }

    Handle job(CreateJobObjectW(nullptr, nullptr));
    if (!job.get()) fail_windows("CreateJobObject");
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits{};
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if (!SetInformationJobObject(job.get(), JobObjectExtendedLimitInformation, &limits, sizeof(limits))) {
        fail_windows("SetInformationJobObject");
    }

    STARTUPINFOW startup{};
    startup.cb = sizeof(startup);
    PROCESS_INFORMATION process{};
    if (!CreateProcessW(python.c_str(), command.data(), nullptr, nullptr, FALSE,
                        CREATE_NO_WINDOW | CREATE_SUSPENDED | BELOW_NORMAL_PRIORITY_CLASS,
                        nullptr, root.c_str(), &startup, &process)) {
        fail_windows("Could not start the foo_sonic_mert backend");
    }
    Handle child(process.hProcess);
    Handle thread(process.hThread);
    if (!AssignProcessToJobObject(job.get(), child.get())) {
        const auto error = GetLastError();
        TerminateProcess(child.get(), 1);
        WaitForSingleObject(child.get(), 5000);
        throw std::system_error(static_cast<int>(error), std::system_category(),
                                "Could not supervise the foo_sonic_mert backend");
    }
    DWORD exit_code = 0;
    try {
        if (ResumeThread(thread.get()) == static_cast<DWORD>(-1)) fail_windows("ResumeThread");
        for (;;) {
            guard();
            const auto result = WaitForSingleObject(child.get(), 100);
            if (result == WAIT_OBJECT_0) break;
            if (result != WAIT_TIMEOUT) fail_windows("WaitForSingleObject");
            if (decode) decode(files.decode);
        }
        if (!GetExitCodeProcess(child.get(), &exit_code)) fail_windows("GetExitCodeProcess");
    } catch (...) {
        TerminateJobObject(job.get(), 1);
        WaitForSingleObject(child.get(), 5000);
        throw;
    }
    if (exit_code != 0) {
        std::ifstream log(files.log, std::ios::binary);
        char detail[2048]{};
        log.seekg(0, std::ios::end);
        const auto end = log.tellg();
        if (end > std::streamoff(sizeof(detail) - 1)) {
            log.seekg(-static_cast<std::streamoff>(sizeof(detail) - 1), std::ios::end);
            std::string partial_line;
            std::getline(log, partial_line);
        } else {
            log.seekg(0);
        }
        log.read(detail, sizeof(detail) - 1);
        throw std::runtime_error(std::string(operation) + " failed (exit code " + std::to_string(exit_code) + ").\n" + detail);
    }
}

std::vector<std::string> read_playlist(const fs::path& file, std::size_t max_items) {
    std::ifstream stream(file, std::ios::binary);
    std::string line;
    std::getline(stream, line);
    if (line.ends_with('\r')) line.pop_back();
    if (line.starts_with("\xef\xbb\xbf")) line.erase(0, 3);
    if (line != "#EXTM3U") throw std::runtime_error("The backend returned an invalid playlist.");
    std::vector<std::string> paths;
    while (std::getline(stream, line)) {
        if (line.ends_with('\r')) line.pop_back();
        if (line.empty() || !utf8_path(line).is_absolute() || paths.size() == max_items) {
            throw std::runtime_error("The backend returned an invalid playlist entry.");
        }
        paths.push_back(std::move(line));
    }
    if (!stream.eof()) throw std::runtime_error("Could not read the result playlist.");
    return paths;
}

fs::path backend_python(const fs::path& root, const fs::path& database, bool create_index = false) {
    if (!root.is_absolute()) {
        throw std::runtime_error("Set the path to the foo_sonic_mert folder in Preferences > Advanced > Tools > Foo Sonic MERT.");
    }
    auto python = root / L"python" / L"pythonw.exe";
    if (!fs::is_regular_file(python)) python = root / L".venv" / L"Scripts" / L"pythonw.exe";
    if (!fs::is_regular_file(python)) {
        throw std::runtime_error("Python is missing from the foo_sonic_mert folder. Run setup.ps1 there first.");
    }
    if (!database.is_absolute() || (!create_index && !fs::is_regular_file(database))) {
        throw std::runtime_error("Run Library > Foo Sonic MERT > Index new or changed tracks, "
            "or set the path to an existing SQLite index in Preferences > Advanced > Tools > Foo Sonic MERT.");
    }
    return python;
}

std::size_t write_manifest(const fs::path& path, const WriteLibraryPaths& write_paths) {
    std::ofstream manifest(path, std::ios::binary);
    if (!manifest) throw std::runtime_error("Could not write the list of library files.");
    const auto submitted = write_paths(manifest);
    manifest.close();
    if (!manifest) throw std::runtime_error("Could not save the list of library files.");
    return submitted;
}

void write_seed_manifest(const fs::path& path, const SearchRequest& request,
                         const std::function<void()>& guard) {
    std::ofstream manifest(path, std::ios::binary);
    if (!manifest) throw std::runtime_error("Could not write the list of seed tracks.");
    const auto write = [&](char marker, const fs::path& seed, const char* kind) {
        guard();
        const auto utf8 = seed.u8string();
        const auto* filename = reinterpret_cast<const char*>(utf8.c_str());
        if (utf8.find_first_of(u8"\t\n\r") != std::u8string::npos) {
            throw std::runtime_error(std::string("Could not use the selected ") + kind + " track:\n" + filename);
        }
        manifest << marker << '\t' << filename << '\n';
    };
    for (const auto& seed : request.seeds) write('+', seed, "seed");
    for (const auto& seed : request.dislikes) write('-', seed, "disliked");
    manifest.close();
    if (!manifest) throw std::runtime_error("Could not save the list of seed tracks.");
}

void append_tags_manifest(const BackendFiles& files, std::vector<std::wstring>& options,
                          const WriteLibraryTags& write_tags) {
    if (!write_tags) return;
    std::ofstream manifest(files.tags, std::ios::binary);
    if (!manifest) throw std::runtime_error("Could not write the list of library tags.");
    write_tags(manifest);
    manifest.close();
    if (!manifest) throw std::runtime_error("Could not save the list of library tags.");
    options.emplace_back(L"--tags-manifest");
    options.push_back(files.tags.native());
}

}

fs::path utf8_path(const std::string& path) {
    return fs::path(std::u8string_view(reinterpret_cast<const char8_t*>(path.data()), path.size()));
}

bool is_local_audio_file(const fs::path& path, std::error_code& error) {
    return fs::is_regular_file(extended_windows_path(path), error);
}

std::vector<std::string> find_neighbors(const SearchRequest& request,
                                        const std::function<void()>& guard,
                                        const SearchProgress& report,
                                        const WriteLibraryPaths& write_candidates,
                                        const WriteLibraryTags& write_tags) {
    if (request.limit < 1 || request.limit > max_neighbor_count) {
        throw std::runtime_error("The number of similar tracks must be between 1 and 100.");
    }
    const auto python = backend_python(request.root, request.database);
    if (request.seeds.empty()) {
        throw std::runtime_error("Select at least one track to find similar tracks.");
    }
    for (const auto& seed : request.seeds) {
        std::error_code file_error;
        if (!seed.is_absolute() || !is_local_audio_file(seed, file_error)) {
            throw std::runtime_error("The selected track is not an accessible file.");
        }
    }
    for (const auto& seed : request.dislikes) {
        std::error_code file_error;
        if (!seed.is_absolute() || !is_local_audio_file(seed, file_error)) {
            throw std::runtime_error("A disliked track is not an accessible file.");
        }
    }
    BackendFiles files(L"neighbors.m3u8");
    std::vector<std::wstring> options;
    append_device_option(options, request.device);
    if (request.discovery) options.emplace_back(L"--discover");
    if (request.ranking == SearchRanking::multi_seed) {
        options.emplace_back(L"--ranking");
        options.emplace_back(L"multi-seed");
    }
    if (report) options.emplace_back(L"--report-search");
    if (write_candidates) {
        if (!write_manifest(files.manifest, write_candidates)) return {};
        options.emplace_back(L"--candidate-paths");
        options.push_back(files.manifest.native());
    }
    if (request.discovery) append_tags_manifest(files, options, write_tags);
    if (request.limit != default_neighbor_count) {
        options.emplace_back(L"--limit");
        options.push_back(std::to_wstring(request.limit));
    }
    fs::path input = request.seeds.front();
    if (request.seeds.size() > 1 || !request.dislikes.empty()) {
        write_seed_manifest(files.seeds, request, guard);
        options.emplace_back(L"--seeds");
        input = files.seeds;
    }
    BackendLog log(files.log);
    const auto update = [&](const std::string& line) { report_search_progress(line, report); };
    run_backend(python, request.root, request.database, input, files,
                request.discovery ? "Discovery" : "Search", [&] {
                    guard();
                    if (report) log.poll(update);
                }, options);
    if (report) log.poll(update, true);
    return read_playlist(files.output, request.limit);
}

std::vector<std::string> find_journey(const fs::path& root, const fs::path& database,
                                    const std::vector<JourneyStop>& stops,
                                    const JourneyOptions& settings,
                                    const std::function<void(std::ostream&)>& write_durations,
                                    const std::function<void(std::size_t, std::size_t)>& progress,
                                    const std::function<void()>& guard,
                                    const SearchProgress& report,
                                    const WriteLibraryTags& write_tags) {
    const auto python = backend_python(root, database);
    if (stops.size() < 2 || stops.back().tracks_after != 0 ||
        stops.size() > (std::numeric_limits<std::size_t>::max)() / (max_intermediate_tracks + 1)) {
        throw std::runtime_error("Select at least two different tracks for a sonic journey.");
    }
    if (settings.auto_max && *settings.auto_max > max_intermediate_tracks) {
        throw std::runtime_error("Invalid Auto maximum.");
    }
    if (!std::isfinite(settings.boundary_weight) || settings.boundary_weight < 0.0 ||
        settings.boundary_weight > 1.0) {
        throw std::runtime_error("Boundary weight must be between 0 and 1.");
    }
    BackendFiles files(L"journey.m3u8");
    std::ofstream manifest(files.manifest, std::ios::binary);
    std::size_t expected = stops.size();
    for (std::size_t i = 0; i < stops.size(); ++i) {
        const auto& stop = stops[i];
        guard();
        if (stop.tracks_after > max_intermediate_tracks) {
            throw std::runtime_error("Invalid number of tracks between journey stops.");
        }
        const auto path = stop.path.u8string();
        const auto* filename = reinterpret_cast<const char*>(path.c_str());
        std::error_code error;
        if (path.find_first_of(u8"\t\n\r") != std::u8string::npos ||
            !stop.path.is_absolute() || !is_local_audio_file(stop.path, error)) {
            throw std::runtime_error(std::string("Could not access a source track:\n") + filename);
        }
        manifest << stop.tracks_after << '\t' << filename << '\n';
        if (i + 1 < stops.size()) expected += settings.auto_max.value_or(stop.tracks_after);
    }
    for (const auto& track : settings.played) {
        guard();
        const auto path = track.path.u8string();
        if (!track.path.is_absolute() || path.find_first_of(u8"\t\n\r") != std::u8string::npos) {
            throw std::runtime_error("Invalid path for a previously played intermediate track.");
        }
        manifest << "played\t" << reinterpret_cast<const char*>(path.c_str())
                 << '\t' << track.artist << '\t' << track.title << '\n';
    }
    manifest.close();
    if (!manifest) throw std::runtime_error("Could not save the sonic journey plan.");

    std::vector<std::wstring> options{L"--journey-plan"};
    append_device_option(options, settings.device);
    if (report) options.emplace_back(L"--report-search");
    if (settings.allow_repeated_stops) options.emplace_back(L"--allow-repeated-stops");
    if (!settings.use_boundaries) {
        options.emplace_back(L"--no-boundaries");
    } else if (settings.boundary_weight != default_boundary_weight) {
        std::wostringstream weight;
        weight.imbue(std::locale::classic());
        weight << std::setprecision(std::numeric_limits<double>::max_digits10) << settings.boundary_weight;
        options.emplace_back(L"--boundary-weight");
        options.push_back(weight.str());
    }
    if (settings.auto_max) {
        options.emplace_back(L"--auto-max");
        options.push_back(std::to_wstring(*settings.auto_max));
    }
    const auto& durations = settings.durations;
    if (expected > stops.size() && durations.active()) {
        if (durations.minimum) {
            options.emplace_back(L"--min-duration");
            options.push_back(std::to_wstring(*durations.minimum));
        }
        if (durations.maximum) {
            options.emplace_back(L"--max-duration");
            options.push_back(std::to_wstring(*durations.maximum));
        }
        std::ofstream metadata(files.durations, std::ios::binary);
        if (!metadata) throw std::runtime_error("Could not open the track duration list for writing.");
        metadata.imbue(std::locale::classic());
        metadata << std::setprecision(std::numeric_limits<double>::max_digits10);
        write_durations(metadata);
        metadata.close();
        if (!metadata) throw std::runtime_error("Could not save the track durations.");
        options.emplace_back(L"--duration-metadata");
        options.push_back(files.durations.native());
    }
    append_tags_manifest(files, options, write_tags);

    const auto total = stops.size() - 1;
    BackendLog log(files.log);
    const auto update = [&](const std::string& line) {
        report_search_progress(line, report);
        if (!line.starts_with("Journey segment ")) return;
        std::istringstream record(line.substr(16));
        std::size_t completed;
        if (record >> completed && completed < total) progress(completed, total);
    };
    progress(0, total);
    run_backend(python, root, database, files.manifest, files, "Sonic journey", [&] {
        guard();
        log.poll(update);
    }, options);
    log.poll(update, true);

    auto result = read_playlist(files.output, expected);
    if (result.size() < stops.size() || (!settings.auto_max && result.size() != expected)) {
        throw std::runtime_error("The backend returned an incomplete sonic journey.");
    }
    const auto matches_stop = [&](std::size_t position, const fs::path& stop) {
        if (position >= result.size()) return false;
        const auto path = utf8_path(result[position]);
        if (path == stop) return true;
        std::error_code error;
        return fs::equivalent(extended_windows_path(path), extended_windows_path(stop), error);
    };
    std::size_t position = 0;
    for (std::size_t i = 0; i < stops.size(); ++i) {
        guard();
        if (!matches_stop(position, stops[i].path)) {
            throw std::runtime_error("The backend changed the order of the selected tracks.");
        }
        ++position;
        if (settings.auto_max && i + 1 < stops.size()) {
            for (unsigned skipped = 0; skipped < *settings.auto_max && position < result.size() &&
                 !matches_stop(position, stops[i + 1].path); ++skipped) {
                ++position;
            }
        } else {
            position += stops[i].tracks_after;
        }
    }
    if (position != result.size()) {
        throw std::runtime_error("The backend returned extra tracks after the final stop.");
    }
    progress(total, total);
    return result;
}

std::optional<std::string> find_radio_next(const fs::path& root, const fs::path& database,
                                           const fs::path& seed, const JourneyOptions& settings,
                                           const std::function<void()>& guard,
                                           const SearchProgress& report) {
    const auto python = backend_python(root, database);
    const auto seed_text = seed.u8string();
    std::error_code error;
    if (!seed.is_absolute() || seed_text.find_first_of(u8"\t\n\r") != std::u8string::npos ||
        !is_local_audio_file(seed, error)) {
        throw std::runtime_error("The currently playing track is not an accessible file.");
    }
    if (!std::isfinite(settings.boundary_weight) || settings.boundary_weight < 0.0 ||
        settings.boundary_weight > 1.0) {
        throw std::runtime_error("Boundary weight must be between 0 and 1.");
    }
    BackendFiles files(L"radio-next.m3u8");
    std::ofstream manifest(files.manifest, std::ios::binary);
    if (!manifest) throw std::runtime_error("Could not open the sonic radio plan for writing.");
    manifest << "0\t" << reinterpret_cast<const char*>(seed_text.c_str()) << '\n';
    for (const auto& track : settings.played) {
        guard();
        const auto path = track.path.u8string();
        if (!track.path.is_absolute() || path.find_first_of(u8"\t\n\r") != std::u8string::npos) {
            throw std::runtime_error("Invalid path for a recently played radio track.");
        }
        manifest << "played\t" << reinterpret_cast<const char*>(path.c_str())
                 << '\t' << track.artist << '\t' << track.title << '\n';
    }
    manifest.close();
    if (!manifest) throw std::runtime_error("Could not save the sonic radio plan.");

    std::vector<std::wstring> options{L"--radio-next"};
    append_device_option(options, settings.device);
    if (report) options.emplace_back(L"--report-search");
    if (!settings.use_boundaries) {
        options.emplace_back(L"--no-boundaries");
    } else if (settings.boundary_weight != default_boundary_weight) {
        std::wostringstream weight;
        weight.imbue(std::locale::classic());
        weight << std::setprecision(std::numeric_limits<double>::max_digits10) << settings.boundary_weight;
        options.emplace_back(L"--boundary-weight");
        options.push_back(weight.str());
    }
    BackendLog log(files.log);
    const auto update = [&](const std::string& line) { report_search_progress(line, report); };
    run_backend(python, root, database, files.manifest, files, "Sonic radio", [&] {
        guard();
        log.poll(update);
    }, options);
    log.poll(update, true);
    auto result = read_playlist(files.output, 1);
    if (result.empty()) return std::nullopt;
    return result.front();
}

std::vector<std::string> find_library_tracks(const SearchRequest& request,
                                             LibraryDiscoveryMode mode,
                                             const fs::path& source,
                                             unsigned limit,
                                             const std::function<void()>& guard,
                                             const SearchProgress& report,
                                             const WriteLibraryTags& write_tags) {
    if (limit < 1 || limit > max_neighbor_count) {
        throw std::runtime_error("The number of library discovery results must be between 1 and 100.");
    }
    const auto python = backend_python(request.root, request.database);
    if (mode == LibraryDiscoveryMode::albums) {
        std::error_code error;
        if (!source.is_absolute() || !is_local_audio_file(source, error)) {
            throw std::runtime_error("The selected track is not an accessible file.");
        }
    }
    BackendFiles files(L"library.m3u8");
    const fs::path input = mode == LibraryDiscoveryMode::albums ? source : files.manifest;
    std::vector<std::wstring> options;
    if (mode == LibraryDiscoveryMode::clusters) options.emplace_back(L"--library-clusters");
    else if (mode == LibraryDiscoveryMode::strange) options.emplace_back(L"--library-strange");
    else options.emplace_back(L"--library-albums");
    if (mode == LibraryDiscoveryMode::albums) append_tags_manifest(files, options, write_tags);
    append_device_option(options, request.device);
    if (report) options.emplace_back(L"--report-search");
    if (limit != default_neighbor_count) {
        options.emplace_back(L"--limit");
        options.push_back(std::to_wstring(limit));
    }
    BackendLog log(files.log);
    const auto update = [&](const std::string& line) { report_search_progress(line, report); };
    run_backend(python, request.root, request.database, input, files, "Library discovery", [&] {
        guard();
        log.poll(update);
    }, options);
    log.poll(update, true);
    return read_playlist(files.output, limit);
}

IndexSummary index_library(const fs::path& root, const fs::path& database, unsigned workers,
                           const WriteLibraryPaths& write_paths, const IndexProgress& progress,
                           const std::function<void()>& guard, bool create_index, const NativeDecode& decode,
                           const std::wstring& device, const DeviceReport& device_report,
                           bool calculate_boundaries) {
    const auto python = backend_python(root, database, create_index);
    BackendFiles files(L"summary.txt");
    const auto submitted = write_manifest(files.manifest, write_paths);
    if (submitted == 0) return {};

    BackendLog log(files.log);
    progress(0, submitted, 0);
    std::vector<std::wstring> options{L"--index"};
    append_device_option(options, device);
    if (create_index && !fs::exists(database)) options.emplace_back(L"--create-index");
    if (calculate_boundaries) options.emplace_back(L"--boundaries");
    if (workers != default_index_workers) {
        options.emplace_back(L"--workers");
        options.push_back(std::to_wstring(workers));
    }
    const auto update = [&](const std::string& line) {
        report_analysis_device(line, device_report);
        std::istringstream record(line);
        std::size_t examined, indexed, failed;
        std::string examined_label, indexed_label, failed_label;
        if (record >> examined >> examined_label >> indexed >> indexed_label >> failed >> failed_label &&
            examined_label == "examined," && indexed_label == "indexed," && failed_label == "failed") {
            progress(examined, submitted, indexed);
        }
    };
    run_backend(python, root, database, files.manifest, files, "Indexing", [&] {
        guard();
        log.poll(update);
    }, options, decode);
    log.poll(update, true);

    IndexSummary result;
    std::ifstream summary(files.output);
    if (!(summary >> result.examined >> result.indexed >> result.unchanged >> result.failed >>
          result.known_errors >> result.deferred >> result.skipped >> result.silent) ||
        result.examined + result.skipped != submitted ||
        result.indexed + result.unchanged + result.failed + result.known_errors + result.deferred + result.silent != result.examined) {
        throw std::runtime_error("The backend returned an invalid indexing summary.");
    }
    progress(submitted, submitted, result.indexed);
    return result;
}

IndexStatus read_index_status(const fs::path& root, const fs::path& database,
                             const WriteLibraryPaths& write_paths, const std::function<void()>& guard,
                             const std::function<void(const std::string&)>& add_unindexed) {
    const auto python = backend_python(root, database, true);
    BackendFiles files(L"index-status.txt");
    const auto submitted = write_manifest(files.manifest, write_paths);
    std::vector<std::wstring> options{L"--index-status"};
    if (add_unindexed) options.emplace_back(L"--include-unindexed");
    run_backend(python, root, database, files.manifest, files, "Index status", guard, options);

    std::ifstream summary(files.output, std::ios::binary);
    IndexStatus result;
    std::size_t shown;
    if (!(summary >> result.exists >> result.indexed >> result.failed >> result.library_indexed >>
          result.library_failed >> result.pending >> result.unsupported >> shown >> result.silent >>
          result.library_silent >> result.boundaries >> result.boundaries_missing) ||
        result.library_indexed > result.indexed || result.library_failed > result.failed ||
        result.library_silent > result.silent ||
        result.boundaries > result.indexed ||
        result.boundaries + result.boundaries_missing != result.indexed ||
        result.library_indexed + result.library_failed + result.pending + result.unsupported + result.library_silent > submitted ||
        shown > result.failed || shown > 500) {
        throw std::runtime_error("The backend returned an invalid index status.");
    }
    summary.ignore((std::numeric_limits<std::streamsize>::max)(), '\n');
    for (std::size_t i = 0; i < shown; ++i) {
        guard();
        std::string line;
        std::getline(summary, line);
        const auto tab = line.find('\t', 2);
        if (!summary || line.size() < 3 || line[1] != '\t' || (line[0] != '0' && line[0] != '1') ||
            tab == std::string::npos || tab == 2) {
            throw std::runtime_error("The backend returned an invalid index error.");
        }
        result.errors.push_back({line.substr(2, tab - 2), line.substr(tab + 1), line[0] == '1'});
    }
    if (add_unindexed) {
        for (std::size_t i = 0; i < result.pending; ++i) {
            guard();
            std::string line;
            if (!std::getline(summary, line) || line.find('\0') != std::string::npos ||
                !utf8_path(line).is_absolute()) {
                throw std::runtime_error("The backend returned an invalid unindexed track path.");
            }
            add_unindexed(line);
        }
        if (summary.peek() != std::char_traits<char>::eof()) {
            throw std::runtime_error("The backend returned unexpected unindexed tracks.");
        }
    }
    return result;
}

RetrySummary retry_index_errors(const fs::path& root, const fs::path& database, unsigned workers,
                                const IndexProgress& progress, const std::function<void()>& guard,
                                const NativeDecode& decode, const std::wstring& device,
                                const DeviceReport& device_report) {
    const auto python = backend_python(root, database);
    BackendFiles files(L"retry-errors.txt");
    BackendLog log(files.log);
    constexpr std::string_view prefix = "Retry progress ";
    std::vector<std::wstring> options{L"--retry-failed"};
    append_device_option(options, device);
    if (workers != default_index_workers) {
        options.emplace_back(L"--workers");
        options.push_back(std::to_wstring(workers));
    }
    const auto update = [&](const std::string& line) {
        report_analysis_device(line, device_report);
        if (!line.starts_with(prefix)) return;
        std::istringstream record(line.substr(prefix.size()));
        std::size_t total, examined, recovered;
        if (record >> total >> examined >> recovered && recovered <= examined && examined <= total) {
            progress(examined, total, recovered);
        }
    };
    run_backend(python, root, database, files.manifest, files, "Retry failed files", [&] {
        guard();
        log.poll(update);
    }, options, decode);
    log.poll(update, true);

    RetrySummary result;
    std::ifstream summary(files.output);
    if (!(summary >> result.total >> result.recovered >> result.failed >> result.deferred >> result.unchanged >> result.silent) ||
        result.recovered + result.failed + result.deferred + result.unchanged + result.silent != result.total) {
        throw std::runtime_error("The backend returned an invalid retry summary.");
    }
    progress(result.total, result.total, result.recovered);
    return result;
}

BackfillSummary backfill_index_boundaries(const fs::path& root, const fs::path& database, unsigned workers,
                                          const IndexProgress& progress, const std::function<void()>& guard,
                                          const NativeDecode& decode, const std::wstring& device,
                                          const DeviceReport& device_report) {
    const auto python = backend_python(root, database);
    BackendFiles files(L"backfill-boundaries.txt");
    BackendLog log(files.log);
    constexpr std::string_view prefix = "Backfill progress ";
    std::vector<std::wstring> options{L"--backfill-boundaries"};
    append_device_option(options, device);
    if (workers != default_index_workers) {
        options.emplace_back(L"--workers");
        options.push_back(std::to_wstring(workers));
    }
    const auto update = [&](const std::string& line) {
        report_analysis_device(line, device_report);
        if (!line.starts_with(prefix)) return;
        std::istringstream record(line.substr(prefix.size()));
        std::size_t examined, total, saved;
        if (record >> examined >> total >> saved && saved <= examined && examined <= total) {
            progress(examined, total, saved);
        }
    };
    run_backend(python, root, database, files.manifest, files, "Backfilling journey boundaries", [&] {
        guard();
        log.poll(update);
    }, options, decode);
    log.poll(update, true);

    BackfillSummary result;
    std::ifstream summary(files.output);
    if (!(summary >> result.total >> result.backfilled >> result.failed) ||
        result.backfilled + result.failed != result.total) {
        throw std::runtime_error("The backend returned an invalid boundary backfill summary.");
    }
    progress(result.total, result.total, result.backfilled);
    return result;
}

namespace {

void run_cleanup_backend(const fs::path& root, const fs::path& database, const BackendFiles& files,
                         const wchar_t* command, const IndexProgress& progress, const std::function<void()>& guard) {
    const auto python = backend_python(root, database);
    BackendLog log(files.log);
    constexpr std::string_view prefix = "Cleanup progress ";
    run_backend(python, root, database, files.manifest, files, "Index cleanup", [&] {
        guard();
        log.poll([&](const std::string& line) {
            if (!line.starts_with(prefix)) return;
            std::istringstream record(line.substr(prefix.size()));
            std::size_t checked, total;
            if (record >> checked >> total && checked <= total) progress(checked, total, 0);
        });
    }, {command});
}

}

CleanupPreview preview_index_cleanup(const fs::path& root, const fs::path& database,
                                    const IndexProgress& progress, const std::function<void()>& guard) {
    BackendFiles files(L"cleanup-preview.txt");
    run_cleanup_backend(root, database, files, L"--preview-cleanup", progress, guard);
    CleanupPreview preview;
    std::size_t missing;
    std::ifstream summary(files.output);
    if (!(summary >> preview.examined >> missing >> preview.protected_count) ||
        missing > preview.examined || preview.protected_count > preview.examined - missing) {
        throw std::runtime_error("The backend returned an invalid cleanup preview.");
    }
    std::ifstream manifest(files.manifest, std::ios::binary);
    if (!manifest) throw std::runtime_error("Could not read the cleanup plan.");
    for (std::string line; std::getline(manifest, line);) {
        guard();
        if (line.find('\t') == std::string::npos || preview.entries.size() == missing) {
            throw std::runtime_error("The backend returned an invalid cleanup entry.");
        }
        preview.entries.push_back(std::move(line));
    }
    if (!manifest.eof() || preview.entries.size() != missing) {
        throw std::runtime_error("The backend returned an incomplete cleanup plan.");
    }
    return preview;
}

CleanupResult apply_index_cleanup(const fs::path& root, const fs::path& database, const CleanupPreview& preview,
                                  const IndexProgress& progress, const std::function<void()>& guard) {
    BackendFiles files(L"cleanup-result.txt");
    write_manifest(files.manifest, [&](std::ostream& out) {
        for (const auto& entry : preview.entries) {
            guard();
            out << entry << '\n';
        }
        return preview.entries.size();
    });
    run_cleanup_backend(root, database, files, L"--apply-cleanup", progress, guard);
    CleanupResult result;
    std::ifstream summary(files.output);
    if (!(summary >> result.removed >> result.retained) || result.removed > preview.entries.size() ||
        result.retained != preview.entries.size() - result.removed) {
        throw std::runtime_error("The backend returned an invalid cleanup result.");
    }
    return result;
}

}
