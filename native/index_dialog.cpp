#include <foobar2000/SDK/foobar2000.h>
#include <foobar2000/SDK/coreDarkMode.h>

#include "dialog_style.h"
#include "index_dialog.h"
#include "resource.h"

#include <exception>
#include <stdexcept>
#include <utility>

namespace sonic {
namespace {

constexpr UINT load_status_message = WM_APP + 1;

struct DialogState {
    std::filesystem::path database;
    LoadIndexStatus load;
    RetryIndex retry;
    BackfillIndex backfill;
    CleanIndex cleanup;
    IsIndexBusy busy_check;
    fb2k::CCoreDarkModeHooks theme;
    std::optional<IndexStatus> status;
    std::exception_ptr error;
    bool busy = false;
    HWND window = nullptr;
};

DialogState* active_index_dialog = nullptr;

void activate_window(HWND window) {
    if (!window) return;
    if (IsIconic(window)) ShowWindow(window, SW_RESTORE);
    else ShowWindow(window, SW_SHOW);
    SetForegroundWindow(window);
}

void show_error(HWND window, const char* message) {
    const auto text = pfc::stringcvt::string_wide_from_utf8(message);
    MessageBoxW(window, text.get_ptr(), L"Foo Sonic MERT", MB_OK | MB_ICONERROR);
}

void set_busy(HWND window, DialogState& state, bool busy) {
    state.busy = busy;
    EnableWindow(GetDlgItem(window, IDC_INDEX_REFRESH), !busy);
    EnableWindow(GetDlgItem(window, IDC_INDEX_RETRY), !busy && state.status && state.status->failed > 0);
    EnableWindow(GetDlgItem(window, IDC_INDEX_BACKFILL), !busy && state.status && state.status->exists &&
        state.status->boundaries_missing > 0);
    EnableWindow(GetDlgItem(window, IDC_INDEX_CLEANUP), !busy && state.status && state.status->exists);
    EnableWindow(GetDlgItem(window, IDC_INDEX_UNINDEXED), !busy && state.status && state.status->pending > 0);
    EnableWindow(GetDlgItem(window, IDCANCEL), !busy);
}

void show_selected_error(HWND window, const DialogState& state) {
    const auto selected = SendDlgItemMessageW(window, IDC_INDEX_ERRORS, LB_GETCURSEL, 0, 0);
    if (!state.status || selected == LB_ERR || static_cast<std::size_t>(selected) >= state.status->errors.size()) {
        SetDlgItemTextW(window, IDC_INDEX_ERROR_DETAIL, L"");
        return;
    }
    const auto& error = state.status->errors[selected];
    std::string detail = error.path + "\r\n";
    if (!error.available) detail += "The file is currently unavailable. Last recorded error follows.\r\n";
    detail += error.reason;
    const auto text = pfc::stringcvt::string_wide_from_utf8(detail.c_str());
    SetDlgItemTextW(window, IDC_INDEX_ERROR_DETAIL, text.get_ptr());
    SendDlgItemMessageW(window, IDC_INDEX_ERROR_DETAIL, EM_SETSEL, 0, 0);
    SendDlgItemMessageW(window, IDC_INDEX_ERROR_DETAIL, EM_SCROLLCARET, 0, 0);
}

void display_status(HWND window, const DialogState& state) {
    SendDlgItemMessageW(window, IDC_INDEX_ERRORS, LB_RESETCONTENT, 0, 0);
    if (state.status) {
        const auto& report = *state.status;
        auto catalogue = std::to_wstring(report.indexed) + L" indexed, " + std::to_wstring(report.failed) +
            L" failed, " + std::to_wstring(report.silent) + L" silent, " +
            std::to_wstring(report.boundaries) + L"/" + std::to_wstring(report.indexed) + L" boundaries";
        if (!report.exists) catalogue = L"No index found at this path";
        SetDlgItemTextW(window, IDC_INDEX_CATALOGUE, catalogue.c_str());
        const auto library = std::to_wstring(report.library_indexed) + L" indexed, " +
            std::to_wstring(report.library_failed) + L" failed, " + std::to_wstring(report.library_silent) +
            L" silent, " + std::to_wstring(report.pending) +
            L" not yet in index, " + std::to_wstring(report.unsupported) + L" unsupported";
        SetDlgItemTextW(window, IDC_INDEX_LIBRARY, library.c_str());

        std::size_t unavailable = 0;
        for (const auto& error : report.errors) {
            unavailable += !error.available;
            const auto filename = utf8_path(error.path).filename().wstring();
            const auto label = (error.available ? L"" : L"[Unavailable] ") + filename;
            SendDlgItemMessageW(window, IDC_INDEX_ERRORS, LB_ADDSTRING, 0, reinterpret_cast<LPARAM>(label.c_str()));
        }
        const auto shown = report.errors.empty() ? L"No files with recorded errors" :
            std::to_wstring(report.errors.size()) + L" of " + std::to_wstring(report.failed) +
                L" errors shown, " + std::to_wstring(unavailable) + L" unavailable among those shown";
        SetDlgItemTextW(window, IDC_INDEX_LIST_HEADING, shown.c_str());
        if (!report.errors.empty()) SendDlgItemMessageW(window, IDC_INDEX_ERRORS, LB_SETCURSEL, 0, 0);
    } else {
        SetDlgItemTextW(window, IDC_INDEX_CATALOGUE, L"Status not loaded");
        SetDlgItemTextW(window, IDC_INDEX_LIBRARY, L"");
        SetDlgItemTextW(window, IDC_INDEX_LIST_HEADING, L"");
    }
    show_selected_error(window, state);
}

void refresh_status(HWND window, DialogState& state) {
    state.status.reset();
    try {
        state.status = state.load(window, false);
        display_status(window, state);
    } catch (const std::exception& error) {
        state.status.reset();
        display_status(window, state);
        show_error(window, error.what());
    }
}

void retry_errors(HWND window, DialogState& state) {
    std::wstring message;
    try {
        if (const auto summary = state.retry(window)) {
            message = std::to_wstring(summary->recovered) + L" recovered, " +
                std::to_wstring(summary->silent) + L" silent, " +
                std::to_wstring(summary->failed) + L" still failing, " +
                std::to_wstring(summary->deferred) + L" unavailable or changed";
            if (summary->unchanged) message += L", " + std::to_wstring(summary->unchanged) + L" already handled";
        } else {
            message = L"Retry stopped. Completed batches were kept.";
        }
    } catch (const std::exception& error) {
        show_error(window, error.what());
        message = L"Retry interrupted. Completed batches were kept.";
    }
    SetDlgItemTextW(window, IDC_INDEX_RETRY_RESULT, message.c_str());
    refresh_status(window, state);
}

void backfill_boundaries(HWND window, DialogState& state) {
    std::wstring message;
    try {
        if (const auto summary = state.backfill(window)) {
            message = std::to_wstring(summary->backfilled) + L" boundary vectors computed, " +
                std::to_wstring(summary->failed) + L" unavailable or failed";
        } else {
            message = L"Boundary backfill stopped. Completed batches were kept.";
        }
    } catch (const std::exception& error) {
        show_error(window, error.what());
        message = L"Boundary backfill interrupted. Completed batches were kept.";
    }
    SetDlgItemTextW(window, IDC_INDEX_RETRY_RESULT, message.c_str());
    refresh_status(window, state);
}

void clean_index(HWND window, DialogState& state) {
    try {
        if (const auto message = state.cleanup(window)) {
            SetDlgItemTextW(window, IDC_INDEX_RETRY_RESULT, message->c_str());
            refresh_status(window, state);
        }
    } catch (const std::exception& error) {
        show_error(window, error.what());
        refresh_status(window, state);
    }
}

void create_unindexed_playlist(HWND window, DialogState& state) {
    try {
        if (auto report = state.load(window, true)) {
            const auto message = report->pending ?
                L"Created a playlist with " + std::to_wstring(report->pending) + L" tracks. Close to view it." :
                L"No unindexed tracks found.";
            SetDlgItemTextW(window, IDC_INDEX_RETRY_RESULT, message.c_str());
            state.status = std::move(report);
            display_status(window, state);
        } else {
            SetDlgItemTextW(window, IDC_INDEX_RETRY_RESULT, L"Playlist creation canceled.");
        }
    } catch (const std::exception& error) {
        show_error(window, error.what());
    }
}

INT_PTR CALLBACK dialog_proc(HWND window, UINT message, WPARAM wparam, LPARAM lparam) {
    auto* state = reinterpret_cast<DialogState*>(GetWindowLongPtrW(window, DWLP_USER));
    if (message == WM_INITDIALOG) {
        state = reinterpret_cast<DialogState*>(lparam);
        SetWindowLongPtrW(window, DWLP_USER, reinterpret_cast<LONG_PTR>(state));
        state->window = window;
        modeless_dialog_manager::g_add(window);
        try {
            state->theme.AddDialogWithControls(window);
            apply_subtle_borders(window);
            SetDlgItemTextW(window, IDC_INDEX_PATH, state->database.c_str());
            SendDlgItemMessageW(window, IDC_INDEX_PATH, EM_SETSEL, 0, 0);
            set_busy(window, *state, false);
            PostMessageW(window, load_status_message, 0, 0);
        } catch (...) {
            state->error = std::current_exception();
        }
        return TRUE;
    }
    if (message == WM_DESTROY) {
        modeless_dialog_manager::g_remove(window);
        return FALSE;
    }
    if (message == WM_NCDESTROY) {
        if (state) {
            SetWindowLongPtrW(window, DWLP_USER, 0);
            if (active_index_dialog == state) active_index_dialog = nullptr;
            delete state;
        }
        return FALSE;
    }
    if (!state) return FALSE;
    const auto command = LOWORD(wparam);
    if (message == WM_CLOSE || (message == WM_COMMAND && command == IDCANCEL)) {
        if (!state->busy) DestroyWindow(window);
        return TRUE;
    }
    if (state->busy) return FALSE;
    if (message == WM_COMMAND && command == IDC_INDEX_ERRORS && HIWORD(wparam) == LBN_SELCHANGE) {
        show_selected_error(window, *state);
        return TRUE;
    }
    if (state->busy_check && state->busy_check()) {
        show_error(window, "Another Foo Sonic MERT task is already running.");
        return TRUE;
    }
    const bool refresh = message == load_status_message || (message == WM_COMMAND && command == IDC_INDEX_REFRESH);
    const bool retry = message == WM_COMMAND && command == IDC_INDEX_RETRY && state->status && state->status->failed > 0;
    const bool backfill = message == WM_COMMAND && command == IDC_INDEX_BACKFILL && state->status &&
        state->status->exists && state->status->boundaries_missing > 0;
    const bool cleanup = message == WM_COMMAND && command == IDC_INDEX_CLEANUP && state->status && state->status->exists;
    const bool unindexed = message == WM_COMMAND && command == IDC_INDEX_UNINDEXED && state->status &&
        state->status->pending > 0;
    if (!refresh && !retry && !backfill && !cleanup && !unindexed) return FALSE;
    set_busy(window, *state, true);
    if (retry) retry_errors(window, *state);
    else if (backfill) backfill_boundaries(window, *state);
    else if (cleanup) clean_index(window, *state);
    else if (unindexed) create_unindexed_playlist(window, *state);
    else refresh_status(window, *state);
    set_busy(window, *state, false);
    return TRUE;
}

}

void show_index_status(const std::filesystem::path& database, const LoadIndexStatus& load, const RetryIndex& retry,
                       const BackfillIndex& backfill, const CleanIndex& cleanup, const IsIndexBusy& busy) {
    if (active_index_dialog) {
        activate_window(active_index_dialog->window);
        return;
    }
    auto* state = new DialogState;
    state->database = database;
    state->load = load;
    state->retry = retry;
    state->backfill = backfill;
    state->cleanup = cleanup;
    state->busy_check = busy;
    active_index_dialog = state;
    const HWND window = CreateDialogParamW(core_api::get_my_instance(), MAKEINTRESOURCEW(IDD_INDEX_STATUS),
        core_api::get_main_window(), dialog_proc, reinterpret_cast<LPARAM>(state));
    if (!window) {
        active_index_dialog = nullptr;
        delete state;
        throw std::runtime_error("Could not open the index status dialog.");
    }
    if (state->error) {
        auto error = state->error;
        DestroyWindow(window);
        std::rethrow_exception(error);
    }
    ShowWindow(window, SW_SHOW);
}

}
