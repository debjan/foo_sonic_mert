#include <foobar2000/SDK/foobar2000.h>
#include <foobar2000/SDK/coreDarkMode.h>
#include <commctrl.h>

#include "dialog_style.h"
#include "journey_dialog.h"
#include "resource.h"

#include <cstdint>
#include <exception>
#include <limits>
#include <stdexcept>
#include <string_view>
#include <utility>

namespace sonic {
namespace {

struct DialogState {
    DialogState(std::vector<JourneyEntry> entries_, JourneyOptions settings_, PreviewJourney preview_,
                JourneyAccepted accepted_)
        : entries(std::move(entries_)), settings(std::move(settings_)), preview(std::move(preview_)),
          accepted(std::move(accepted_)) {}

    std::vector<JourneyEntry> entries;
    JourneyOptions settings;
    metadb_handle_list preview_tracks;
    PreviewJourney preview;
    JourneyAccepted accepted;
    fb2k::CCoreDarkModeHooks theme;
    std::exception_ptr error;
    bool ready = false;
};

constexpr auto duration_hint = L"Leave either field blank for no limit.";
constexpr auto preview_hint = L"Calculate the playback order before creating the playlist.";
constexpr auto boundary_hint = L"Default 0.2.";
constexpr auto boundary_error = L"Enter 0 to 1.";

struct SavedDurationRange {
    // Zero represents a blank field. Other values are seconds plus one.
    std::uint64_t minimum;
    std::uint64_t maximum;
};

constexpr GUID duration_settings_id = {0xa09c6dfa, 0x949a, 0x45ab, {0xb6, 0xde, 0xf6, 0xc9, 0x94, 0xbd, 0x1e, 0x1c}};
constexpr GUID boundary_enabled_settings_id = {0x2c1a9967, 0xeba8, 0x40f5, {0x86, 0xbd, 0xde, 0xe1, 0x6d, 0x27, 0x69, 0xa0}};
constexpr GUID boundary_weight_settings_id = {0x4feab5e4, 0x5d5d, 0x462b, {0xb9, 0x92, 0x19, 0x53, 0x84, 0x6a, 0x4f, 0xc7}};
cfg_var_modern::cfg_struct_t<SavedDurationRange> last_duration_range(duration_settings_id);
cfg_var_modern::cfg_int last_boundary_enabled(boundary_enabled_settings_id, 1);
cfg_var_modern::cfg_int last_boundary_weight(boundary_weight_settings_id, 2000);

std::optional<unsigned> restore_bound(std::uint64_t value) {
    if (value == 0 || value - 1 > (std::numeric_limits<unsigned>::max)()) return std::nullopt;
    return static_cast<unsigned>(value - 1);
}

std::uint64_t save_bound(std::optional<unsigned> value) {
    return value ? static_cast<std::uint64_t>(*value) + 1 : 0;
}

std::wstring duration_text(std::optional<unsigned> value) {
    if (!value) return {};
    const auto seconds = *value % 60;
    return std::to_wstring(*value / 60) + (seconds < 10 ? L":0" : L":") + std::to_wstring(seconds);
}

std::wstring weight_text(double value) {
    auto units = static_cast<unsigned>(value * 10000.0 + 0.5);
    if (units > 10000) units = 10000;
    auto fraction = std::to_wstring(10000 + units % 10000).substr(1);
    while (fraction.size() > 2 && fraction.back() == L'0') fraction.pop_back();
    return std::to_wstring(units / 10000) + L"." + fraction;
}

bool read_weight(HWND window, double& result) {
    wchar_t buffer[32]{};
    const auto control = GetDlgItem(window, IDC_JOURNEY_BOUNDARY_WEIGHT);
    if (GetWindowTextLengthW(control) >= static_cast<int>(std::size(buffer))) return false;
    GetWindowTextW(control, buffer, static_cast<int>(std::size(buffer)));
    std::wstring_view text(buffer);
    const auto first = text.find_first_not_of(L" \t");
    if (first == std::wstring_view::npos) return false;
    text = text.substr(first, text.find_last_not_of(L" \t") - first + 1);
    double value = 0.0;
    double scale = 0.1;
    bool digits = false;
    bool dot = false;
    for (const auto ch : text) {
        if (ch == L'.' && !dot) {
            dot = true;
            continue;
        }
        if (ch < L'0' || ch > L'9') return false;
        digits = true;
        const auto digit = static_cast<unsigned>(ch - L'0');
        if (!dot) {
            value = value * 10.0 + digit;
        } else {
            value += digit * scale;
            scale *= 0.1;
        }
    }
    if (!digits || value > 1.0 + 1e-9) return false;
    result = value > 1.0 ? 1.0 : value;
    return true;
}

bool read_duration(HWND window, int control, std::optional<unsigned>& result) {
    wchar_t buffer[32]{};
    if (GetWindowTextLengthW(GetDlgItem(window, control)) >= static_cast<int>(std::size(buffer))) return false;
    GetDlgItemTextW(window, control, buffer, static_cast<int>(std::size(buffer)));
    std::wstring_view text(buffer);
    const auto first = text.find_first_not_of(L" \t");
    if (first == std::wstring_view::npos) {
        result.reset();
        return true;
    }
    text = text.substr(first, text.find_last_not_of(L" \t") - first + 1);
    constexpr auto limit = (std::numeric_limits<unsigned>::max)();
    const auto read_number = [](std::wstring_view part, unsigned& value) {
        if (part.empty()) return false;
        value = 0;
        for (const auto ch : part) {
            if (ch < L'0' || ch > L'9') return false;
            const auto digit = static_cast<unsigned>(ch - L'0');
            if (value > (limit - digit) / 10) return false;
            value = value * 10 + digit;
        }
        return true;
    };
    const auto separator = text.find(L':');
    unsigned seconds = 0;
    if (separator == std::wstring_view::npos) {
        if (!read_number(text, seconds)) return false;
    } else {
        unsigned minutes = 0;
        const auto tail = text.substr(separator + 1);
        if (tail.size() != 2 || !read_number(text.substr(0, separator), minutes) ||
            !read_number(tail, seconds) || seconds >= 60 || minutes > (limit - seconds) / 60) return false;
        seconds += minutes * 60;
    }
    result = seconds;
    return true;
}

bool read_durations(HWND window, DurationRange& durations) {
    DurationRange candidate;
    int invalid = 0;
    const wchar_t* message = L"Enter a duration as m:ss (such as 2:30) or whole seconds.";
    if (!read_duration(window, IDC_JOURNEY_MIN_DURATION, candidate.minimum)) {
        invalid = IDC_JOURNEY_MIN_DURATION;
    } else if (!read_duration(window, IDC_JOURNEY_MAX_DURATION, candidate.maximum)) {
        invalid = IDC_JOURNEY_MAX_DURATION;
    } else if (candidate.minimum && candidate.maximum && *candidate.minimum > *candidate.maximum) {
        invalid = IDC_JOURNEY_MAX_DURATION;
        message = L"Maximum duration must be at least the minimum.";
    }
    if (invalid) {
        SetDlgItemTextW(window, IDC_JOURNEY_DURATION_HELP, message);
        const auto edit = GetDlgItem(window, invalid);
        SetFocus(edit);
        SendMessageW(edit, EM_SETSEL, 0, -1);
        return false;
    }
    durations = candidate;
    return true;
}

bool read_boundaries(HWND window, JourneyOptions& settings) {
    const bool enabled = IsDlgButtonChecked(window, IDC_JOURNEY_BOUNDARIES) == BST_CHECKED;
    double weight = settings.boundary_weight;
    const bool valid = read_weight(window, weight);
    if (enabled && !valid) {
        SetDlgItemTextW(window, IDC_JOURNEY_BOUNDARY_HELP, boundary_error);
        const auto edit = GetDlgItem(window, IDC_JOURNEY_BOUNDARY_WEIGHT);
        SetFocus(edit);
        SendMessageW(edit, EM_SETSEL, 0, -1);
        return false;
    }
    if (valid) settings.boundary_weight = weight;
    settings.use_boundaries = enabled;
    return true;
}

void update_row(HWND list, const DialogState& state, int row) {
    const auto& entries = state.entries;
    const auto& entry = entries[row];
    const auto track = pfc::stringcvt::string_wide_from_utf8(entry.title.c_str());
    std::wstring count = L"—";
    if (row + 1 < entries.size()) {
        count = state.settings.auto_max ? L"Auto" : std::to_wstring(entry.stop.tracks_after);
    }
    LVITEMW item{};
    item.mask = LVIF_TEXT;
    item.iItem = row;
    item.pszText = const_cast<wchar_t*>(track.get_ptr());
    if (!ListView_SetItem(list, &item)) {
        throw std::runtime_error("Could not display a selected journey track.");
    }
    item.iSubItem = 1;
    item.pszText = count.data();
    if (!ListView_SetItem(list, &item)) {
        throw std::runtime_error("Could not display the number of tracks in a journey gap.");
    }
}

void update_controls(HWND window, const DialogState& state, int row) {
    const auto& entries = state.entries;
    const bool has_gap = row >= 0 && static_cast<std::size_t>(row + 1) < entries.size();
    EnableWindow(GetDlgItem(window, IDC_JOURNEY_UP), row > 0);
    EnableWindow(GetDlgItem(window, IDC_JOURNEY_DOWN), has_gap);
    EnableWindow(GetDlgItem(window, IDC_JOURNEY_COUNT), has_gap && !state.settings.auto_max);
    EnableWindow(GetDlgItem(window, IDC_JOURNEY_APPLY_ALL), has_gap && !state.settings.auto_max);
    EnableWindow(GetDlgItem(window, IDC_JOURNEY_AUTO_MAX), state.settings.auto_max.has_value());
    EnableWindow(GetDlgItem(window, IDC_JOURNEY_BOUNDARY_WEIGHT),
                 IsDlgButtonChecked(window, IDC_JOURNEY_BOUNDARIES) == BST_CHECKED);
    SendDlgItemMessageW(window, IDC_JOURNEY_COUNT, CB_SETCURSEL,
        has_gap ? static_cast<WPARAM>(entries[row].stop.tracks_after) : static_cast<WPARAM>(-1), 0);
}

void clear_preview(HWND window, DialogState& state) {
    if (state.preview_tracks.get_count() == 0) return;
    state.preview_tracks.remove_all();
    SendDlgItemMessageW(window, IDC_JOURNEY_PREVIEW_TRACKS, LB_RESETCONTENT, 0, 0);
    SetDlgItemTextW(window, IDC_JOURNEY_PREVIEW_STATUS, preview_hint);
}

void show_preview(HWND window, DialogState& state) {
    if (!read_durations(window, state.settings.durations)) return;
    if (!read_boundaries(window, state.settings)) return;
    if (state.preview_tracks.get_count() == 0 &&
        !state.preview(window, state.entries, state.settings, state.preview_tracks)) return;
    const auto count = state.preview_tracks.get_count();
    const auto added = count - state.entries.size();
    const auto summary = std::to_wstring(count) + L" tracks, " + std::to_wstring(added) + L" added";
    SetDlgItemTextW(window, IDC_JOURNEY_PREVIEW_STATUS, summary.c_str());
    const auto list = GetDlgItem(window, IDC_JOURNEY_PREVIEW_TRACKS);
    SendMessageW(list, LB_RESETCONTENT, 0, 0);
    titleformat_object::ptr format;
    titleformat_compiler::get()->compile_safe(format, "$if2([%artist% - ]%title%,%filename%)");
    for (t_size index = 0; index < count; ++index) {
        pfc::string8 title;
        state.preview_tracks[index]->format_title(nullptr, title, format, nullptr);
        const auto wide = pfc::stringcvt::string_wide_from_utf8(title.c_str());
        if (SendMessageW(list, LB_ADDSTRING, 0, reinterpret_cast<LPARAM>(wide.get_ptr())) < 0) {
            throw std::runtime_error("Could not display the journey preview.");
        }
    }
}

void initialize(HWND window, DialogState& state) {
    // foobar2000 may replace the list control while applying its theme.
    state.theme.AddDialogWithControls(window);
    apply_subtle_borders(window);
    const auto list = GetDlgItem(window, IDC_JOURNEY_TRACKS);
    ListView_SetExtendedListViewStyle(list, LVS_EX_FULLROWSELECT | LVS_EX_DOUBLEBUFFER | LVS_EX_LABELTIP);
    RECT extent{}, gap_column{0, 0, 66, 0};
    GetClientRect(list, &extent);
    MapDialogRect(window, &gap_column);
    wchar_t track_heading[] = L"Track";
    wchar_t count_heading[] = L"Between";
    LVCOLUMNW column{};
    column.mask = LVCF_TEXT | LVCF_WIDTH | LVCF_FMT;
    column.cx = extent.right - gap_column.right - GetSystemMetrics(SM_CXVSCROLL);
    column.pszText = track_heading;
    if (ListView_InsertColumn(list, 0, &column) < 0) {
        throw std::runtime_error("Could not display the track column of the sonic journey.");
    }
    column.cx = gap_column.right;
    column.fmt = LVCFMT_CENTER;
    column.pszText = count_heading;
    if (ListView_InsertColumn(list, 1, &column) < 0) {
        throw std::runtime_error("Could not display the gap column of the sonic journey.");
    }
    for (unsigned count = 0; count <= max_intermediate_tracks; ++count) {
        const auto text = std::to_wstring(count);
        SendDlgItemMessageW(window, IDC_JOURNEY_COUNT, CB_ADDSTRING, 0,
                            reinterpret_cast<LPARAM>(text.c_str()));
        SendDlgItemMessageW(window, IDC_JOURNEY_AUTO_MAX, CB_ADDSTRING, 0,
                            reinterpret_cast<LPARAM>(text.c_str()));
    }
    SendDlgItemMessageW(window, IDC_JOURNEY_AUTO_MAX, CB_SETCURSEL, default_intermediate_tracks, 0);
    SetDlgItemTextW(window, IDC_JOURNEY_MIN_DURATION, duration_text(state.settings.durations.minimum).c_str());
    SetDlgItemTextW(window, IDC_JOURNEY_MAX_DURATION, duration_text(state.settings.durations.maximum).c_str());
    CheckDlgButton(window, IDC_JOURNEY_BOUNDARIES, state.settings.use_boundaries ? BST_CHECKED : BST_UNCHECKED);
    SetDlgItemTextW(window, IDC_JOURNEY_BOUNDARY_WEIGHT, weight_text(state.settings.boundary_weight).c_str());
    SetDlgItemTextW(window, IDC_JOURNEY_BOUNDARY_HELP, boundary_hint);
    for (int row = 0; row < state.entries.size(); ++row) {
        wchar_t empty[] = L"";
        LVITEMW item{};
        item.mask = LVIF_TEXT;
        item.iItem = row;
        item.pszText = empty;
        if (ListView_InsertItem(list, &item) < 0) {
            throw std::runtime_error("Could not display all selected journey tracks.");
        }
        update_row(list, state, row);
    }
    state.ready = true;
    ListView_SetItemState(list, 0, LVIS_SELECTED | LVIS_FOCUSED, LVIS_SELECTED | LVIS_FOCUSED);
    update_controls(window, state, 0);
}

INT_PTR CALLBACK dialog_proc(HWND window, UINT message, WPARAM wparam, LPARAM lparam) {
    auto* state = reinterpret_cast<DialogState*>(GetWindowLongPtrW(window, DWLP_USER));
    if (message == WM_INITDIALOG) {
        state = reinterpret_cast<DialogState*>(lparam);
        SetWindowLongPtrW(window, DWLP_USER, reinterpret_cast<LONG_PTR>(state));
        modeless_dialog_manager::g_add(window);
        try {
            initialize(window, *state);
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
            delete state;
        }
        return FALSE;
    }
    if (!state || !state->ready) return FALSE;
    if (message == WM_CLOSE) {
        DestroyWindow(window);
        return TRUE;
    }
    if (message != WM_NOTIFY && message != WM_COMMAND) return FALSE;
    try {
        const auto list = GetDlgItem(window, IDC_JOURNEY_TRACKS);
        const int row = ListView_GetNextItem(list, -1, LVNI_SELECTED);
        auto& entries = state->entries;
        if (message == WM_NOTIFY && reinterpret_cast<NMHDR*>(lparam)->idFrom == IDC_JOURNEY_TRACKS &&
            reinterpret_cast<NMHDR*>(lparam)->code == LVN_ITEMCHANGED) {
            update_controls(window, *state, row);
            return TRUE;
        }
        if (message != WM_COMMAND) return FALSE;
        const auto command = LOWORD(wparam);
        if ((command == IDC_JOURNEY_MIN_DURATION || command == IDC_JOURNEY_MAX_DURATION) &&
            HIWORD(wparam) == EN_CHANGE) {
            clear_preview(window, *state);
            SetDlgItemTextW(window, IDC_JOURNEY_DURATION_HELP, duration_hint);
            return TRUE;
        }
        if (command == IDC_JOURNEY_BOUNDARY_WEIGHT && HIWORD(wparam) == EN_CHANGE) {
            clear_preview(window, *state);
            SetDlgItemTextW(window, IDC_JOURNEY_BOUNDARY_HELP, boundary_hint);
            return TRUE;
        }
        if (command == IDC_JOURNEY_BOUNDARIES && HIWORD(wparam) == BN_CLICKED) {
            clear_preview(window, *state);
            update_controls(window, *state, row);
            SetDlgItemTextW(window, IDC_JOURNEY_BOUNDARY_HELP, boundary_hint);
            return TRUE;
        }
        if (command == IDC_JOURNEY_PREVIEW) {
            show_preview(window, *state);
            return TRUE;
        }
        if (command == IDC_JOURNEY_AUTO ||
            (command == IDC_JOURNEY_AUTO_MAX && HIWORD(wparam) == CBN_SELCHANGE)) {
            const auto choice = SendDlgItemMessageW(window, IDC_JOURNEY_AUTO_MAX, CB_GETCURSEL, 0, 0);
            state->settings.auto_max.reset();
            if (IsDlgButtonChecked(window, IDC_JOURNEY_AUTO) == BST_CHECKED && choice != CB_ERR) {
                state->settings.auto_max = static_cast<unsigned>(choice);
            }
            clear_preview(window, *state);
            for (int index = 0; index + 1 < entries.size(); ++index) update_row(list, *state, index);
            update_controls(window, *state, row);
            return TRUE;
        }
        if (command == IDOK && (!read_durations(window, state->settings.durations) ||
                                !read_boundaries(window, state->settings))) return TRUE;
        if (command == IDOK) {
            last_duration_range.set({save_bound(state->settings.durations.minimum),
                                     save_bound(state->settings.durations.maximum)});
            last_boundary_enabled.set(state->settings.use_boundaries ? 1 : 0);
            last_boundary_weight.set(static_cast<int>(state->settings.boundary_weight * 10000.0 + 0.5));
            auto accepted_entries = std::move(state->entries);
            auto accepted_settings = state->settings;
            auto accepted_preview = std::move(state->preview_tracks);
            auto accepted = std::move(state->accepted);
            DestroyWindow(window);
            if (accepted) {
                try {
                    accepted(std::move(accepted_entries), accepted_settings, std::move(accepted_preview));
                } catch (const std::exception& error) {
                    popup_message::g_show(error.what(), "Foo Sonic MERT", popup_message::icon_error);
                }
            }
            return TRUE;
        }
        if (command == IDCANCEL) {
            DestroyWindow(window);
            return TRUE;
        }
        if (row < 0) return FALSE;
        if (command == IDC_JOURNEY_UP || command == IDC_JOURNEY_DOWN) {
            const int next = row + (command == IDC_JOURNEY_UP ? -1 : 1);
            if (next < 0 || static_cast<std::size_t>(next) >= entries.size()) return TRUE;
            // The counts belong to the gaps at these positions.
            clear_preview(window, *state);
            std::swap(entries[row].stop.path, entries[next].stop.path);
            std::swap(entries[row].title, entries[next].title);
            update_row(list, *state, row);
            update_row(list, *state, next);
            ListView_SetItemState(list, row, 0, LVIS_SELECTED | LVIS_FOCUSED);
            ListView_SetItemState(list, next, LVIS_SELECTED | LVIS_FOCUSED, LVIS_SELECTED | LVIS_FOCUSED);
            ListView_EnsureVisible(list, next, FALSE);
            SetFocus(list);
            update_controls(window, *state, next);
            return TRUE;
        }
        if (static_cast<std::size_t>(row + 1) >= entries.size()) return FALSE;
        if (command == IDC_JOURNEY_COUNT && HIWORD(wparam) == CBN_SELCHANGE) {
            const auto choice = SendDlgItemMessageW(window, IDC_JOURNEY_COUNT, CB_GETCURSEL, 0, 0);
            if (choice != CB_ERR) entries[row].stop.tracks_after = static_cast<unsigned>(choice);
            clear_preview(window, *state);
            update_row(list, *state, row);
            return TRUE;
        }
        if (command == IDC_JOURNEY_APPLY_ALL) {
            const auto count = entries[row].stop.tracks_after;
            clear_preview(window, *state);
            for (int index = 0; index + 1 < entries.size(); ++index) {
                entries[index].stop.tracks_after = count;
                update_row(list, *state, index);
            }
            return TRUE;
        }
        return FALSE;
    } catch (const std::exception& error) {
        const auto message = pfc::stringcvt::string_wide_from_utf8(error.what());
        MessageBoxW(window, message.get_ptr(), L"Foo Sonic MERT", MB_OK | MB_ICONERROR);
        DestroyWindow(window);
        return TRUE;
    } catch (...) {
        DestroyWindow(window);
        return TRUE;
    }
}

}

void edit_journey(std::vector<JourneyEntry> entries, JourneyOptions settings,
                  PreviewJourney preview, JourneyAccepted on_accept) {
    INITCOMMONCONTROLSEX controls{sizeof(controls), ICC_LISTVIEW_CLASSES};
    InitCommonControlsEx(&controls);
    const auto saved = last_duration_range.get();
    DurationRange selection{restore_bound(saved.minimum), restore_bound(saved.maximum)};
    if (selection.minimum && selection.maximum && *selection.minimum > *selection.maximum) selection = {};
    settings.durations = selection;
    settings.auto_max.reset();
    const auto stored_weight = last_boundary_weight.get();
    settings.use_boundaries = last_boundary_enabled.get() != 0;
    settings.boundary_weight = (stored_weight < 0 ? 0 : stored_weight > 10000 ? 10000 : stored_weight) / 10000.0;
    auto* state = new DialogState(std::move(entries), settings, std::move(preview), std::move(on_accept));
    const HWND window = CreateDialogParamW(core_api::get_my_instance(), MAKEINTRESOURCEW(IDD_JOURNEY),
        core_api::get_main_window(), dialog_proc, reinterpret_cast<LPARAM>(state));
    if (!window) {
        delete state;
        throw std::runtime_error("Could not open the sonic journey dialog.");
    }
    if (state->error) {
        auto error = state->error;
        DestroyWindow(window);
        std::rethrow_exception(error);
    }
    ShowWindow(window, SW_SHOW);
}

}
