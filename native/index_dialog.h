#pragma once

#include "search.h"

namespace sonic {

using LoadIndexStatus = std::function<std::optional<IndexStatus>(HWND, bool create_playlist)>;
using RetryIndex = std::function<std::optional<RetrySummary>(HWND)>;
using BackfillIndex = std::function<std::optional<BackfillSummary>(HWND)>;
using CleanIndex = std::function<std::optional<std::wstring>(HWND)>;
using IsIndexBusy = std::function<bool()>;

void show_index_status(const std::filesystem::path& database, const LoadIndexStatus& load, const RetryIndex& retry,
                       const BackfillIndex& backfill, const CleanIndex& cleanup, const IsIndexBusy& busy);

}
