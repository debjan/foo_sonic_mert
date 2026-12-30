#include <foobar2000/SDK/foobar2000.h>
#include <foobar2000/SDK/advconfig_impl.h>
#include <foobar2000/SDK/coreDarkMode.h>

#include "dialog_style.h"
#include "dj_stretch.h"
#include "index_dialog.h"
#include "journey_dialog.h"
#include "native_audio.h"
#include "resource.h"
#include "search.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <exception>
#include <numeric>
#include <ostream>
#include <random>
#include <stdexcept>
#include <string_view>
#include <utility>

DECLARE_COMPONENT_VERSION("Foo Sonic MERT", "1.2.3", "Find similar tracks, build sonic journeys, and connect playback with DJ Stretch.");
VALIDATE_COMPONENT_FILENAME("foo_sonic_mert.dll");

namespace {

constexpr GUID dj_stretch_group_id = {0xe8d1e189, 0x4ade, 0x4e2b, {0x91, 0x52, 0x86, 0xac, 0xd7, 0x2b, 0xce, 0x8f}};
constexpr GUID dj_stretch_action_id = {0xb3986ec2, 0x97c1, 0x4ace, {0xa7, 0xa5, 0x9f, 0xb8, 0x24, 0x49, 0xd5, 0x3e}};
constexpr GUID sonic_radio_action_id = {0x754e5cf6, 0x5824, 0x445c, {0x8a, 0xa0, 0xec, 0x64, 0xb4, 0xa6, 0x48, 0x67}};
constexpr GUID stretch_playlist_action_id = {0x04003661, 0x2d3c, 0x45b8, {0xbb, 0x7b, 0xd4, 0xcd, 0x69, 0x6b, 0xa9, 0xad}};
constexpr GUID dj_stretch_count_id = {0xc655309e, 0x9f56, 0x4bb0, {0xb8, 0x32, 0xe9, 0x09, 0x20, 0x6d, 0xd8, 0x73}};
constexpr GUID dj_stretch_auto_id = {0x69cecb6f, 0xb138, 0x4a99, {0x9b, 0x5d, 0xe8, 0x57, 0xb0, 0x1a, 0x61, 0xa3}};
constexpr GUID dj_stretch_auto_max_id = {0xc89afe5c, 0x04e9, 0x435d, {0xa5, 0x0a, 0x87, 0x24, 0xa5, 0x43, 0x26, 0xf7}};
constexpr GUID boundary_vectors_setting_id = {0x5f4b2c1d, 0x8a17, 0x4d3e, {0x9b, 0x62, 0x1e, 0x7c, 0x45, 0xa8, 0x30, 0xd9}};
constexpr GUID track_counts_action_id = {0xa0e1ebfe, 0x5497, 0x4ce5, {0x95, 0xf6, 0xe4, 0x08, 0x44, 0xcb, 0xc9, 0x56}};
constexpr GUID neighbor_count_id = {0xf8cd559c, 0xe283, 0x4b8a, {0xa6, 0x02, 0x3a, 0xcb, 0x3a, 0xa1, 0x89, 0x6a}};
constexpr GUID index_status_action_id = {0xe2ffdb35, 0x0c23, 0x4aa3, {0xbd, 0xc1, 0xbf, 0x36, 0x7c, 0x23, 0xeb, 0x04}};
constexpr GUID library_clusters_action_id = {0x062075ac, 0xac5c, 0x4410, {0x84, 0x4c, 0xd0, 0x50, 0xbd, 0xbf, 0xa8, 0xeb}};
constexpr GUID library_strange_action_id = {0x064bae24, 0xe4cf, 0x43c4, {0xb4, 0xab, 0xaa, 0x51, 0xd6, 0xc8, 0xb2, 0x00}};
constexpr GUID group_id = {0x36d0de6b, 0x0fd4, 0x466d, {0x9a, 0xf5, 0x5a, 0x08, 0x5c, 0x84, 0x41, 0xbf}};
constexpr GUID neighbor_menu_id = {0xb46392c7, 0x8df8, 0x4893, {0xb6, 0x1a, 0xb6, 0x74, 0x40, 0x47, 0x99, 0x14}};
constexpr GUID neighbor_choice_id = {0xb1b9e504, 0x0df7, 0x4d13, {0xae, 0xc0, 0xa7, 0xf5, 0xba, 0x8c, 0x8c, 0x85}};
constexpr GUID action_id = {0xeba225f4, 0xf95e, 0x4e65, {0x80, 0x80, 0x6d, 0x8a, 0x6b, 0x74, 0x95, 0xa5}};
constexpr GUID rocchio_action_id = {0x9e2f5b71, 0x3c48, 0x4a6d, {0xa2, 0x7b, 0x91, 0x5e, 0x4c, 0xd8, 0x63, 0x1f}};
constexpr GUID journey_action_id = {0xeba6ed9f, 0xc3e9, 0x456b, {0x85, 0xb0, 0x5b, 0xb1, 0xfc, 0x46, 0x6c, 0x0e}};
constexpr GUID discovery_action_id = {0x4064bde2, 0x3be0, 0x4820, {0xb4, 0x75, 0xb3, 0x42, 0x2f, 0x22, 0xfe, 0xe9}};
constexpr GUID albums_action_id = {0x5741c9f4, 0xdfca, 0x4b1a, {0xba, 0xda, 0x9c, 0x76, 0xbc, 0xf4, 0xb5, 0x70}};
constexpr GUID similarity_filter_action_id = {0x157d7801, 0x7ace, 0x425d, {0x83, 0x99, 0x20, 0xb1, 0xf5, 0x03, 0x65, 0xbf}};
constexpr GUID similarity_filter_id = {0x03e6a767, 0x779e, 0x40d2, {0x93, 0xa8, 0xc8, 0x8e, 0x21, 0xcb, 0xac, 0x52}};
constexpr GUID selection_index_action_id = {0x2c74c344, 0x2289, 0x484f, {0x9b, 0x88, 0x93, 0x04, 0xa2, 0x19, 0x4e, 0x2a}};
constexpr GUID library_group_id = {0xa4787d68, 0xf5fe, 0x499c, {0x91, 0x97, 0x91, 0xe8, 0x17, 0x51, 0x4c, 0xda}};
constexpr GUID index_action_id = {0x2a382b38, 0x264c, 0x4780, {0xbe, 0x80, 0x7e, 0x4f, 0xfc, 0xe4, 0x72, 0xb6}};
constexpr GUID index_workers_group_id = {0x01d71b32, 0x7d7a, 0x40da, {0x94, 0xd5, 0xc5, 0x09, 0x67, 0x72, 0xe5, 0x2d}};
constexpr GUID index_workers_setting_id = {0xfde93af9, 0xd3f2, 0x4b8e, {0xaa, 0xaa, 0xf2, 0xf5, 0xf7, 0xfc, 0x23, 0x89}};
constexpr GUID analysis_device_group_id = {0x3c9e7b52, 0x1d64, 0x4a0f, {0x8e, 0x27, 0x61, 0xb5, 0x4c, 0x93, 0xd0, 0x6a}};
constexpr GUID analysis_device_setting_id = {0x7a4f2d19, 0x3b8c, 0x4e6a, {0xa1, 0x9d, 0x54, 0xc2, 0x0b, 0x7e, 0x63, 0x5f}};
constexpr GUID preferences_id = {0x5c16fdd6, 0x646c, 0x4c80, {0xa7, 0xcd, 0x53, 0x96, 0x09, 0xf4, 0x56, 0xdf}};
constexpr GUID backend_id = {0xd0c6023b, 0x4f9b, 0x47eb, {0xa8, 0x19, 0x73, 0x27, 0x16, 0x6e, 0xe8, 0x99}};
constexpr GUID database_id = {0xaf3d0188, 0xfd3e, 0x4f23, {0x9e, 0x30, 0xa8, 0x6b, 0x27, 0xf6, 0x59, 0x30}};

contextmenu_group_popup_factory group(group_id, contextmenu_groups::root, "Foo Sonic MERT", 0);
contextmenu_group_popup_factory neighbor_menu(neighbor_menu_id, group_id, "Similar track count", 10);
mainmenu_group_popup_factory library_group(library_group_id, mainmenu_groups::library,
                                          mainmenu_commands::sort_priority_dontcare, "Foo Sonic MERT");
mainmenu_group_popup_factory index_workers_group(index_workers_group_id, library_group_id, 10, "Parallel analyses");
mainmenu_group_popup_factory analysis_device_group(analysis_device_group_id, library_group_id, 20, "Analysis device");
mainmenu_group_popup_factory playback_group(dj_stretch_group_id, mainmenu_groups::playback,
                                           mainmenu_commands::sort_priority_dontcare, "Foo Sonic MERT");
advconfig_branch_factory settings("Foo Sonic MERT", preferences_id, advconfig_entry::guid_branch_tools, 0);
advconfig_string_factory backend("Folder containing foo_sonic_mert engine", backend_id, preferences_id, 0, "");
advconfig_string_factory database("SQLite index path", database_id, preferences_id, 1, "");
advconfig_integer_factory dj_stretch_count("DJ Stretch tracks per transition", "foo_sonic_mert.dj_stretch_tracks",
    dj_stretch_count_id, preferences_id, 2, sonic::default_stretch_tracks, 0, sonic::max_intermediate_tracks);
advconfig_integer_factory neighbor_count("Similar tracks per search", "foo_sonic_mert.neighbor_count",
    neighbor_count_id, preferences_id, 3, sonic::default_neighbor_count, 1, sonic::max_neighbor_count);
advconfig_checkbox_factory dj_stretch_auto("DJ Stretch Auto mode", "foo_sonic_mert.dj_stretch_auto",
    dj_stretch_auto_id, preferences_id, 4, false);
advconfig_integer_factory dj_stretch_auto_max("DJ Stretch maximum tracks in Auto mode", "foo_sonic_mert.dj_stretch_auto_max",
    dj_stretch_auto_max_id, preferences_id, 5, sonic::default_stretch_tracks, 0, sonic::max_intermediate_tracks);
advconfig_checkbox_factory boundary_vectors("Calculate boundary vectors", "foo_sonic_mert.boundary_vectors",
    boundary_vectors_setting_id, preferences_id, 6, false);
cfg_var_modern::cfg_int index_workers(index_workers_setting_id, sonic::default_index_workers);
cfg_var_modern::cfg_int analysis_device(analysis_device_setting_id, 0);
cfg_var_modern::cfg_string similarity_filter(similarity_filter_id, "");

constexpr std::array index_worker_choices{1u, 2u, sonic::default_index_workers};
constexpr std::array analysis_device_choices{0, 1, 2};

unsigned configured_index_workers() {
    const auto count = index_workers.get();
    const auto choice = std::find(index_worker_choices.begin(), index_worker_choices.end(), count);
    return choice == index_worker_choices.end() ? sonic::default_index_workers : *choice;
}

std::filesystem::path engine_root(const std::filesystem::path& legacy) {
    const auto bundled = sonic::utf8_path(core_api::get_my_full_path()).parent_path() / L"engine";
    std::error_code ignored;
    return std::filesystem::is_regular_file(bundled / L"python" / L"pythonw.exe", ignored)
        ? bundled : legacy;
}

bool engine_has_file(const std::filesystem::path& root, const wchar_t* filename) {
    if (root.empty() || !root.is_absolute()) return false;
    std::error_code ignored;
    return std::filesystem::is_regular_file(
               root / L"packages" / L"onnxruntime" / L"capi" / filename, ignored) ||
           std::filesystem::is_regular_file(
               root / L".venv" / L"Lib" / L"site-packages" / L"onnxruntime" / L"capi" / filename, ignored);
}

bool device_available(int choice) {
    if (choice == 0 || choice == 1) return true;
    const auto root = engine_root(sonic::utf8_path(backend.get().c_str()));
    if (choice == 2) return engine_has_file(root, L"onnxruntime_providers_cuda.dll");
    return false;
}

std::vector<int> available_device_choices() {
    std::vector<int> choices;
    for (const auto choice : analysis_device_choices) {
        if (device_available(choice)) choices.push_back(choice);
    }
    return choices;
}

int configured_device_choice() {
    const auto value = analysis_device.get();
    const auto choice = std::find(analysis_device_choices.begin(), analysis_device_choices.end(), value);
    return choice == analysis_device_choices.end() || !device_available(*choice) ? 0 : *choice;
}

void set_device_name(int choice, pfc::string_base& out) {
    switch (choice) {
    case 1: out = "CPU"; break;
    case 2: out = "GPU (CUDA)"; break;
    default: out = "Auto"; break;
    }
}

std::wstring configured_device() {
    switch (configured_device_choice()) {
    case 1: return L"cpu";
    case 2: return L"cuda";
    default: return {};
    }
}

bool task_active = false; // Accessed on the foobar2000 main thread.

void show_error(const char* message) {
    popup_message::g_show(message, "Foo Sonic MERT", popup_message::icon_error);
}

constexpr auto task_busy_message = "Another Foo Sonic MERT task is already running.";

void activate_dialog_window(HWND window) {
    if (!window) return;
    if (IsIconic(window)) ShowWindow(window, SW_RESTORE);
    else ShowWindow(window, SW_SHOW);
    SetForegroundWindow(window);
}

search_filter_v2::ptr compile_similarity_filter(const char* query) {
    return search_filter_manager_v2::get()->create_ex(query, nullptr, search_filter_manager_v2::KFlagSuppressNotify);
}

struct SimilarityFilterDialog {
    fb2k::CCoreDarkModeHooks theme;
    std::exception_ptr error;
    HWND window = nullptr;
};

SimilarityFilterDialog* active_similarity_filter_dialog = nullptr;

INT_PTR CALLBACK similarity_filter_proc(HWND window, UINT message, WPARAM wparam, LPARAM lparam) {
    auto* state = reinterpret_cast<SimilarityFilterDialog*>(GetWindowLongPtrW(window, DWLP_USER));
    if (message == WM_INITDIALOG) {
        state = reinterpret_cast<SimilarityFilterDialog*>(lparam);
        SetWindowLongPtrW(window, DWLP_USER, reinterpret_cast<LONG_PTR>(state));
        state->window = window;
        modeless_dialog_manager::g_add(window);
        try {
            state->theme.AddDialogWithControls(window);
            sonic::apply_subtle_borders(window);
            uSetDlgItemText(window, IDC_SIMILARITY_QUERY, similarity_filter.get().c_str());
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
            if (active_similarity_filter_dialog == state) active_similarity_filter_dialog = nullptr;
            delete state;
        }
        return FALSE;
    }
    if (!state) return FALSE;
    if (message == WM_CLOSE || (message == WM_COMMAND && LOWORD(wparam) == IDCANCEL)) {
        DestroyWindow(window);
        return TRUE;
    }
    if (message != WM_COMMAND || LOWORD(wparam) != IDOK) return FALSE;

    try {
        const auto input = uGetDlgItemText(window, IDC_SIMILARITY_QUERY);
        const std::string_view text(input.c_str());
        const auto start = text.find_first_not_of(" \t");
        const auto query = start == std::string_view::npos ? std::string()
            : std::string(text.substr(start, text.find_last_not_of(" \t") - start + 1));
        if (!query.empty()) compile_similarity_filter(query.c_str());
        similarity_filter.set(query.c_str());
        DestroyWindow(window);
    } catch (const std::exception& error) {
        const auto detail = pfc::stringcvt::string_wide_from_utf8(error.what());
        MessageBoxW(window, detail.get_ptr(), L"Invalid foobar2000 query", MB_OK | MB_ICONERROR);
        SetFocus(GetDlgItem(window, IDC_SIMILARITY_QUERY));
    }
    return TRUE;
}

void edit_similarity_filter() {
    if (active_similarity_filter_dialog) {
        activate_dialog_window(active_similarity_filter_dialog->window);
        return;
    }
    auto* state = new SimilarityFilterDialog;
    active_similarity_filter_dialog = state;
    const HWND window = CreateDialogParamW(core_api::get_my_instance(), MAKEINTRESOURCEW(IDD_SIMILARITY_FILTER),
        core_api::get_main_window(), similarity_filter_proc, reinterpret_cast<LPARAM>(state));
    if (!window) {
        active_similarity_filter_dialog = nullptr;
        delete state;
        throw std::runtime_error("Could not open the similarity filter dialog.");
    }
    if (state->error) {
        auto error = state->error;
        DestroyWindow(window);
        std::rethrow_exception(error);
    }
    ShowWindow(window, SW_SHOW);
}

struct SeedChoice {
    std::filesystem::path path;
    std::string display;
    bool like = true;
};

struct SeedChoiceDialog {
    fb2k::CCoreDarkModeHooks theme;
    std::vector<SeedChoice> seeds;
    sonic::SearchRanking ranking = sonic::SearchRanking::rocchio;
    std::function<void(std::vector<SeedChoice>, sonic::SearchRanking)> accept;
    std::exception_ptr error;
};

std::string seed_row_text(const SeedChoice& seed) {
    return std::string(seed.like ? "Like       " : "Dislike    ") + seed.display;
}

void update_seed_summary(HWND window, const SeedChoiceDialog& state) {
    unsigned likes = 0;
    for (const auto& seed : state.seeds) likes += seed.like ? 1u : 0u;
    const auto total = static_cast<unsigned>(state.seeds.size());
    const auto summary = "Like: " + std::to_string(likes) + "   Dislike: " + std::to_string(total - likes);
    uSetDlgItemText(window, IDC_SEED_SUMMARY, summary.c_str());
}

void toggle_seed(HWND window, SeedChoiceDialog& state, int row) {
    if (row < 0 || static_cast<std::size_t>(row) >= state.seeds.size()) return;
    auto& seed = state.seeds[static_cast<std::size_t>(row)];
    seed.like = !seed.like;
    const auto text = seed_row_text(seed);
    const auto wide = pfc::stringcvt::string_wide_from_utf8(text.c_str());
    if (SendDlgItemMessageW(window, IDC_SEED_TRACKS, LB_DELETESTRING, static_cast<WPARAM>(row), 0) == LB_ERR ||
        SendDlgItemMessageW(window, IDC_SEED_TRACKS, LB_INSERTSTRING, static_cast<WPARAM>(row),
                            reinterpret_cast<LPARAM>(wide.get_ptr())) == LB_ERR) {
        throw std::runtime_error("Could not update the seed track role.");
    }
    SendDlgItemMessageW(window, IDC_SEED_TRACKS, LB_SETCURSEL, static_cast<WPARAM>(row), 0);
    update_seed_summary(window, state);
}

INT_PTR CALLBACK seed_choices_proc(HWND window, UINT message, WPARAM wparam, LPARAM lparam) {
    auto* state = reinterpret_cast<SeedChoiceDialog*>(GetWindowLongPtrW(window, DWLP_USER));
    if (message == WM_INITDIALOG) {
        state = reinterpret_cast<SeedChoiceDialog*>(lparam);
        SetWindowLongPtrW(window, DWLP_USER, reinterpret_cast<LONG_PTR>(state));
        modeless_dialog_manager::g_add(window);
        try {
            state->theme.AddDialogWithControls(window);
            sonic::apply_subtle_borders(window);
            for (const auto& seed : state->seeds) {
                const auto text = seed_row_text(seed);
                const auto wide = pfc::stringcvt::string_wide_from_utf8(text.c_str());
                if (SendDlgItemMessageW(window, IDC_SEED_TRACKS, LB_ADDSTRING, 0,
                                        reinterpret_cast<LPARAM>(wide.get_ptr())) == LB_ERR) {
                    throw std::runtime_error("Could not display the selected seed tracks.");
                }
            }
            SendDlgItemMessageW(window, IDC_SEED_TRACKS, LB_SETCURSEL, 0, 0);
            update_seed_summary(window, *state);
            CheckRadioButton(window, IDC_SEED_RANK_ROCCHIO, IDC_SEED_RANK_MULTI,
                state->ranking == sonic::SearchRanking::multi_seed
                    ? IDC_SEED_RANK_MULTI : IDC_SEED_RANK_ROCCHIO);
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
    if (!state) return FALSE;
    try {
        if (message == WM_CLOSE || (message == WM_COMMAND && LOWORD(wparam) == IDCANCEL)) {
            DestroyWindow(window);
            return TRUE;
        }
        if (message == WM_COMMAND && LOWORD(wparam) == IDC_SEED_TOGGLE) {
            toggle_seed(window, *state, static_cast<int>(
                SendDlgItemMessageW(window, IDC_SEED_TRACKS, LB_GETCURSEL, 0, 0)));
            return TRUE;
        }
        if (message == WM_COMMAND && LOWORD(wparam) == IDC_SEED_TRACKS && HIWORD(wparam) == LBN_DBLCLK) {
            toggle_seed(window, *state, static_cast<int>(
                SendDlgItemMessageW(window, IDC_SEED_TRACKS, LB_GETCURSEL, 0, 0)));
            return TRUE;
        }
        if (message == WM_COMMAND && LOWORD(wparam) == IDOK) {
            const bool has_like = std::ranges::any_of(state->seeds,
                [](const auto& seed) { return seed.like; });
            if (!has_like) {
                MessageBoxW(window, L"Keep at least one track set to Like.", L"Foo Sonic MERT",
                            MB_OK | MB_ICONINFORMATION);
                SetFocus(GetDlgItem(window, IDC_SEED_TRACKS));
                return TRUE;
            }
            const auto ranking = IsDlgButtonChecked(window, IDC_SEED_RANK_MULTI) == BST_CHECKED
                ? sonic::SearchRanking::multi_seed
                : sonic::SearchRanking::rocchio;
            auto seeds = std::move(state->seeds);
            auto accept = std::move(state->accept);
            DestroyWindow(window);
            if (accept) {
                try {
                    accept(std::move(seeds), ranking);
                } catch (const std::exception& error) {
                    show_error(error.what());
                }
            }
            return TRUE;
        }
    } catch (const std::exception& error) {
        show_error(error.what());
        DestroyWindow(window);
        return TRUE;
    } catch (...) {
        DestroyWindow(window);
        return TRUE;
    }
    return FALSE;
}

void edit_seed_choices(std::vector<SeedChoice> seeds, sonic::SearchRanking ranking,
                       std::function<void(std::vector<SeedChoice>, sonic::SearchRanking)> accept) {
    auto* state = new SeedChoiceDialog;
    state->seeds = std::move(seeds);
    state->ranking = ranking;
    state->accept = std::move(accept);
    const HWND window = CreateDialogParamW(core_api::get_my_instance(), MAKEINTRESOURCEW(IDD_SIMILARITY_SEEDS),
        core_api::get_main_window(), seed_choices_proc, reinterpret_cast<LPARAM>(state));
    if (!window) {
        delete state;
        throw std::runtime_error("Could not open the seed selection dialog.");
    }
    if (state->error) {
        auto error = state->error;
        DestroyWindow(window);
        std::rethrow_exception(error);
    }
    ShowWindow(window, SW_SHOW);
}

struct TrackCountsDialog {
    const bool include_stretch;
    unsigned neighbors = static_cast<unsigned>(neighbor_count.get());
    unsigned stretch = static_cast<unsigned>(dj_stretch_count.get());
    unsigned stretch_max = static_cast<unsigned>(dj_stretch_auto_max.get());
    bool stretch_auto = dj_stretch_auto.get();
    fb2k::CCoreDarkModeHooks theme;
    std::exception_ptr error;
    HWND window = nullptr;
};

TrackCountsDialog* active_track_counts_dialogs[2] = {};

void fill_track_counts(HWND window, int control, unsigned first, unsigned last, unsigned current) {
    for (auto count = first; count <= last; ++count) {
        const auto label = std::to_wstring(count);
        if (SendDlgItemMessageW(window, control, CB_ADDSTRING, 0, reinterpret_cast<LPARAM>(label.c_str())) < 0) {
            throw std::runtime_error("Could not populate the track count choices.");
        }
    }
    SendDlgItemMessageW(window, control, CB_SETCURSEL, current - first, 0);
}

void update_stretch_controls(HWND window) {
    const bool automatic = IsDlgButtonChecked(window, IDC_STRETCH_AUTO) == BST_CHECKED;
    EnableWindow(GetDlgItem(window, IDC_STRETCH_COUNT), !automatic);
    EnableWindow(GetDlgItem(window, IDC_STRETCH_AUTO_MAX), automatic);
}

INT_PTR CALLBACK track_counts_proc(HWND window, UINT message, WPARAM wparam, LPARAM lparam) {
    auto* state = reinterpret_cast<TrackCountsDialog*>(GetWindowLongPtrW(window, DWLP_USER));
    if (message == WM_INITDIALOG) {
        state = reinterpret_cast<TrackCountsDialog*>(lparam);
        SetWindowLongPtrW(window, DWLP_USER, reinterpret_cast<LONG_PTR>(state));
        state->window = window;
        modeless_dialog_manager::g_add(window);
        try {
            state->theme.AddDialogWithControls(window);
            sonic::apply_subtle_borders(window);
            fill_track_counts(window, IDC_NEIGHBOR_COUNT, 1, sonic::max_neighbor_count, state->neighbors);
            if (state->include_stretch) {
                fill_track_counts(window, IDC_STRETCH_COUNT, 0, sonic::max_intermediate_tracks, state->stretch);
                fill_track_counts(window, IDC_STRETCH_AUTO_MAX, 0, sonic::max_intermediate_tracks, state->stretch_max);
                CheckDlgButton(window, IDC_STRETCH_AUTO, state->stretch_auto ? BST_CHECKED : BST_UNCHECKED);
                update_stretch_controls(window);
            }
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
            auto& active = active_track_counts_dialogs[state->include_stretch ? 1 : 0];
            if (active == state) active = nullptr;
            delete state;
        }
        return FALSE;
    }
    if (!state) return FALSE;
    if (message == WM_CLOSE || (message == WM_COMMAND && LOWORD(wparam) == IDCANCEL)) {
        DestroyWindow(window);
        return TRUE;
    }
    if (message != WM_COMMAND) return FALSE;
    if (LOWORD(wparam) == IDC_STRETCH_AUTO && HIWORD(wparam) == BN_CLICKED) {
        update_stretch_controls(window);
        return TRUE;
    }
    if (LOWORD(wparam) != IDOK) return FALSE;
    const auto neighbors = SendDlgItemMessageW(window, IDC_NEIGHBOR_COUNT, CB_GETCURSEL, 0, 0);
    const auto stretch = state->include_stretch
        ? SendDlgItemMessageW(window, IDC_STRETCH_COUNT, CB_GETCURSEL, 0, 0) : 0;
    const auto stretch_max = state->include_stretch
        ? SendDlgItemMessageW(window, IDC_STRETCH_AUTO_MAX, CB_GETCURSEL, 0, 0) : 0;
    if (neighbors != CB_ERR && stretch != CB_ERR && stretch_max != CB_ERR) {
        state->neighbors = static_cast<unsigned>(neighbors) + 1;
        neighbor_count.set(state->neighbors);
        if (state->include_stretch) {
            state->stretch = static_cast<unsigned>(stretch);
            state->stretch_max = static_cast<unsigned>(stretch_max);
            state->stretch_auto = IsDlgButtonChecked(window, IDC_STRETCH_AUTO) == BST_CHECKED;
            dj_stretch_count.set(state->stretch);
            dj_stretch_auto_max.set(state->stretch_max);
            dj_stretch_auto.set(state->stretch_auto);
        }
        DestroyWindow(window);
    }
    return TRUE;
}

void edit_track_counts(bool include_stretch = true) {
    auto& active = active_track_counts_dialogs[include_stretch ? 1 : 0];
    if (active) {
        activate_dialog_window(active->window);
        return;
    }
    auto* state = new TrackCountsDialog{include_stretch};
    active = state;
    const auto dialog = include_stretch ? IDD_TRACK_COUNTS : IDD_NEIGHBOR_COUNT;
    const HWND window = CreateDialogParamW(core_api::get_my_instance(), MAKEINTRESOURCEW(dialog),
        core_api::get_main_window(), track_counts_proc, reinterpret_cast<LPARAM>(state));
    if (!window) {
        active = nullptr;
        delete state;
        throw std::runtime_error("Could not open the track counts dialog.");
    }
    if (state->error) {
        auto error = state->error;
        DestroyWindow(window);
        std::rethrow_exception(error);
    }
    ShowWindow(window, SW_SHOW);
}

constexpr std::array neighbor_presets{5u, 10u, 20u, 30u, 50u, 100u};

class NeighborCountCommand : public contextmenu_item_simple {
public:
    explicit NeighborCountCommand(unsigned count) : count_(count) {}

    GUID get_parent() override { return neighbor_menu_id; }
    double get_sort_priority() override { return count_ ? count_ : sonic::max_neighbor_count + 1; }
    unsigned get_num_items() override { return 1; }
    GUID get_item_guid(unsigned) override {
        auto guid = neighbor_choice_id;
        guid.Data1 += count_;
        return guid;
    }
    void get_item_name(unsigned, pfc::string_base& out) override {
        out = "";
        if (count_) out << count_ << " tracks";
        else out = "Custom…";
    }
    bool get_item_description(unsigned, pfc::string_base& out) override {
        out = "Set the result limit for both Foo Sonic MERT similarity searches.";
        return true;
    }
    bool context_get_display(unsigned index, metadb_handle_list_cref tracks, pfc::string_base& out,
                             unsigned& flags, const GUID&) override {
        if (!eligible(tracks)) return false;
        const auto current = neighbor_count.get();
        get_item_name(index, out);
        const bool custom_selected = !count_ &&
            std::find(neighbor_presets.begin(), neighbor_presets.end(), current) == neighbor_presets.end();
        if (custom_selected) {
            out = "Custom (";
            out << current << ")…";
        }
        if (current == count_ || custom_selected) flags |= FLAG_CHECKED | FLAG_RADIOCHECKED;
        return true;
    }
    void context_command(unsigned, metadb_handle_list_cref tracks, const GUID&) override {
        if (!eligible(tracks)) return;
        try {
            if (count_) neighbor_count.set(count_);
            else edit_track_counts(false);
        } catch (const std::exception& error) {
            show_error(error.what());
        }
    }

private:
    static bool eligible(metadb_handle_list_cref tracks) {
        return tracks.get_count() == 1 && tracks[0]->get_subsong_index() == 0;
    }
    const unsigned count_;
};

service_factory_single_t<NeighborCountCommand> neighbor_five(neighbor_presets[0]);
service_factory_single_t<NeighborCountCommand> neighbor_ten(neighbor_presets[1]);
service_factory_single_t<NeighborCountCommand> neighbor_twenty(neighbor_presets[2]);
service_factory_single_t<NeighborCountCommand> neighbor_thirty(neighbor_presets[3]);
service_factory_single_t<NeighborCountCommand> neighbor_fifty(neighbor_presets[4]);
service_factory_single_t<NeighborCountCommand> neighbor_hundred(neighbor_presets[5]);
service_factory_single_t<NeighborCountCommand> neighbor_custom(0u);

struct Configuration {
    std::filesystem::path root;
    std::filesystem::path index;
    bool create_index = false;
};

Configuration configuration() {
    const auto legacy = sonic::utf8_path(backend.get().c_str());
    const auto root = engine_root(legacy);
    std::error_code ignored;
    auto path = sonic::utf8_path(database.get().c_str());
    if (!path.empty()) return {root, std::move(path), false};
    if (legacy.is_absolute()) {
        auto old_index = legacy / L"data" / L"sonic.sqlite3";
        if (std::filesystem::is_regular_file(old_index, ignored)) return {root, std::move(old_index), false};
    }
    pfc::string8 profile;
    if (!filesystem::g_get_native_path(core_api::get_profile_path(), profile)) {
        throw std::runtime_error("Could not find the local foobar2000 profile for the Foo Sonic MERT index.");
    }
    return {root, sonic::utf8_path(profile.c_str()) / L"foo_sonic_mert" / L"sonic.sqlite3", true};
}

void start_task(const threaded_process_callback::ptr& callback, unsigned flags, const char* title) {
    task_active = true;
    try {
        threaded_process::g_run_modeless(callback,
            flags | threaded_process::flag_show_abort | threaded_process::flag_show_delayed |
                threaded_process::flag_show_item,
            core_api::get_main_window(), title);
    } catch (...) {
        task_active = false;
        throw;
    }
}

void create_result_playlist(const std::string& display_name, metadb_handle_list_cref tracks) {
    const auto manager = playlist_manager::get();
    const auto name = "Foo Sonic MERT - " + display_name;
    const auto slot = manager->create_playlist(name.c_str(), name.size(), manager->get_playlist_count());
    if (slot == SIZE_MAX) throw std::runtime_error("Could not create the result playlist.");
    if (!manager->playlist_add_items(slot, tracks, bit_array_false())) {
        manager->remove_playlist(slot);
        throw std::runtime_error("Could not add the results to the playlist.");
    }
    manager->set_active_playlist(slot);
}

std::vector<sonic::JourneyStop> journey_stops(const std::vector<sonic::JourneyEntry>& entries) {
    std::vector<sonic::JourneyStop> stops;
    stops.reserve(entries.size());
    for (const auto& entry : entries) stops.push_back(entry.stop);
    return stops;
}

std::size_t write_index_paths(std::ostream& manifest, metadb_handle_list_cref items,
                              threaded_process_status& status, abort_callback& abort);

class PlaylistSearch : public threaded_process_callback {
public:
    PlaylistSearch(sonic::SearchRequest request, std::string display_name, std::vector<sonic::JourneyStop> stops,
                   sonic::JourneyOptions settings, bool preview = false, const char* query = "")
        : request_(std::move(request)), display_name_(std::move(display_name)),
          stops_(std::move(stops)), settings_(settings), preview_(preview) {
        if (*query) {
            filter_ = compile_similarity_filter(query);
            library_search_ = search_index_manager::get()->get_library_index();
        }
        if (settings_.durations.active() && std::ranges::any_of(stops_, [&](const auto& stop) {
                return settings_.auto_max.value_or(stop.tracks_after) > 0;
            })) {
            library_manager::get()->get_all_items(library_items_);
        }
    }

    void run(threaded_process_status& status, abort_callback& abort) override {
        status.set_item(display_name_.c_str());
        try {
            const auto check_abort = [&] { abort.check(); };
            if (stops_.empty()) log_search("Starting search.");
            sonic::WriteLibraryPaths candidates;
            if (filter_.is_valid()) {
                candidates = [&](std::ostream& output) {
                    status.set_item("Applying the foobar2000 Media Library query");
                    const auto matches = library_search_->search(filter_, nullptr, 0, abort);
                    const auto count = write_index_paths(output, matches->as_list_of<metadb_handle>(), status, abort);
                    const auto message = "The Media Library query matched " + std::to_string(count) + " local tracks.";
                    log_search(message.c_str());
                    status.set_item(display_name_.c_str());
                    return count;
                };
            }
            const auto results = stops_.empty() ? sonic::find_neighbors(request_, check_abort,
                    [&](const std::string& message) { log_search(message.c_str()); }, candidates)
                : sonic::find_journey(request_.root, request_.database, stops_, settings_,
                    [&](std::ostream& output) { write_durations(output, status, abort); },
                    [&](size_t completed, size_t total) {
                    status.set_progress(completed, total);
                    if (completed < total) {
                        const auto label = "Connecting pair " + std::to_string(completed + 1) +
                            " of " + std::to_string(total);
                        status.set_item(label.c_str());
                    }
                }, check_abort);
            if (!stops_.empty()) status.set_item("Checking the tracks before creating the playlist");
            const bool stretch_playlist = settings_.allow_repeated_stops && !settings_.auto_max;
            std::size_t next_stop = 0, stop = 0;
            for (std::size_t position = 0; position < results.size(); ++position) {
                abort.check();
                const auto& filename = results[position];
                const bool source_track = stretch_playlist && position == next_stop;
                if (source_track) next_stop += 1 + stops_[stop++].tracks_after;
                std::error_code error;
                if (!sonic::is_local_audio_file(sonic::utf8_path(filename), error)) {
                    if (stretch_playlist && !source_track) {
                        console::print("Foo Sonic MERT DJ Stretch: Skipped unavailable intermediate track: ", filename.c_str());
                        ++skipped_intermediates_;
                        continue;
                    }
                    if (!stops_.empty()) {
                        auto detail = "Could not access a track in the journey:\n" + filename;
                        if (error) detail += "\nFile check error: " + std::to_string(error.value());
                        throw std::runtime_error(detail);
                    }
                    continue;
                }
                pfc::string8 canonical;
                filesystem::g_get_canonical_path(filename.c_str(), canonical);
                handles_.add_item(metadb::get()->handle_create(canonical.c_str(), 0));
            }
        } catch (const exception_aborted&) {
            throw;
        } catch (const std::exception& error) {
            error_ = error.what();
        }
    }

    void on_done(ctx_t, bool aborted) override {
        if (preview_) return;
        task_active = false;
        if (aborted) {
            if (stops_.empty()) log_search("Search canceled.");
            return;
        }
        if (!error_.empty()) {
            if (stops_.empty()) log_search(("Search failed. " + error_).c_str());
            show_error(error_.c_str());
            return;
        }
        if (handles_.get_count() == 0) {
            const auto* message = filter_.is_valid()
                ? "No accessible tracks in the Foo Sonic MERT index matched the Media Library query."
                : "No accessible neighbors were found in the index.";
            if (stops_.empty()) log_search(message);
            show_error(message);
            return;
        }

        try {
            create_result_playlist(display_name_, handles_);
            if (stops_.empty()) {
                const auto message = "Added " + std::to_string(handles_.get_count()) + " tracks to the result playlist.";
                log_search(message.c_str());
            }
            if (skipped_intermediates_) {
                const auto message = "Playlist created. Unavailable intermediate tracks skipped: " +
                    std::to_string(skipped_intermediates_) + ". See View > Console for their paths.";
                popup_message::g_show(message.c_str(), "Foo Sonic MERT - DJ Stretch");
            }
        } catch (const std::exception& error) {
            if (stops_.empty()) log_search((std::string("Could not create the playlist. ") + error.what()).c_str());
            show_error(error.what());
        }
    }

    metadb_handle_list_cref preview_tracks() const {
        if (!error_.empty()) throw std::runtime_error(error_);
        if (handles_.get_count() < 2) throw std::runtime_error("No sonic journey could be previewed.");
        return handles_;
    }

private:
    void log_search(const char* message) const {
        console::print(request_.discovery ? "Foo Sonic MERT Discovery: " : "Foo Sonic MERT Similarity: ", message);
    }

    void write_durations(std::ostream& output, threaded_process_status& status, abort_callback& abort) {
        status.set_item("Reading track durations from the media library");
        const auto total = library_items_.get_count();
        pfc::string8 native;
        for (t_size index = 0; index < total; ++index) {
            abort.check();
            if (index % 2048 == 0) status.set_progress(index, total);
            const auto& track = library_items_[index];
            if (track->get_subsong_index() != 0) continue;
            metadb_info_container::ptr info;
            if (!track->get_info_ref(info)) continue;
            const double seconds = info->info().get_length();
            if (!(seconds > 0) || !std::isfinite(seconds) ||
                !filesystem::g_get_native_path(track->get_path(), native, abort)) continue;
            const std::string_view path(native.c_str());
            if (path.empty() || path.find_first_of("\t\r\n") != std::string_view::npos) continue;
            output << seconds << '\t' << path << '\n';
        }
        library_items_.remove_all();
    }

    sonic::SearchRequest request_;
    std::string display_name_;
    std::vector<sonic::JourneyStop> stops_;
    sonic::JourneyOptions settings_;
    bool preview_;
    search_filter_v2::ptr filter_;
    search_index::ptr library_search_;
    metadb_handle_list library_items_;
    metadb_handle_list handles_;
    std::size_t skipped_intermediates_ = 0;
    std::string error_;
};

class LibraryDiscoverySearch : public threaded_process_callback {
public:
    LibraryDiscoverySearch(sonic::SearchRequest request, sonic::LibraryDiscoveryMode mode,
                           std::filesystem::path source, unsigned limit, std::string display_name)
        : request_(std::move(request)), mode_(mode), source_(std::move(source)), limit_(limit),
          display_name_(std::move(display_name)) {
        if (mode_ == sonic::LibraryDiscoveryMode::albums) {
            library_manager::get()->get_all_items(library_items_);
        }
    }

    void run(threaded_process_status& status, abort_callback& abort) override {
        status.set_item(display_name_.c_str());
        try {
            const auto check_abort = [&] { abort.check(); };
            sonic::WriteLibraryTags write_tags;
            if (mode_ == sonic::LibraryDiscoveryMode::albums) {
                write_tags = [&](std::ostream& output) {
                    status.set_item("Reading tags from the media library");
                    const auto total = library_items_.get_count();
                    pfc::string8 native;
                    const auto field = [](const file_info& info, const char* name) {
                        const char* value = info.meta_get(name, 0);
                        std::string text = value ? value : "";
                        std::replace_if(text.begin(), text.end(), [](char c) {
                            return c == '\t' || c == '\r' || c == '\n';
                        }, ' ');
                        return text;
                    };
                    for (t_size index = 0; index < total; ++index) {
                        abort.check();
                        if (index % 2048 == 0 && total) status.set_progress(index, total);
                        const auto& track = library_items_[index];
                        if (track->get_subsong_index() != 0) continue;
                        metadb_info_container::ptr container;
                        if (!track->get_info_ref(container)) continue;
                        if (!filesystem::g_get_native_path(track->get_path(), native, abort)) continue;
                        const std::string_view path(native.c_str());
                        if (path.empty() || path.find_first_of("\t\r\n") != std::string_view::npos) continue;
                        const auto& info = container->info();
                        auto recording_id = field(info, "MUSICBRAINZ_TRACKID");
                        if (recording_id.empty()) recording_id = field(info, "MUSICBRAINZ_RECORDINGID");
                        const double seconds = info.get_length();
                        output << field(info, "ARTIST") << '\t' << field(info, "TITLE") << '\t'
                               << field(info, "ALBUM") << '\t' << field(info, "ALBUM ARTIST") << '\t'
                               << recording_id << '\t';
                        if (seconds > 0 && std::isfinite(seconds)) output << seconds;
                        output << '\t' << path << '\n';
                    }
                    status.set_progress(1, 1);
                };
            }
            const auto results = sonic::find_library_tracks(request_, mode_, source_, limit_, check_abort,
                [&](const std::string& message) {
                    console::print("Foo Sonic MERT Discovery: ", message.c_str());
                    status.set_item(message.c_str());
                }, write_tags);
            for (const auto& filename : results) {
                abort.check();
                std::error_code error;
                if (!sonic::is_local_audio_file(sonic::utf8_path(filename), error)) continue;
                pfc::string8 canonical;
                filesystem::g_get_canonical_path(filename.c_str(), canonical);
                handles_.add_item(metadb::get()->handle_create(canonical.c_str(), 0));
            }
        } catch (const exception_aborted&) {
            throw;
        } catch (const std::exception& error) {
            error_ = error.what();
        }
    }

    void on_done(ctx_t, bool aborted) override {
        task_active = false;
        if (aborted) return;
        if (!error_.empty()) {
            show_error(error_.c_str());
            return;
        }
        if (handles_.get_count() == 0) {
            show_error("No accessible tracks were found for this library discovery mode.");
            return;
        }
        try {
            create_result_playlist(display_name_, handles_);
        } catch (const std::exception& error) {
            show_error(error.what());
        }
    }

private:
    sonic::SearchRequest request_;
    sonic::LibraryDiscoveryMode mode_;
    std::filesystem::path source_;
    unsigned limit_;
    std::string display_name_;
    metadb_handle_list library_items_;
    metadb_handle_list handles_;
    std::string error_;
};

void start_selection_index(metadb_handle_list_cref tracks);

class SonicCommand : public contextmenu_item_simple {
    enum Command { similar, journey, discovery, rocchio, albums, index_selection, edit_filter };

public:
    GUID get_parent() override { return group_id; }
    unsigned get_num_items() override { return 7; }
    GUID get_item_guid(unsigned index) override {
        switch (index) {
            case journey: return journey_action_id;
            case discovery: return discovery_action_id;
            case rocchio: return rocchio_action_id;
            case albums: return albums_action_id;
            case index_selection: return selection_index_action_id;
            case edit_filter: return similarity_filter_action_id;
            default: return action_id;
        }
    }
    void get_item_name(unsigned index, pfc::string_base& out) override {
        switch (index) {
            case journey: out = "Create sonic journey"; break;
            case discovery: out = "Discover similar tracks"; break;
            case rocchio: out = "More like this, less like that…"; break;
            case albums: out = "Albums like this one"; break;
            case index_selection: out = "Index current selection"; break;
            case edit_filter: out = "Similarity filter…"; break;
            default: out = "Find 20 similar tracks"; break;
        }
    }
    bool get_item_description(unsigned index, pfc::string_base& out) override {
        switch (index) {
            case journey: out = "Arrange the selected tracks and connect them using the Foo Sonic MERT index."; break;
            case discovery: out = "Find similar tracks with more variety across artists and albums."; break;
            case rocchio: out = "Choose selected tracks to seek or avoid, then find tracks matching their combined sound or each individual liked sound."; break;
            case albums: out = "Find albums whose combined sound is similar to the selected track."; break;
            case index_selection: out = "Add selected files to the Foo Sonic MERT index and reuse unchanged entries."; break;
            case edit_filter: out = "Limit both Foo Sonic MERT similarity searches with a foobar2000 Media Library query."; break;
            default: out = "Find similar tracks in the Foo Sonic MERT index and open them in a new playlist. With several tracks selected, matches their combined sound."; break;
        }
        return true;
    }
    bool context_get_display(unsigned index, metadb_handle_list_cref tracks, pfc::string_base& out,
                             unsigned& flags, const GUID&) override {
        if (!valid_selection(index, tracks)) return false;
        if (index == similar) {
            if (tracks.get_count() > 1) out << "Find " << neighbor_count.get() << " tracks similar to the selection";
            else out << "Find " << neighbor_count.get() << " similar tracks";
        } else if (index == discovery) {
            if (tracks.get_count() > 1) {
                out << "Discover tracks similar to the selection (up to " << neighbor_count.get() << ")";
            } else {
                out << "Discover similar tracks (up to " << neighbor_count.get() << ")";
            }
        } else get_item_name(index, out);
        if (index == edit_filter && !similarity_filter.get().is_empty()) flags |= FLAG_CHECKED;
        if (task_active) flags |= FLAG_DISABLED_GRAYED;
        return true;
    }

    void context_command(unsigned index, metadb_handle_list_cref tracks, const GUID&) override {
        if (task_active || !valid_selection(index, tracks)) return;
        try {
            if (index == index_selection) {
                start_selection_index(tracks);
                return;
            }
            if (index == edit_filter) {
                edit_similarity_filter();
                return;
            }
            titleformat_object::ptr title;
            titleformat_compiler::get()->compile_safe(title, "[%artist% - ]%title%");
            const bool is_journey = index == journey;
            const bool is_discovery = index == discovery;
            const bool is_rocchio = index == rocchio;
            const auto launch = [is_journey, is_discovery, is_rocchio](
                sonic::SearchRequest request, std::string name, std::vector<sonic::JourneyStop> stops,
                sonic::JourneyOptions settings, pfc::string8 query) {
                if (task_active) {
                    show_error(task_busy_message);
                    return;
                }
                auto callback = fb2k::service_new<PlaylistSearch>(
                    std::move(request), std::move(name), std::move(stops), std::move(settings), false, query.c_str());
                const auto task_title = is_journey ? "Foo Sonic MERT - Creating a sonic journey"
                    : is_rocchio ? "Foo Sonic MERT - Finding tracks like and unlike the selection"
                    : is_discovery ? "Foo Sonic MERT - Discovering similar tracks" : "Foo Sonic MERT - Finding similar tracks";
                start_task(callback, is_journey ? threaded_process::flag_show_progress : 0, task_title);
            };
            sonic::SearchRequest request;
            sonic::JourneyOptions settings;
            auto config = configuration();
            request.root = std::move(config.root);
            request.database = std::move(config.index);
            request.device = configured_device();
            settings.device = request.device;
            if (index == albums) {
                auto [path, display] = selected_track(tracks[0], title);
                auto callback = fb2k::service_new<LibraryDiscoverySearch>(
                    std::move(request), sonic::LibraryDiscoveryMode::albums, std::move(path),
                    static_cast<unsigned>(neighbor_count.get()), "Albums like " + display);
                start_task(callback, threaded_process::flag_show_progress,
                           "Foo Sonic MERT - Finding similar albums");
                return;
            }
            if (is_journey) {
                std::vector<sonic::JourneyEntry> entries;
                entries.reserve(tracks.get_count());
                for (t_size i = 0; i < tracks.get_count(); ++i) {
                    auto [path, display] = selected_track(tracks[i], title);
                    entries.push_back({{std::move(path)}, std::move(display)});
                }
                entries.back().stop.tracks_after = 0;
                sonic::edit_journey(std::move(entries), settings,
                    [request](HWND dialog, const std::vector<sonic::JourneyEntry>& entries,
                              const sonic::JourneyOptions& options, metadb_handle_list& result) {
                        try {
                            if (task_active) {
                                const auto message = pfc::stringcvt::string_wide_from_utf8(task_busy_message);
                                MessageBoxW(dialog, message.get_ptr(), L"Foo Sonic MERT", MB_OK | MB_ICONINFORMATION);
                                return false;
                            }
                            const pfc::vartoggle_t<bool> active(task_active, true);
                            auto callback = fb2k::service_new<PlaylistSearch>(
                                request, "Preparing the journey", journey_stops(entries), options, true);
                            if (!threaded_process::g_run_modal(callback,
                                threaded_process::flag_show_abort | threaded_process::flag_show_progress |
                                    threaded_process::flag_show_item,
                                dialog, "Foo Sonic MERT - Previewing the journey")) return false;
                            result.add_items(callback->preview_tracks());
                            return true;
                        } catch (const std::exception& error) {
                            const auto message = pfc::stringcvt::string_wide_from_utf8(error.what());
                            MessageBoxW(dialog, message.get_ptr(), L"Foo Sonic MERT", MB_OK | MB_ICONERROR);
                            return false;
                        }
                    },
                    [request, launch](std::vector<sonic::JourneyEntry> entries,
                                      const sonic::JourneyOptions& options, metadb_handle_list preview) {
                        try {
                            const auto name = entries.front().title + " → " + entries.back().title;
                            if (preview.get_count() != 0) {
                                if (task_active) {
                                    show_error(task_busy_message);
                                    return;
                                }
                                for (const auto& track : preview) {
                                    pfc::string8 native;
                                    std::error_code error;
                                    if (!filesystem::g_get_native_path(track->get_path(), native) ||
                                        !sonic::is_local_audio_file(sonic::utf8_path(native.c_str()), error)) {
                                        throw std::runtime_error(
                                            std::string("Could not access a track from the preview:\n") +
                                            track->get_path() + "\nPreview the journey again.");
                                    }
                                }
                                create_result_playlist(name, preview);
                                return;
                            }
                            launch(request, name, journey_stops(entries), options, pfc::string8());
                        } catch (const std::exception& error) {
                            show_error(error.what());
                        }
                    });
                return;
            }
            request.discovery = is_discovery;
            request.limit = static_cast<unsigned>(neighbor_count.get());
            if (is_rocchio) {
                std::vector<SeedChoice> seeds;
                seeds.reserve(tracks.get_count());
                for (t_size i = 0; i < tracks.get_count(); ++i) {
                    auto [path, label] = selected_track(tracks[i], title);
                    seeds.push_back({std::move(path), std::move(label), true});
                }
                edit_seed_choices(std::move(seeds), sonic::SearchRanking::rocchio,
                    [request, settings, launch](std::vector<SeedChoice> seeds, sonic::SearchRanking ranking) {
                        try {
                            auto search_request = request;
                            search_request.ranking = ranking;
                            unsigned liked = 0, disliked = 0;
                            for (auto& seed : seeds) {
                                if (seed.like) {
                                    search_request.seeds.push_back(std::move(seed.path));
                                    ++liked;
                                } else {
                                    search_request.dislikes.push_back(std::move(seed.path));
                                    ++disliked;
                                }
                            }
                            const auto name = "Selection (" + std::to_string(liked) +
                                (liked == 1 ? " like, " : " likes, ") + std::to_string(disliked) +
                                (disliked == 1 ? " dislike)" : " dislikes)");
                            launch(std::move(search_request), name, {}, settings, similarity_filter.get());
                        } catch (const std::exception& error) {
                            show_error(error.what());
                        }
                    });
                return;
            }
            std::string name;
            std::string display;
            for (t_size i = 0; i < tracks.get_count(); ++i) {
                auto [path, label] = selected_track(tracks[i], title);
                if (i == 0) display = std::move(label);
                request.seeds.push_back(std::move(path));
            }
            if (tracks.get_count() == 1) {
                name = is_discovery ? "Discovery - " + display : std::move(display);
            } else {
                const auto prefix = is_discovery ? "Discovery - Selection (" : "Selection (";
                name = prefix + std::to_string(tracks.get_count()) + " tracks)";
            }
            launch(std::move(request), std::move(name), {}, settings, similarity_filter.get());
        } catch (const std::exception& error) {
            show_error(error.what());
        }
    }

private:
    static bool valid_selection(unsigned index, metadb_handle_list_cref tracks) {
        if (index == index_selection) return tracks.get_count() > 0;
        if (index == edit_filter) return tracks.get_count() == 1;
        if (index == albums && tracks.get_count() != 1) return false;
        if (tracks.get_count() == 0) return false;
        if (index == journey && tracks.get_count() < 2) return false;
        for (t_size i = 0; i < tracks.get_count(); ++i) {
            if (tracks[i]->get_subsong_index() != 0) return false;
        }
        return true;
    }

    static std::pair<std::filesystem::path, std::string> selected_track(
        const metadb_handle_ptr& item, const titleformat_object::ptr& title) {
        pfc::string8 native_path, display;
        if (!filesystem::g_get_native_path(item->get_path(), native_path)) {
            throw std::runtime_error("Select tracks stored in local audio files.");
        }
        item->format_title(nullptr, display, title, nullptr);
        return {sonic::utf8_path(native_path.c_str()), std::string(display.c_str())};
    }
};

contextmenu_item_factory_t<SonicCommand> command;

std::size_t write_index_paths(std::ostream& manifest, metadb_handle_list_cref items,
                              threaded_process_status& status, abort_callback& abort) {
    const auto total = items.get_count();
    std::size_t submitted = 0;
    pfc::string8 native;
    for (std::size_t index = 0; index < total; ++index) {
        abort.check();
        if (index % 1024 == 0) status.set_progress(index, total);
        const auto& item = items[index];
        if (item->get_subsong_index() != 0 ||
            !filesystem::g_get_native_path(item->get_path(), native, abort)) continue;
        const std::string_view filename(native.c_str());
        if (filename.empty() || filename.find_first_of("\r\n") != std::string_view::npos) continue;
        manifest << filename << '\n';
        ++submitted;
    }
    return submitted;
}

class IndexTracks : public threaded_process_callback {
public:
    explicit IndexTracks(Configuration config) : config_(std::move(config)) {
        library_manager::get()->get_all_items(items_);
    }

    IndexTracks(Configuration config, metadb_handle_list_cref tracks)
        : config_(std::move(config)), selection_(true) {
        items_.add_items(tracks);
    }

    bool empty() const { return items_.get_count() == 0; }

    void run(threaded_process_status& status, abort_callback& abort) override {
        try {
            result_ = sonic::index_library(config_.root, config_.index, workers_, [&](std::ostream& manifest) {
                status.set_item(selection_ ? "Collecting selected files" : "Collecting files from the media library");
                const auto submitted = write_index_paths(manifest, items_, status, abort);
                skipped_ = items_.get_count() - submitted;
                return submitted;
            }, [&](std::size_t examined, std::size_t total, std::size_t indexed) {
                status.set_progress(examined, total);
                const auto message = "Checked " + std::to_string(examined) + " of " +
                    std::to_string(total) + " files. Indexed " + std::to_string(indexed) + ".";
                status.set_item(message.c_str());
            }, [&] { abort.check(); }, config_.create_index,
            [&](const auto& directory) { sonic::serve_native_decode(directory, abort); }, device_,
            [](const std::string& device) {
                const auto message = "Foo Sonic MERT: Indexing on " + device + ".";
                console::print(message.c_str());
            }, boundaries_);
        } catch (const exception_aborted&) {
            throw;
        } catch (const std::exception& error) {
            error_ = error.what();
        }
    }

    void on_done(ctx_t, bool aborted) override {
        task_active = false;
        if (aborted) return;
        if (!error_.empty()) {
            show_error(error_.c_str());
            return;
        }
        const auto message = "Indexed " + std::to_string(result_.indexed) +
            " new or changed files. Reused " + std::to_string(result_.unchanged) + " entries.\n" +
            std::to_string(result_.silent) + " silent files excluded.\n" +
            std::to_string(result_.failed) + " errors during this update, " +
            std::to_string(result_.known_errors) + " existing errors, " +
            std::to_string(result_.deferred) + " unavailable or changed during indexing, " +
            std::to_string(result_.skipped + skipped_) + (selection_ ? " unsupported selected items." : " unsupported library items.");
        popup_message::g_show(message.c_str(), selection_ ? "Foo Sonic MERT - Index current selection" : "Foo Sonic MERT");
    }

private:
    Configuration config_;
    const unsigned workers_ = configured_index_workers();
    const std::wstring device_ = configured_device();
    const bool boundaries_ = boundary_vectors.get();
    metadb_handle_list items_;
    bool selection_ = false;
    sonic::IndexSummary result_;
    std::size_t skipped_ = 0;
    std::string error_;
};

void start_selection_index(metadb_handle_list_cref tracks) {
    auto callback = fb2k::service_new<IndexTracks>(configuration(), tracks);
    start_task(callback, threaded_process::flag_show_progress, "Foo Sonic MERT - Indexing selected tracks");
}

enum class IndexOperation { status, retry, backfill, unindexed };

class IndexMaintenance : public threaded_process_callback {
public:
    IndexMaintenance(const Configuration& config, IndexOperation operation) : config_(config), operation_(operation) {
        if (operation_ != IndexOperation::retry && operation_ != IndexOperation::backfill) {
            library_manager::get()->get_all_items(items_);
        }
    }

    void run(threaded_process_status& status, abort_callback& abort) override {
        try {
            const auto guard = [&] { abort.check(); };
            if (operation_ == IndexOperation::retry) {
                status.set_item("Finding previously failed files");
                summary_ = sonic::retry_index_errors(config_.root, config_.index, workers_,
                    [&](std::size_t examined, std::size_t total, std::size_t recovered) {
                        if (total) status.set_progress(examined, total);
                        const auto label = "Checked " + std::to_string(examined) + " of " +
                            std::to_string(total) + " failed files. Recovered " + std::to_string(recovered) + ".";
                        status.set_item(label.c_str());
                    }, guard, [&](const auto& directory) { sonic::serve_native_decode(directory, abort); }, device_,
                    [](const std::string& device) {
                        const auto message = "Foo Sonic MERT: Retrying failed files on " + device + ".";
                        console::print(message.c_str());
                    });
            } else if (operation_ == IndexOperation::backfill) {
                status.set_item("Computing journey boundary vectors");
                backfill_ = sonic::backfill_index_boundaries(config_.root, config_.index, workers_,
                    [&](std::size_t examined, std::size_t total, std::size_t computed) {
                        if (total) status.set_progress(examined, total);
                        const auto label = "Checked " + std::to_string(examined) + " of " +
                            std::to_string(total) + " tracks. Computed " + std::to_string(computed) +
                            " boundary vectors.";
                        status.set_item(label.c_str());
                    }, guard, [&](const auto& directory) { sonic::serve_native_decode(directory, abort); }, device_,
                    [](const std::string& device) {
                        const auto message = "Foo Sonic MERT: Backfilling journey boundaries on " + device + ".";
                        console::print(message.c_str());
                    });
            } else {
                std::function<void(const std::string&)> add_unindexed;
                if (operation_ == IndexOperation::unindexed) {
                    add_unindexed = [&](const std::string& filename) {
                        pfc::string8 canonical;
                        filesystem::g_get_canonical_path(filename.c_str(), canonical);
                        unindexed_.add_item(metadb::get()->handle_create(canonical.c_str(), 0));
                    };
                }
                std::size_t skipped = 0;
                report_ = sonic::read_index_status(config_.root, config_.index, [&](std::ostream& manifest) {
                    status.set_item("Collecting files from the media library");
                    const auto submitted = write_index_paths(manifest, items_, status, abort);
                    skipped = items_.get_count() - submitted;
                    status.set_progress(0, 1);
                    status.set_item("Comparing the media library with the index");
                    return submitted;
                }, guard, add_unindexed);
                report_.unsupported += skipped;
                status.set_progress(1, 1);
            }
        } catch (const exception_aborted&) {
            throw;
        } catch (const std::exception& error) {
            error_ = error.what();
        }
    }

    sonic::IndexStatus take_report() {
        if (!error_.empty()) throw std::runtime_error(error_);
        return std::move(report_);
    }

    sonic::RetrySummary summary() const {
        if (!error_.empty()) throw std::runtime_error(error_);
        return summary_;
    }

    sonic::BackfillSummary take_backfill() const {
        if (!error_.empty()) throw std::runtime_error(error_);
        return backfill_;
    }

    metadb_handle_list_cref unindexed_tracks() const { return unindexed_; }

private:
    const Configuration config_;
    const unsigned workers_ = configured_index_workers();
    const std::wstring device_ = configured_device();
    IndexOperation operation_;
    metadb_handle_list items_;
    metadb_handle_list unindexed_;
    sonic::IndexStatus report_;
    sonic::RetrySummary summary_;
    sonic::BackfillSummary backfill_;
    std::string error_;
};

class IndexCleanup : public threaded_process_callback {
public:
    IndexCleanup(Configuration config, const sonic::CleanupPreview* confirmed = nullptr)
        : config_(std::move(config)), confirmed_(confirmed) {}

    void run(threaded_process_status& status, abort_callback& abort) override {
        try {
            const auto progress = [&](std::size_t checked, std::size_t total, std::size_t) {
                if (total) status.set_progress(checked, total);
                const auto message = "Checked " + std::to_string(checked) + " of " + std::to_string(total) + " paths.";
                status.set_item(message.c_str());
            };
            const auto guard = [&] { abort.check(); };
            status.set_item("Checking the index and its folders");
            if (confirmed_) {
                result_ = sonic::apply_index_cleanup(config_.root, config_.index, *confirmed_, progress, guard);
            } else {
                preview_ = sonic::preview_index_cleanup(config_.root, config_.index, progress, guard);
            }
        } catch (const exception_aborted&) {
            throw;
        } catch (const std::exception& error) {
            error_ = error.what();
        }
    }

    sonic::CleanupPreview take_preview() {
        if (!error_.empty()) throw std::runtime_error(error_);
        return std::move(preview_);
    }

    sonic::CleanupResult result() const {
        if (!error_.empty()) throw std::runtime_error(error_);
        return result_;
    }

private:
    const Configuration config_;
    const sonic::CleanupPreview* confirmed_;
    sonic::CleanupPreview preview_;
    sonic::CleanupResult result_;
    std::string error_;
};

std::optional<std::wstring> clean_up_index(const Configuration& config, HWND window) {
    constexpr auto flags = threaded_process::flag_show_abort | threaded_process::flag_show_progress |
        threaded_process::flag_show_item;
    auto prepare = fb2k::service_new<IndexCleanup>(config);
    if (!threaded_process::g_run_modal(prepare, flags, window, "Foo Sonic MERT - Previewing index cleanup")) return {};
    const auto preview = prepare->take_preview();
    const auto protected_label = L"Unverified paths to keep (" + std::to_wstring(preview.protected_count) + L").";
    if (preview.entries.empty()) {
        return L"No old paths confirmed. " + protected_label;
    }

    const auto count = preview.entries.size();
    const auto missing_label = count == 1 ? L" missing path" : L" missing paths";
    std::wstring message = L"Remove " + std::to_wstring(count) + missing_label + L" from the Foo Sonic MERT index?\r\n\r\n" +
        protected_label + L" Music files stay on disk.\r\n\r\n";
    constexpr std::size_t examples = 5;
    for (std::size_t i = 0; i < (std::min)(count, examples); ++i) {
        const auto& entry = preview.entries[i];
        message += sonic::utf8_path(entry.substr(0, entry.find('\t'))).wstring() + L"\r\n";
    }
    if (count > examples) message += L"… and " + std::to_wstring(count - examples) + L" more.";
    if (MessageBoxW(window, message.c_str(), L"Foo Sonic MERT - Confirm index cleanup",
                    MB_YESNO | MB_ICONQUESTION | MB_DEFBUTTON2) != IDYES) return {};

    auto apply = fb2k::service_new<IndexCleanup>(config, &preview);
    if (!threaded_process::g_run_modal(apply, flags, window, "Foo Sonic MERT - Cleaning up old paths")) {
        return L"Cleanup stopped. The index status was refreshed.";
    }
    const auto result = apply->result();
    return L"Index entries removed (" + std::to_wstring(result.removed) + L"). Paths skipped (" +
        std::to_wstring(preview.protected_count + result.retained) + L").";
}

void open_index_status(const Configuration& config) {
    constexpr auto flags = threaded_process::flag_show_abort | threaded_process::flag_show_progress |
        threaded_process::flag_show_item;
    sonic::show_index_status(config.index,
        [config](HWND window, bool create_playlist) -> std::optional<sonic::IndexStatus> {
            const pfc::vartoggle_t<bool> active(task_active, true);
            auto callback = fb2k::service_new<IndexMaintenance>(config, create_playlist ?
                IndexOperation::unindexed : IndexOperation::status);
            const auto title = create_playlist ? "Foo Sonic MERT - Finding unindexed tracks" : "Foo Sonic MERT - Reading index status";
            if (!threaded_process::g_run_modal(callback, flags, window, title)) {
                return std::nullopt;
            }
            auto report = callback->take_report();
            if (create_playlist && report.pending) {
                create_result_playlist("Unindexed tracks", callback->unindexed_tracks());
            }
            return report;
        },
        [config](HWND window) -> std::optional<sonic::RetrySummary> {
            const pfc::vartoggle_t<bool> active(task_active, true);
            auto callback = fb2k::service_new<IndexMaintenance>(config, IndexOperation::retry);
            if (!threaded_process::g_run_modal(callback, flags, window, "Foo Sonic MERT - Retrying failed files")) {
                return std::nullopt;
            }
            return callback->summary();
        },
        [config](HWND window) -> std::optional<sonic::BackfillSummary> {
            const pfc::vartoggle_t<bool> active(task_active, true);
            auto callback = fb2k::service_new<IndexMaintenance>(config, IndexOperation::backfill);
            if (!threaded_process::g_run_modal(callback, flags, window,
                    "Foo Sonic MERT - Backfilling journey boundaries")) {
                return std::nullopt;
            }
            return callback->take_backfill();
        },
        [config](HWND window) -> std::optional<std::wstring> {
            const pfc::vartoggle_t<bool> active(task_active, true);
            return clean_up_index(config, window);
        },
        [] { return task_active; });
}

class IndexCommand : public mainmenu_commands {
public:
    GUID get_parent() override { return library_group_id; }
    t_uint32 get_command_count() override { return 4; }
    GUID get_command(t_uint32 index) override {
        switch (index) {
            case 0: return index_action_id;
            case 1: return index_status_action_id;
            case 2: return library_clusters_action_id;
            default: return library_strange_action_id;
        }
    }
    void get_name(t_uint32 index, pfc::string_base& out) override {
        switch (index) {
            case 0: out = "Index new or changed tracks"; break;
            case 1: out = "Index status"; break;
            case 2: out = "One from each sound cluster"; break;
            default: out = "Strangest tracks"; break;
        }
    }
    bool get_description(t_uint32 index, pfc::string_base& out) override {
        switch (index) {
            case 0: out = "Update the existing Foo Sonic MERT index using the foobar2000 media library."; break;
            case 1: out = "View index coverage, create a playlist of unindexed tracks, backfill journey boundaries, retry failed files or clean up old paths."; break;
            case 2: out = "Create a playlist with one representative track from each sound cluster using the configured Similar tracks per search count."; break;
            default: out = "Create a playlist of the least typical tracks in the library using the configured Similar tracks per search count."; break;
        }
        return true;
    }
    bool get_display(t_uint32 index, pfc::string_base& out, t_uint32& flags) override {
        get_name(index, out);
        flags = task_active ? flag_disabled : 0;
        return true;
    }
    void execute(t_uint32 index, ctx_t) override {
        if (task_active) return;
        try {
            if (index == 0) {
                auto callback = fb2k::service_new<IndexTracks>(configuration());
                if (callback->empty()) {
                    show_error("The foobar2000 media library is empty.");
                    return;
                }
                start_task(callback, threaded_process::flag_show_progress, "Foo Sonic MERT - Updating the index");
                return;
            }
            if (index == 1) {
                open_index_status(configuration());
                return;
            }
            auto config = configuration();
            sonic::SearchRequest request;
            request.root = std::move(config.root);
            request.database = std::move(config.index);
            request.device = configured_device();
            const bool clusters = index == 2;
            auto callback = fb2k::service_new<LibraryDiscoverySearch>(
                std::move(request),
                clusters ? sonic::LibraryDiscoveryMode::clusters : sonic::LibraryDiscoveryMode::strange,
                std::filesystem::path{}, static_cast<unsigned>(neighbor_count.get()),
                clusters ? "Sound clusters" : "Strangest tracks");
            start_task(callback, threaded_process::flag_show_progress,
                       clusters ? "Foo Sonic MERT - Picking one track from each sound cluster"
                                : "Foo Sonic MERT - Finding strange tracks");
        } catch (const std::exception& error) {
            show_error(error.what());
        }
    }
};

mainmenu_commands_factory_t<IndexCommand> index_command;

class IndexWorkersCommand : public mainmenu_commands {
public:
    GUID get_parent() override { return index_workers_group_id; }
    t_uint32 get_command_count() override { return static_cast<t_uint32>(index_worker_choices.size()); }
    GUID get_command(t_uint32 index) override {
        static constexpr GUID commands[] = {
            {0x47aae8d5, 0x50e3, 0x4f2a, {0x8d, 0x6c, 0xb7, 0x75, 0xe4, 0x4b, 0xbe, 0x29}},
            {0x7e094946, 0xaed7, 0x4e61, {0x86, 0x14, 0x8b, 0xcb, 0xf1, 0x54, 0x71, 0x6f}},
            {0x04bb1dc5, 0x5f75, 0x498b, {0xa7, 0x11, 0x12, 0x93, 0x85, 0x71, 0x55, 0xff}},
        };
        return commands[index];
    }
    void get_name(t_uint32 index, pfc::string_base& out) override {
        out = std::to_string(index_worker_choices[index]).c_str();
    }
    bool get_description(t_uint32, pfc::string_base& out) override {
        out = "Set how many tracks Foo Sonic MERT can analyze at once when indexing or retrying failed files.";
        return true;
    }
    bool get_display(t_uint32 index, pfc::string_base& out, t_uint32& flags) override {
        get_name(index, out);
        flags = index_worker_choices[index] == configured_index_workers() ? flag_radiochecked : 0;
        if (task_active) flags |= flag_disabled;
        return true;
    }
    void execute(t_uint32 index, ctx_t) override {
        if (!task_active) index_workers.set(index_worker_choices[index]);
    }
};

mainmenu_commands_factory_t<IndexWorkersCommand> index_workers_command;

class IndexDeviceCommand : public mainmenu_commands {
public:
    GUID get_parent() override { return analysis_device_group_id; }
    t_uint32 get_command_count() override { return static_cast<t_uint32>(available_device_choices().size()); }
    GUID get_command(t_uint32 index) override {
        static constexpr GUID commands[] = {
            {0x5d2c6e41, 0x8f3b, 0x4c7a, {0x9b, 0x1e, 0x2f, 0x6a, 0x84, 0x5d, 0xc3, 0x70}},
            {0x6e3d7f52, 0x9a4c, 0x4d8b, {0xac, 0x2f, 0x3a, 0x7b, 0x95, 0x6e, 0xd4, 0x81}},
            {0x7f4e8a63, 0xab5d, 0x4e9c, {0xbd, 0x3a, 0x4b, 0x8c, 0xa6, 0x7f, 0xe5, 0x92}},
        };
        const auto choices = available_device_choices();
        return commands[index < choices.size() ? choices[index] : 0];
    }
    void get_name(t_uint32 index, pfc::string_base& out) override {
        const auto choices = available_device_choices();
        set_device_name(choices[index < choices.size() ? index : 0], out);
    }
    bool get_description(t_uint32, pfc::string_base& out) override {
        out = "Choose whether Foo Sonic MERT analyzes tracks on the CPU, on an NVIDIA CUDA GPU, or automatically.";
        return true;
    }
    bool get_display(t_uint32 index, pfc::string_base& out, t_uint32& flags) override {
        const auto choices = available_device_choices();
        const auto choice = choices[index < choices.size() ? index : 0];
        set_device_name(choice, out);
        flags = choice == configured_device_choice() ? flag_radiochecked : 0;
        if (task_active) flags |= flag_disabled;
        return true;
    }
    void execute(t_uint32 index, ctx_t) override {
        if (task_active) return;
        const auto choices = available_device_choices();
        if (index < choices.size()) analysis_device.set(choices[index]);
    }
};

mainmenu_commands_factory_t<IndexDeviceCommand> index_device_command;

struct StretchPlaylistDialog {
    std::string source_name;
    unsigned tracks_per_transition = static_cast<unsigned>(dj_stretch_count.get());
    bool random = false;
    std::function<void(bool, unsigned)> accept;
    fb2k::CCoreDarkModeHooks theme;
    std::exception_ptr error;
};

INT_PTR CALLBACK stretch_playlist_proc(HWND window, UINT message, WPARAM wparam, LPARAM lparam) {
    auto* state = reinterpret_cast<StretchPlaylistDialog*>(GetWindowLongPtrW(window, DWLP_USER));
    if (message == WM_INITDIALOG) {
        state = reinterpret_cast<StretchPlaylistDialog*>(lparam);
        SetWindowLongPtrW(window, DWLP_USER, reinterpret_cast<LONG_PTR>(state));
        modeless_dialog_manager::g_add(window);
        try {
            state->theme.AddDialogWithControls(window);
            sonic::apply_subtle_borders(window);
            uSetDlgItemText(window, IDC_STRETCH_PLAYLIST_SOURCE, state->source_name.c_str());
            for (const auto label : {L"Normal (playlist order)", L"Random"}) {
                if (SendDlgItemMessageW(window, IDC_STRETCH_PLAYLIST_ORDER, CB_ADDSTRING, 0,
                                        reinterpret_cast<LPARAM>(label)) < 0) {
                    throw std::runtime_error("Could not populate the playlist order choices.");
                }
            }
            SendDlgItemMessageW(window, IDC_STRETCH_PLAYLIST_ORDER, CB_SETCURSEL, 0, 0);
            fill_track_counts(window, IDC_STRETCH_PLAYLIST_COUNT, 0, sonic::max_intermediate_tracks,
                              state->tracks_per_transition);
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
    if (!state) return FALSE;
    if (message == WM_CLOSE || (message == WM_COMMAND && LOWORD(wparam) == IDCANCEL)) {
        DestroyWindow(window);
        return TRUE;
    }
    if (message != WM_COMMAND || LOWORD(wparam) != IDOK) return FALSE;

    const auto order = SendDlgItemMessageW(window, IDC_STRETCH_PLAYLIST_ORDER, CB_GETCURSEL, 0, 0);
    const auto count = SendDlgItemMessageW(window, IDC_STRETCH_PLAYLIST_COUNT, CB_GETCURSEL, 0, 0);
    if (order != CB_ERR && count != CB_ERR) {
        const bool random = order == 1;
        const auto tracks_per_transition = static_cast<unsigned>(count);
        auto accept = std::move(state->accept);
        DestroyWindow(window);
        if (accept) {
            try {
                accept(random, tracks_per_transition);
            } catch (const std::exception& error) {
                show_error(error.what());
            }
        }
    }
    return TRUE;
}

void create_stretch_playlist() {
    if (task_active) return;
    const auto manager = playlist_manager::get();
    const auto source = manager->get_active_playlist();
    if (source >= manager->get_playlist_count() || manager->playlist_get_item_count(source) < 2) {
        throw std::runtime_error("Select a source playlist containing at least two tracks.");
    }
    pfc::string8 source_name;
    manager->playlist_get_name(source, source_name);
    metadb_handle_list tracks;
    manager->playlist_get_all_items(source, tracks);
    const std::string playlist_name(source_name.c_str());

    auto* state = new StretchPlaylistDialog;
    state->source_name = playlist_name;
    state->accept = [tracks = std::move(tracks), playlist_name](bool random, unsigned tracks_per_transition) {
        try {
            if (task_active) {
                show_error(task_busy_message);
                return;
            }
            std::vector<t_size> order(tracks.get_count());
            std::iota(order.begin(), order.end(), t_size{0});
            if (random) {
                std::mt19937 generator(std::random_device{}());
                std::shuffle(order.begin(), order.end(), generator);
            }
            const auto name = std::string("DJ Stretch - ") + playlist_name;
            if (tracks_per_transition == 0) {
                metadb_handle_list ordered;
                for (const auto index : order) ordered.add_item(tracks[index]);
                create_result_playlist(name, ordered);
                return;
            }

            std::vector<sonic::JourneyStop> stops;
            stops.reserve(order.size());
            pfc::string8 path;
            for (const auto index : order) {
                const auto& track = tracks[index];
                if (track->get_subsong_index() != 0 || !filesystem::g_get_native_path(track->get_path(), path)) {
                    throw std::runtime_error("Track " + std::to_string(index + 1) +
                                             " in the source playlist is not a supported local audio file.");
                }
                stops.push_back({sonic::utf8_path(path.c_str()), tracks_per_transition});
            }
            stops.back().tracks_after = 0;
            auto config = configuration();
            sonic::SearchRequest request{std::move(config.root), std::move(config.index)};
            request.device = configured_device();
            sonic::JourneyOptions settings;
            settings.allow_repeated_stops = true;
            settings.device = request.device;
            auto callback = fb2k::service_new<PlaylistSearch>(std::move(request), name, std::move(stops), settings);
            start_task(callback, threaded_process::flag_show_progress,
                       "Foo Sonic MERT - Creating a DJ Stretch playlist");
        } catch (const std::exception& error) {
            show_error(error.what());
        }
    };
    const HWND window = CreateDialogParamW(core_api::get_my_instance(), MAKEINTRESOURCEW(IDD_STRETCH_PLAYLIST),
        core_api::get_main_window(), stretch_playlist_proc, reinterpret_cast<LPARAM>(state));
    if (!window) {
        delete state;
        throw std::runtime_error("Could not open the DJ Stretch playlist dialog.");
    }
    if (state->error) {
        auto error = state->error;
        DestroyWindow(window);
        std::rethrow_exception(error);
    }
    ShowWindow(window, SW_SHOW);
}

class StretchCommand : public mainmenu_commands {
    enum Command { stretch, radio, track_counts, create_playlist };

public:
    GUID get_parent() override { return dj_stretch_group_id; }
    t_uint32 get_command_count() override { return 4; }
    GUID get_command(t_uint32 index) override {
        if (index == stretch) return dj_stretch_action_id;
        if (index == radio) return sonic_radio_action_id;
        return index == track_counts ? track_counts_action_id : stretch_playlist_action_id;
    }
    void get_name(t_uint32 index, pfc::string_base& out) override {
        if (index == stretch) out = "DJ Stretch";
        else if (index == radio) out = "Continue the queue";
        else if (index == track_counts) out = "Track counts…";
        else out = "Create DJ Stretch playlist…";
    }
    bool get_description(t_uint32 index, pfc::string_base& out) override {
        if (index == stretch) out = "Toggle sonic transitions in Default or Random playback order.";
        else if (index == radio) {
            out = "Keep playback going when the playlist ends by queueing the closest unplayed track.";
        } else if (index == track_counts) {
            out = "Choose the track count for similarity searches and the mode and limits for DJ Stretch.";
        } else {
            out = "Create a new playlist with sonic transitions between the tracks in the active playlist.";
        }
        return true;
    }
    bool get_display(t_uint32 index, pfc::string_base& out, t_uint32& flags) override {
        get_name(index, out);
        flags = (index == stretch && sonic::dj_stretch_enabled()) ||
                (index == radio && sonic::sonic_radio_enabled()) ? flag_checked : 0;
        return true;
    }
    void execute(t_uint32 index, ctx_t) override {
        try {
            if (index == track_counts) {
                edit_track_counts();
                return;
            }
            if (index == create_playlist) {
                create_stretch_playlist();
                return;
            }
            const bool is_radio = index == radio;
            sonic::SearchRequest request;
            if (is_radio ? !sonic::sonic_radio_enabled() : !sonic::dj_stretch_enabled()) {
                auto config = configuration();
                request.root = std::move(config.root);
                request.database = std::move(config.index);
                request.device = configured_device();
            }
            if (is_radio) {
                sonic::toggle_sonic_radio(request);
                return;
            }
            sonic::toggle_dj_stretch(request, [] {
                const bool automatic = dj_stretch_auto.get();
                const auto count = automatic ? dj_stretch_auto_max.get() : dj_stretch_count.get();
                return sonic::StretchOptions{static_cast<unsigned>(count), automatic};
            });
        } catch (const std::exception& error) {
            show_error(error.what());
        }
    }
};

mainmenu_commands_factory_t<StretchCommand> stretch_command;

}
