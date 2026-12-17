#include <foobar2000/SDK/foobar2000.h>
#include <foobar2000/SDK/advconfig_impl.h>
#include <foobar2000/SDK/coreDarkMode.h>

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

DECLARE_COMPONENT_VERSION("Foo Sonic", "1.1.0", "Find similar tracks, build sonic journeys, and connect playback with DJ Stretch.");
VALIDATE_COMPONENT_FILENAME("foo_sonic.dll");

namespace {

constexpr GUID dj_stretch_group_id = {0x49da922d, 0x65e8, 0x48ff, {0xb2, 0x0e, 0xf8, 0x15, 0x4c, 0xad, 0x1d, 0x7d}};
constexpr GUID dj_stretch_action_id = {0x5e9c4f30, 0xb013, 0x4da8, {0xbf, 0xd2, 0xa4, 0x98, 0x76, 0x12, 0xf0, 0xe1}};
constexpr GUID stretch_playlist_action_id = {0x187d862c, 0xc356, 0x437f, {0xac, 0xbf, 0xc9, 0x8b, 0x16, 0xf6, 0xe6, 0xc5}};
constexpr GUID dj_stretch_count_id = {0x03988b79, 0x062f, 0x4d61, {0x9c, 0x99, 0x71, 0x58, 0x6a, 0x25, 0x70, 0xb2}};
constexpr GUID dj_stretch_auto_id = {0x09b1dc56, 0x9dc1, 0x4742, {0x94, 0x3a, 0x49, 0x41, 0xff, 0x94, 0x96, 0x8c}};
constexpr GUID dj_stretch_auto_max_id = {0x344dabb7, 0x64f9, 0x4638, {0x9c, 0xe7, 0xd9, 0x11, 0x75, 0x88, 0x62, 0xd7}};
constexpr GUID track_counts_action_id = {0x220eef10, 0xe539, 0x438e, {0xbc, 0xa4, 0xdb, 0x35, 0xac, 0xaf, 0x14, 0x59}};
constexpr GUID neighbor_count_id = {0x16088fdb, 0x0740, 0x4402, {0xa6, 0x20, 0x2b, 0x4e, 0xc8, 0x78, 0x91, 0x70}};
constexpr GUID index_status_action_id = {0x06986fc2, 0x5b28, 0x48a7, {0x93, 0xf5, 0xca, 0x69, 0xbc, 0x73, 0x1e, 0xa3}};
constexpr GUID group_id = {0x956b7842, 0xe18c, 0x4d81, {0x94, 0x36, 0x0c, 0x05, 0xe5, 0xef, 0x1e, 0x8b}};
constexpr GUID neighbor_menu_id = {0x8b558cfa, 0x5c70, 0x45c0, {0x92, 0x52, 0x97, 0x2d, 0x44, 0x57, 0xf6, 0x08}};
constexpr GUID neighbor_choice_id = {0xb82ea900, 0xf183, 0x4f87, {0x8f, 0xa2, 0xf3, 0xa4, 0x72, 0xb9, 0x25, 0x69}};
constexpr GUID action_id = {0xf35507a4, 0x9baf, 0x4157, {0xb8, 0x24, 0x3a, 0xe1, 0xaa, 0xaa, 0xf2, 0xdc}};
constexpr GUID journey_action_id = {0x88f44d1a, 0xbdf8, 0x4d96, {0x86, 0x52, 0xbe, 0xc3, 0xb9, 0x0b, 0x54, 0xd8}};
constexpr GUID discovery_action_id = {0xeba771d6, 0x0629, 0x47db, {0x92, 0x24, 0x35, 0x3f, 0xed, 0x48, 0x80, 0x64}};
constexpr GUID similarity_filter_action_id = {0x1b90ac01, 0xc6a7, 0x47b5, {0x98, 0x81, 0x9d, 0x44, 0xd7, 0xc7, 0x98, 0xc0}};
constexpr GUID similarity_filter_id = {0xf3ad539a, 0x4148, 0x41f2, {0xa9, 0x55, 0x7b, 0x37, 0x7c, 0xed, 0x9b, 0xae}};
constexpr GUID selection_index_action_id = {0x215cf690, 0x89be, 0x47f0, {0xa3, 0xb7, 0xdc, 0x18, 0x68, 0x4a, 0x72, 0x96}};
constexpr GUID library_group_id = {0x8ad4baba, 0xe896, 0x4604, {0x88, 0x82, 0xdd, 0xf2, 0x32, 0x4c, 0x53, 0x07}};
constexpr GUID index_action_id = {0xe891e829, 0x2e9d, 0x4e37, {0xb9, 0x31, 0x89, 0x17, 0xc8, 0xc6, 0xf9, 0xe9}};
constexpr GUID index_workers_group_id = {0xffd58708, 0x357e, 0x44e6, {0xa4, 0x89, 0x1b, 0xde, 0x3e, 0xb7, 0x25, 0x91}};
constexpr GUID index_workers_setting_id = {0x9ec4cd85, 0x8bbb, 0x47cb, {0x97, 0xf1, 0x9a, 0x4e, 0x1b, 0x28, 0xc6, 0x51}};
constexpr GUID preferences_id = {0xe3bdc3a8, 0xbc79, 0x4a8e, {0xac, 0xda, 0x73, 0xfb, 0x34, 0x58, 0xf3, 0x11}};
constexpr GUID backend_id = {0x12dde044, 0x7da2, 0x4f1b, {0x82, 0x3f, 0xa9, 0x6c, 0xbc, 0x90, 0xb0, 0x24}};
constexpr GUID database_id = {0xfeb91140, 0xe964, 0x4ffa, {0x9f, 0x17, 0x2d, 0x0c, 0x33, 0x82, 0x46, 0x31}};

contextmenu_group_popup_factory group(group_id, contextmenu_groups::root, "Foo Sonic", 0);
contextmenu_group_popup_factory neighbor_menu(neighbor_menu_id, group_id, "Similar track count", 10);
mainmenu_group_popup_factory library_group(library_group_id, mainmenu_groups::library,
                                          mainmenu_commands::sort_priority_dontcare, "Foo Sonic");
mainmenu_group_popup_factory index_workers_group(index_workers_group_id, library_group_id, 10, "Parallel analyses");
mainmenu_group_popup_factory playback_group(dj_stretch_group_id, mainmenu_groups::playback,
                                           mainmenu_commands::sort_priority_dontcare, "Foo Sonic");
advconfig_branch_factory settings("Foo Sonic", preferences_id, advconfig_entry::guid_branch_tools, 0);
advconfig_string_factory backend("Folder containing foo_sonic", backend_id, preferences_id, 0, "");
advconfig_string_factory database("SQLite index path", database_id, preferences_id, 1, "");
advconfig_integer_factory dj_stretch_count("DJ Stretch tracks per transition", "foo_sonic.dj_stretch_tracks",
    dj_stretch_count_id, preferences_id, 2, sonic::default_stretch_tracks, 0, sonic::max_intermediate_tracks);
advconfig_integer_factory neighbor_count("Similar tracks per search", "foo_sonic.neighbor_count",
    neighbor_count_id, preferences_id, 3, sonic::default_neighbor_count, 1, sonic::max_neighbor_count);
advconfig_checkbox_factory dj_stretch_auto("DJ Stretch Auto mode", "foo_sonic.dj_stretch_auto",
    dj_stretch_auto_id, preferences_id, 4, false);
advconfig_integer_factory dj_stretch_auto_max("DJ Stretch maximum tracks in Auto mode", "foo_sonic.dj_stretch_auto_max",
    dj_stretch_auto_max_id, preferences_id, 5, sonic::default_stretch_tracks, 0, sonic::max_intermediate_tracks);
cfg_var_modern::cfg_int index_workers(index_workers_setting_id, sonic::default_index_workers);
cfg_var_modern::cfg_string similarity_filter(similarity_filter_id, "");

constexpr std::array index_worker_choices{1u, 2u, sonic::default_index_workers};

unsigned configured_index_workers() {
    const auto count = index_workers.get();
    const auto choice = std::find(index_worker_choices.begin(), index_worker_choices.end(), count);
    return choice == index_worker_choices.end() ? sonic::default_index_workers : *choice;
}

bool task_active = false; // Accessed on the foobar2000 main thread.

void show_error(const char* message) {
    popup_message::g_show(message, "Foo Sonic", popup_message::icon_error);
}

search_filter_v2::ptr compile_similarity_filter(const char* query) {
    return search_filter_manager_v2::get()->create_ex(query, nullptr, search_filter_manager_v2::KFlagSuppressNotify);
}

struct SimilarityFilterDialog {
    modal_dialog_scope modal;
    fb2k::CCoreDarkModeHooks theme;
    std::exception_ptr error;
};

INT_PTR CALLBACK similarity_filter_proc(HWND window, UINT message, WPARAM wparam, LPARAM lparam) {
    if (message == WM_INITDIALOG) {
        auto* state = reinterpret_cast<SimilarityFilterDialog*>(lparam);
        try {
            state->modal.initialize(window);
            state->theme.AddDialogWithControls(window);
            uSetDlgItemText(window, IDC_SIMILARITY_QUERY, similarity_filter.get().c_str());
        } catch (...) {
            state->error = std::current_exception();
            EndDialog(window, IDCANCEL);
        }
        return TRUE;
    }
    if (message == WM_CLOSE || (message == WM_COMMAND && LOWORD(wparam) == IDCANCEL)) {
        EndDialog(window, IDCANCEL);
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
        EndDialog(window, IDOK);
    } catch (const std::exception& error) {
        const auto detail = pfc::stringcvt::string_wide_from_utf8(error.what());
        MessageBoxW(window, detail.get_ptr(), L"Invalid foobar2000 query", MB_OK | MB_ICONERROR);
        SetFocus(GetDlgItem(window, IDC_SIMILARITY_QUERY));
    }
    return TRUE;
}

void edit_similarity_filter() {
    if (!ModalDialogPrologue()) return;
    SimilarityFilterDialog state;
    const auto result = DialogBoxParamW(core_api::get_my_instance(), MAKEINTRESOURCEW(IDD_SIMILARITY_FILTER),
        core_api::get_main_window(), similarity_filter_proc, reinterpret_cast<LPARAM>(&state));
    if (state.error) std::rethrow_exception(state.error);
    if (result == -1) throw std::runtime_error("Could not open the similarity filter dialog.");
}

struct TrackCountsDialog {
    const bool include_stretch;
    unsigned neighbors = static_cast<unsigned>(neighbor_count.get());
    unsigned stretch = static_cast<unsigned>(dj_stretch_count.get());
    unsigned stretch_max = static_cast<unsigned>(dj_stretch_auto_max.get());
    bool stretch_auto = dj_stretch_auto.get();
    modal_dialog_scope modal;
    fb2k::CCoreDarkModeHooks theme;
    std::exception_ptr error;
};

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
    if (message == WM_INITDIALOG) {
        auto* state = reinterpret_cast<TrackCountsDialog*>(lparam);
        SetWindowLongPtrW(window, DWLP_USER, reinterpret_cast<LONG_PTR>(state));
        try {
            state->modal.initialize(window);
            state->theme.AddDialogWithControls(window);
            fill_track_counts(window, IDC_NEIGHBOR_COUNT, 1, sonic::max_neighbor_count, state->neighbors);
            if (state->include_stretch) {
                fill_track_counts(window, IDC_STRETCH_COUNT, 0, sonic::max_intermediate_tracks, state->stretch);
                fill_track_counts(window, IDC_STRETCH_AUTO_MAX, 0, sonic::max_intermediate_tracks, state->stretch_max);
                CheckDlgButton(window, IDC_STRETCH_AUTO, state->stretch_auto ? BST_CHECKED : BST_UNCHECKED);
                update_stretch_controls(window);
            }
        } catch (...) {
            state->error = std::current_exception();
            EndDialog(window, IDCANCEL);
        }
        return TRUE;
    }
    if (message == WM_CLOSE || (message == WM_COMMAND && LOWORD(wparam) == IDCANCEL)) {
        EndDialog(window, IDCANCEL);
        return TRUE;
    }
    if (message != WM_COMMAND) return FALSE;
    if (LOWORD(wparam) == IDC_STRETCH_AUTO && HIWORD(wparam) == BN_CLICKED) {
        update_stretch_controls(window);
        return TRUE;
    }
    if (LOWORD(wparam) != IDOK) return FALSE;
    auto* state = reinterpret_cast<TrackCountsDialog*>(GetWindowLongPtrW(window, DWLP_USER));
    const auto neighbors = SendDlgItemMessageW(window, IDC_NEIGHBOR_COUNT, CB_GETCURSEL, 0, 0);
    const auto stretch = state->include_stretch
        ? SendDlgItemMessageW(window, IDC_STRETCH_COUNT, CB_GETCURSEL, 0, 0) : 0;
    const auto stretch_max = state->include_stretch
        ? SendDlgItemMessageW(window, IDC_STRETCH_AUTO_MAX, CB_GETCURSEL, 0, 0) : 0;
    if (neighbors != CB_ERR && stretch != CB_ERR && stretch_max != CB_ERR) {
        state->neighbors = static_cast<unsigned>(neighbors) + 1;
        state->stretch = static_cast<unsigned>(stretch);
        state->stretch_max = static_cast<unsigned>(stretch_max);
        state->stretch_auto = IsDlgButtonChecked(window, IDC_STRETCH_AUTO) == BST_CHECKED;
        EndDialog(window, IDOK);
    }
    return TRUE;
}

void edit_track_counts(bool include_stretch = true) {
    if (!ModalDialogPrologue()) return;
    TrackCountsDialog state{include_stretch};
    const auto dialog = include_stretch ? IDD_TRACK_COUNTS : IDD_NEIGHBOR_COUNT;
    const auto result = DialogBoxParamW(core_api::get_my_instance(), MAKEINTRESOURCEW(dialog),
        core_api::get_main_window(), track_counts_proc, reinterpret_cast<LPARAM>(&state));
    if (state.error) std::rethrow_exception(state.error);
    if (result == -1) throw std::runtime_error("Could not open the track counts dialog.");
    if (result == IDOK) {
        neighbor_count.set(state.neighbors);
        if (include_stretch) {
            dj_stretch_count.set(state.stretch);
            dj_stretch_auto_max.set(state.stretch_max);
            dj_stretch_auto.set(state.stretch_auto);
        }
    }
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
        out = "Set the result limit for both Foo Sonic similarity searches.";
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
    const auto bundled = sonic::utf8_path(core_api::get_my_full_path()).parent_path() / L"engine";
    std::error_code ignored;
    const auto root = std::filesystem::is_regular_file(bundled / L"python" / L"pythonw.exe", ignored)
        ? bundled : legacy;
    auto path = sonic::utf8_path(database.get().c_str());
    if (!path.empty()) return {root, std::move(path), false};
    if (legacy.is_absolute()) {
        auto old_index = legacy / L"data" / L"sonic.sqlite3";
        if (std::filesystem::is_regular_file(old_index, ignored)) return {root, std::move(old_index), false};
    }
    pfc::string8 profile;
    if (!filesystem::g_get_native_path(core_api::get_profile_path(), profile)) {
        throw std::runtime_error("Could not find the local foobar2000 profile for the Foo Sonic index.");
    }
    return {root, sonic::utf8_path(profile.c_str()) / L"foo_sonic" / L"sonic.sqlite3", true};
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
    const auto name = "Foo Sonic - " + display_name;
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
                        console::print("Foo Sonic DJ Stretch: Skipped unavailable intermediate track: ", filename.c_str());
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
                ? "No accessible tracks in the Foo Sonic index matched the Media Library query."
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
                popup_message::g_show(message.c_str(), "Foo Sonic - DJ Stretch");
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
        console::print(request_.discovery ? "Foo Sonic Discovery: " : "Foo Sonic Similarity: ", message);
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

void start_selection_index(metadb_handle_list_cref tracks);

class SonicCommand : public contextmenu_item_simple {
    enum Command { similar, journey, discovery, index_selection, edit_filter };

public:
    GUID get_parent() override { return group_id; }
    unsigned get_num_items() override { return 5; }
    GUID get_item_guid(unsigned index) override {
        switch (index) {
            case journey: return journey_action_id;
            case discovery: return discovery_action_id;
            case index_selection: return selection_index_action_id;
            case edit_filter: return similarity_filter_action_id;
            default: return action_id;
        }
    }
    void get_item_name(unsigned index, pfc::string_base& out) override {
        switch (index) {
            case journey: out = "Create sonic journey"; break;
            case discovery: out = "Discover similar tracks"; break;
            case index_selection: out = "Index current selection"; break;
            case edit_filter: out = "Similarity filter…"; break;
            default: out = "Find 20 similar tracks"; break;
        }
    }
    bool get_item_description(unsigned index, pfc::string_base& out) override {
        switch (index) {
            case journey: out = "Arrange the selected tracks and connect them using the Foo Sonic index."; break;
            case discovery: out = "Find similar tracks with more variety across artists and albums."; break;
            case index_selection: out = "Add selected files to the Foo Sonic index and reuse unchanged entries."; break;
            case edit_filter: out = "Limit both Foo Sonic similarity searches with a foobar2000 Media Library query."; break;
            default: out = "Find similar tracks in the Foo Sonic index and open them in a new playlist."; break;
        }
        return true;
    }
    bool context_get_display(unsigned index, metadb_handle_list_cref tracks, pfc::string_base& out,
                             unsigned& flags, const GUID&) override {
        if (!valid_selection(index, tracks)) return false;
        if (index == similar) out << "Find " << neighbor_count.get() << " similar tracks";
        else if (index == discovery) out << "Discover similar tracks (up to " << neighbor_count.get() << ")";
        else get_item_name(index, out);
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
            sonic::SearchRequest request;
            std::string name;
            std::vector<sonic::JourneyStop> stops;
            sonic::JourneyOptions settings;
            auto config = configuration();
            request.root = std::move(config.root);
            request.database = std::move(config.index);
            if (is_journey) {
                std::vector<sonic::JourneyEntry> entries;
                entries.reserve(tracks.get_count());
                for (t_size i = 0; i < tracks.get_count(); ++i) {
                    auto [path, display] = selected_track(tracks[i], title);
                    entries.push_back({{std::move(path)}, std::move(display)});
                }
                entries.back().stop.tracks_after = 0;
                metadb_handle_list preview;
                if (!sonic::edit_journey(entries, settings, preview,
                    [&](HWND dialog, const sonic::JourneyOptions& options, metadb_handle_list& result) {
                        try {
                            auto callback = fb2k::service_new<PlaylistSearch>(
                                request, "Preparing the journey", journey_stops(entries), options, true);
                            if (!threaded_process::g_run_modal(callback,
                                threaded_process::flag_show_abort | threaded_process::flag_show_progress |
                                    threaded_process::flag_show_item,
                                dialog, "Foo Sonic - Previewing the journey")) return false;
                            result.add_items(callback->preview_tracks());
                            return true;
                        } catch (const std::exception& error) {
                            const auto message = pfc::stringcvt::string_wide_from_utf8(error.what());
                            MessageBoxW(dialog, message.get_ptr(), L"Foo Sonic", MB_OK | MB_ICONERROR);
                            return false;
                        }
                    }) || task_active) return;
                name = entries.front().title + " → " + entries.back().title;
                if (preview.get_count() != 0) {
                    for (const auto& track : preview) {
                        pfc::string8 native;
                        std::error_code error;
                        if (!filesystem::g_get_native_path(track->get_path(), native) ||
                            !sonic::is_local_audio_file(sonic::utf8_path(native.c_str()), error)) {
                            throw std::runtime_error(std::string("Could not access a track from the preview:\n") +
                                track->get_path() + "\nPreview the journey again.");
                        }
                    }
                    create_result_playlist(name, preview);
                    return;
                }
                stops = journey_stops(entries);
            } else {
                auto [source, display] = selected_track(tracks[0], title);
                request.seed = std::move(source);
                request.discovery = is_discovery;
                request.limit = static_cast<unsigned>(neighbor_count.get());
                name = is_discovery ? "Discovery - " + display : std::move(display);
            }
            const auto query = is_journey ? pfc::string8() : similarity_filter.get();
            auto callback = fb2k::service_new<PlaylistSearch>(
                std::move(request), std::move(name), std::move(stops), settings, false, query.c_str());
            const auto task_title = is_journey ? "Foo Sonic - Creating a sonic journey"
                : is_discovery ? "Foo Sonic - Discovering similar tracks" : "Foo Sonic - Finding similar tracks";
            start_task(callback, is_journey ? threaded_process::flag_show_progress : 0, task_title);
        } catch (const std::exception& error) {
            show_error(error.what());
        }
    }

private:
    static bool valid_selection(unsigned index, metadb_handle_list_cref tracks) {
        if (index == index_selection) return tracks.get_count() > 0;
        if (index == journey ? tracks.get_count() < 2 : tracks.get_count() != 1) return false;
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
            [&](const auto& directory) { sonic::serve_native_decode(directory, abort); });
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
        popup_message::g_show(message.c_str(), selection_ ? "Foo Sonic - Index current selection" : "Foo Sonic");
    }

private:
    Configuration config_;
    const unsigned workers_ = configured_index_workers();
    metadb_handle_list items_;
    bool selection_ = false;
    sonic::IndexSummary result_;
    std::size_t skipped_ = 0;
    std::string error_;
};

void start_selection_index(metadb_handle_list_cref tracks) {
    auto callback = fb2k::service_new<IndexTracks>(configuration(), tracks);
    start_task(callback, threaded_process::flag_show_progress, "Foo Sonic - Indexing selected tracks");
}

enum class IndexOperation { status, retry, unindexed };

class IndexMaintenance : public threaded_process_callback {
public:
    IndexMaintenance(const Configuration& config, IndexOperation operation) : config_(config), operation_(operation) {
        if (operation_ != IndexOperation::retry) library_manager::get()->get_all_items(items_);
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
                    }, guard, [&](const auto& directory) { sonic::serve_native_decode(directory, abort); });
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

    metadb_handle_list_cref unindexed_tracks() const { return unindexed_; }

private:
    const Configuration config_;
    const unsigned workers_ = configured_index_workers();
    IndexOperation operation_;
    metadb_handle_list items_;
    metadb_handle_list unindexed_;
    sonic::IndexStatus report_;
    sonic::RetrySummary summary_;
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
    if (!threaded_process::g_run_modal(prepare, flags, window, "Foo Sonic - Previewing index cleanup")) return {};
    const auto preview = prepare->take_preview();
    const auto protected_label = L"Unverified paths to keep (" + std::to_wstring(preview.protected_count) + L").";
    if (preview.entries.empty()) {
        return L"No old paths confirmed. " + protected_label;
    }

    const auto count = preview.entries.size();
    const auto missing_label = count == 1 ? L" missing path" : L" missing paths";
    std::wstring message = L"Remove " + std::to_wstring(count) + missing_label + L" from the Foo Sonic index?\r\n\r\n" +
        protected_label + L" Music files stay on disk.\r\n\r\n";
    constexpr std::size_t examples = 5;
    for (std::size_t i = 0; i < (std::min)(count, examples); ++i) {
        const auto& entry = preview.entries[i];
        message += sonic::utf8_path(entry.substr(0, entry.find('\t'))).wstring() + L"\r\n";
    }
    if (count > examples) message += L"… and " + std::to_wstring(count - examples) + L" more.";
    if (MessageBoxW(window, message.c_str(), L"Foo Sonic - Confirm index cleanup",
                    MB_YESNO | MB_ICONQUESTION | MB_DEFBUTTON2) != IDYES) return {};

    auto apply = fb2k::service_new<IndexCleanup>(config, &preview);
    if (!threaded_process::g_run_modal(apply, flags, window, "Foo Sonic - Cleaning up old paths")) {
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
        [&](HWND window, bool create_playlist) -> std::optional<sonic::IndexStatus> {
            auto callback = fb2k::service_new<IndexMaintenance>(config, create_playlist ?
                IndexOperation::unindexed : IndexOperation::status);
            const auto title = create_playlist ? "Foo Sonic - Finding unindexed tracks" : "Foo Sonic - Reading index status";
            if (!threaded_process::g_run_modal(callback, flags, window, title)) {
                return std::nullopt;
            }
            auto report = callback->take_report();
            if (create_playlist && report.pending) {
                create_result_playlist("Unindexed tracks", callback->unindexed_tracks());
            }
            return report;
        },
        [&](HWND window) -> std::optional<sonic::RetrySummary> {
            auto callback = fb2k::service_new<IndexMaintenance>(config, IndexOperation::retry);
            if (!threaded_process::g_run_modal(callback, flags, window, "Foo Sonic - Retrying failed files")) {
                return std::nullopt;
            }
            return callback->summary();
        },
        [&](HWND window) {
            return clean_up_index(config, window);
        });
}

class IndexCommand : public mainmenu_commands {
public:
    GUID get_parent() override { return library_group_id; }
    t_uint32 get_command_count() override { return 2; }
    GUID get_command(t_uint32 index) override { return index == 0 ? index_action_id : index_status_action_id; }
    void get_name(t_uint32 index, pfc::string_base& out) override {
        out = index == 0 ? "Index new or changed tracks" : "Index status";
    }
    bool get_description(t_uint32 index, pfc::string_base& out) override {
        out = index == 0 ? "Update the existing Foo Sonic index using the foobar2000 media library."
            : "View index coverage, create a playlist of unindexed tracks, retry failed files or clean up old paths.";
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
            if (index == 1) {
                const pfc::vartoggle_t<bool> active(task_active, true);
                open_index_status(configuration());
                return;
            }
            auto callback = fb2k::service_new<IndexTracks>(configuration());
            if (callback->empty()) {
                show_error("The foobar2000 media library is empty.");
                return;
            }
            start_task(callback, threaded_process::flag_show_progress, "Foo Sonic - Updating the index");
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
            {0x4e57fbac, 0x2fe0, 0x4a65, {0x92, 0x07, 0x1a, 0x46, 0x0c, 0x96, 0xde, 0x18}},
            {0x4e7ef5e2, 0x28e5, 0x47d8, {0xaa, 0x98, 0xff, 0x37, 0x44, 0x37, 0x49, 0x22}},
            {0xbb781289, 0x26bf, 0x46b4, {0x95, 0xb5, 0x5c, 0x48, 0x25, 0x03, 0x07, 0x04}},
        };
        return commands[index];
    }
    void get_name(t_uint32 index, pfc::string_base& out) override {
        out = std::to_string(index_worker_choices[index]).c_str();
    }
    bool get_description(t_uint32, pfc::string_base& out) override {
        out = "Set how many tracks Foo Sonic can analyze at once when indexing or retrying failed files.";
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

struct StretchPlaylistDialog {
    const char* source_name;
    unsigned tracks_per_transition = static_cast<unsigned>(dj_stretch_count.get());
    bool random = false;
    modal_dialog_scope modal;
    fb2k::CCoreDarkModeHooks theme;
    std::exception_ptr error;
};

INT_PTR CALLBACK stretch_playlist_proc(HWND window, UINT message, WPARAM wparam, LPARAM lparam) {
    if (message == WM_INITDIALOG) {
        auto* state = reinterpret_cast<StretchPlaylistDialog*>(lparam);
        SetWindowLongPtrW(window, DWLP_USER, reinterpret_cast<LONG_PTR>(state));
        try {
            state->modal.initialize(window);
            state->theme.AddDialogWithControls(window);
            uSetDlgItemText(window, IDC_STRETCH_PLAYLIST_SOURCE, state->source_name);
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
            EndDialog(window, IDCANCEL);
        }
        return TRUE;
    }
    if (message == WM_CLOSE || (message == WM_COMMAND && LOWORD(wparam) == IDCANCEL)) {
        EndDialog(window, IDCANCEL);
        return TRUE;
    }
    if (message != WM_COMMAND || LOWORD(wparam) != IDOK) return FALSE;

    const auto order = SendDlgItemMessageW(window, IDC_STRETCH_PLAYLIST_ORDER, CB_GETCURSEL, 0, 0);
    const auto count = SendDlgItemMessageW(window, IDC_STRETCH_PLAYLIST_COUNT, CB_GETCURSEL, 0, 0);
    if (order != CB_ERR && count != CB_ERR) {
        auto* state = reinterpret_cast<StretchPlaylistDialog*>(GetWindowLongPtrW(window, DWLP_USER));
        state->random = order == 1;
        state->tracks_per_transition = static_cast<unsigned>(count);
        EndDialog(window, IDOK);
    }
    return TRUE;
}

void create_stretch_playlist() {
    if (task_active || !ModalDialogPrologue()) return;
    const auto manager = playlist_manager::get();
    const auto source = manager->get_active_playlist();
    if (source >= manager->get_playlist_count() || manager->playlist_get_item_count(source) < 2) {
        throw std::runtime_error("Select a source playlist containing at least two tracks.");
    }
    pfc::string8 source_name;
    manager->playlist_get_name(source, source_name);
    metadb_handle_list tracks;
    manager->playlist_get_all_items(source, tracks);

    StretchPlaylistDialog state{source_name.c_str()};
    const auto result = DialogBoxParamW(core_api::get_my_instance(), MAKEINTRESOURCEW(IDD_STRETCH_PLAYLIST),
        core_api::get_main_window(), stretch_playlist_proc, reinterpret_cast<LPARAM>(&state));
    if (state.error) std::rethrow_exception(state.error);
    if (result == -1) throw std::runtime_error("Could not open the DJ Stretch playlist dialog.");
    if (result != IDOK || task_active) return;

    std::vector<t_size> order(tracks.get_count());
    std::iota(order.begin(), order.end(), t_size{0});
    if (state.random) {
        std::mt19937 generator(std::random_device{}());
        std::shuffle(order.begin(), order.end(), generator);
    }
    const auto name = std::string("DJ Stretch - ") + source_name.c_str();
    if (state.tracks_per_transition == 0) {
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
        stops.push_back({sonic::utf8_path(path.c_str()), state.tracks_per_transition});
    }
    stops.back().tracks_after = 0;
    auto config = configuration();
    sonic::SearchRequest request{std::move(config.root), std::move(config.index)};
    sonic::JourneyOptions settings;
    settings.allow_repeated_stops = true;
    auto callback = fb2k::service_new<PlaylistSearch>(std::move(request), name, std::move(stops), settings);
    start_task(callback, threaded_process::flag_show_progress, "Foo Sonic - Creating a DJ Stretch playlist");
}

class StretchCommand : public mainmenu_commands {
    enum Command { stretch, track_counts, create_playlist };

public:
    GUID get_parent() override { return dj_stretch_group_id; }
    t_uint32 get_command_count() override { return 3; }
    GUID get_command(t_uint32 index) override {
        if (index == stretch) return dj_stretch_action_id;
        return index == track_counts ? track_counts_action_id : stretch_playlist_action_id;
    }
    void get_name(t_uint32 index, pfc::string_base& out) override {
        if (index == stretch) out = "DJ Stretch";
        else if (index == track_counts) out = "Track counts…";
        else out = "Create DJ Stretch playlist…";
    }
    bool get_description(t_uint32 index, pfc::string_base& out) override {
        if (index == stretch) out = "Toggle sonic transitions in Default or Random playback order.";
        else if (index == track_counts) {
            out = "Choose the track count for similarity searches and the mode and limits for DJ Stretch.";
        } else {
            out = "Create a new playlist with sonic transitions between the tracks in the active playlist.";
        }
        return true;
    }
    bool get_display(t_uint32 index, pfc::string_base& out, t_uint32& flags) override {
        get_name(index, out);
        flags = index == stretch && sonic::dj_stretch_enabled() ? flag_checked : 0;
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
            sonic::SearchRequest request;
            if (!sonic::dj_stretch_enabled()) {
                auto config = configuration();
                request.root = std::move(config.root);
                request.database = std::move(config.index);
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
