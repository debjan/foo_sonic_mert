#pragma once

#include <cstddef>
#include <filesystem>
#include <functional>
#include <iosfwd>
#include <optional>
#include <string>
#include <system_error>
#include <vector>

namespace sonic {

inline constexpr unsigned default_neighbor_count = 20;
inline constexpr unsigned max_neighbor_count = 100;
inline constexpr unsigned default_index_workers = 4;

enum class SearchRanking { rocchio, multi_seed };
enum class LibraryDiscoveryMode { clusters, strange, albums };

struct SearchRequest {
    std::filesystem::path root;
    std::filesystem::path database;
    std::vector<std::filesystem::path> seeds;
    std::vector<std::filesystem::path> dislikes;
    bool discovery = false;
    unsigned limit = default_neighbor_count;
    std::wstring device;
    SearchRanking ranking = SearchRanking::rocchio;
};

inline constexpr unsigned default_intermediate_tracks = 9;
inline constexpr unsigned max_intermediate_tracks = 20;
inline constexpr double default_boundary_weight = 0.2;

struct JourneyStop {
    std::filesystem::path path;
    unsigned tracks_after = default_intermediate_tracks;
};

struct DurationRange {
    std::optional<unsigned> minimum;
    std::optional<unsigned> maximum;

    bool active() const { return minimum.has_value() || maximum.has_value(); }
};

struct PlayedIntermediate {
    std::filesystem::path path;
    std::string artist;
    std::string title;
};

struct JourneyOptions {
    DurationRange durations;
    std::optional<unsigned> auto_max;
    std::vector<PlayedIntermediate> played;
    bool allow_repeated_stops = false;
    bool use_boundaries = true;
    double boundary_weight = default_boundary_weight;
    std::wstring device;
};

struct IndexSummary {
    std::size_t examined = 0;
    std::size_t indexed = 0;
    std::size_t unchanged = 0;
    std::size_t failed = 0;
    std::size_t known_errors = 0;
    std::size_t deferred = 0;
    std::size_t skipped = 0;
    std::size_t silent = 0;
};

struct IndexError {
    std::string path;
    std::string reason;
    bool available;
};

struct IndexStatus {
    bool exists = false;
    std::size_t indexed = 0;
    std::size_t failed = 0;
    std::size_t library_indexed = 0;
    std::size_t library_failed = 0;
    std::size_t pending = 0;
    std::size_t unsupported = 0;
    std::size_t silent = 0;
    std::size_t library_silent = 0;
    std::size_t boundaries = 0;
    std::size_t boundaries_missing = 0;
    std::vector<IndexError> errors;
};

struct BackfillSummary {
    std::size_t total = 0;
    std::size_t backfilled = 0;
    std::size_t failed = 0;
};

struct RetrySummary {
    std::size_t total = 0;
    std::size_t recovered = 0;
    std::size_t failed = 0;
    std::size_t deferred = 0;
    std::size_t unchanged = 0;
    std::size_t silent = 0;
};

struct CleanupPreview {
    std::size_t examined = 0;
    std::size_t protected_count = 0;
    std::vector<std::string> entries;
};

struct CleanupResult {
    std::size_t removed = 0;
    std::size_t retained = 0;
};

using WriteLibraryPaths = std::function<std::size_t(std::ostream&)>;
using WriteLibraryTags = std::function<void(std::ostream&)>;
using IndexProgress = std::function<void(std::size_t, std::size_t, std::size_t)>;
using NativeDecode = std::function<void(const std::filesystem::path&)>;
using SearchProgress = std::function<void(const std::string&)>;
using DeviceReport = std::function<void(const std::string&)>;

std::filesystem::path utf8_path(const std::string& path);
bool is_local_audio_file(const std::filesystem::path& path, std::error_code& error);
std::vector<std::string> find_neighbors(const SearchRequest& request,
                                        const std::function<void()>& guard,
                                        const SearchProgress& report = {},
                                        const WriteLibraryPaths& write_candidates = {},
                                        const WriteLibraryTags& write_tags = {});
std::vector<std::string> find_journey(const std::filesystem::path& root,
                                    const std::filesystem::path& database,
                                    const std::vector<JourneyStop>& stops,
                                    const JourneyOptions& settings,
                                    const std::function<void(std::ostream&)>& write_durations,
                                    const std::function<void(std::size_t, std::size_t)>& progress,
                                    const std::function<void()>& guard,
                                    const SearchProgress& report = {},
                                    const WriteLibraryTags& write_tags = {});
std::optional<std::string> find_radio_next(const std::filesystem::path& root,
                                           const std::filesystem::path& database,
                                           const std::filesystem::path& seed,
                                           const JourneyOptions& settings,
                                           const std::function<void()>& guard,
                                           const SearchProgress& report = {});
std::vector<std::string> find_library_tracks(const SearchRequest& request,
                                             LibraryDiscoveryMode mode,
                                             const std::filesystem::path& source,
                                             unsigned limit,
                                             const std::function<void()>& guard,
                                             const SearchProgress& report = {},
                                             const WriteLibraryTags& write_tags = {});
IndexSummary index_library(const std::filesystem::path& root, const std::filesystem::path& database, unsigned workers,
                           const WriteLibraryPaths& write_paths, const IndexProgress& progress,
                           const std::function<void()>& guard, bool create_index = false,
                           const NativeDecode& decode = {}, const std::wstring& device = {},
                           const DeviceReport& device_report = {}, bool calculate_boundaries = false);
IndexStatus read_index_status(const std::filesystem::path& root, const std::filesystem::path& database,
                             const WriteLibraryPaths& write_paths, const std::function<void()>& guard,
                             const std::function<void(const std::string&)>& add_unindexed = {});
RetrySummary retry_index_errors(const std::filesystem::path& root, const std::filesystem::path& database, unsigned workers,
                                const IndexProgress& progress, const std::function<void()>& guard,
                                const NativeDecode& decode = {}, const std::wstring& device = {},
                                const DeviceReport& device_report = {});
BackfillSummary backfill_index_boundaries(const std::filesystem::path& root, const std::filesystem::path& database,
                                          unsigned workers, const IndexProgress& progress,
                                          const std::function<void()>& guard, const NativeDecode& decode = {},
                                          const std::wstring& device = {}, const DeviceReport& device_report = {});
CleanupPreview preview_index_cleanup(const std::filesystem::path& root, const std::filesystem::path& database,
                                    const IndexProgress& progress, const std::function<void()>& guard);
CleanupResult apply_index_cleanup(const std::filesystem::path& root, const std::filesystem::path& database,
                                  const CleanupPreview& preview, const IndexProgress& progress,
                                  const std::function<void()>& guard);

}
