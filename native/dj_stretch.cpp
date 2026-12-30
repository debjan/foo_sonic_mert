#include <foobar2000/SDK/foobar2000.h>

#include "dj_stretch.h"

#include <algorithm>
#include <atomic>
#include <memory>
#include <random>
#include <utility>

namespace sonic {
namespace {

// Indices of the built-in playback orders.
constexpr t_size default_order = 0;
constexpr t_size random_order = 3;
constexpr std::size_t radio_history_limit = 100;

struct Transition {
    t_size order;
    GUID playlist_id;
    t_playback_queue_item source;
    t_playback_queue_item destination;
};

std::optional<t_playback_queue_item> playing_playlist_track(const playlist_manager_v5::ptr& manager,
                                                          const playback_control::ptr& player) {
    t_playback_queue_item source{};
    metadb_handle_ptr current;
    if (!manager->get_playing_item_location(&source.m_playlist, &source.m_item) ||
        !player->get_now_playing(source.m_handle) || source.m_handle->get_subsong_index() ||
        !manager->playlist_get_item_handle(current, source.m_playlist, source.m_item) || current != source.m_handle) {
        return std::nullopt;
    }
    return source;
}

bool destination_matches(const playlist_manager_v5::ptr& manager, const Transition& pair) {
    const auto& destination = pair.destination;
    metadb_handle_ptr current;
    return destination.m_playlist < manager->get_playlist_count() &&
        manager->playlist_get_guid(destination.m_playlist) == pair.playlist_id &&
        manager->playlist_get_item_handle(current, destination.m_playlist, destination.m_item) &&
        current == destination.m_handle;
}

std::optional<Transition> next_transition() {
    const auto manager = playlist_manager_v5::get();
    const auto player = playback_control::get();
    const auto order = manager->playback_order_get_active();
    if ((order != default_order && order != random_order) || player->get_stop_after_current()) return std::nullopt;
    const auto source = playing_playlist_track(manager, player);
    if (!source) return std::nullopt;

    const auto playlist = source->m_playlist;
    const auto playlist_id = manager->playlist_get_guid(playlist);
    const auto destination = [&](t_size position) -> std::optional<Transition> {
        metadb_handle_ptr track;
        pfc::string8 native;
        if (!manager->playlist_get_item_handle(track, playlist, position) || track == source->m_handle ||
            track->get_subsong_index() || !filesystem::g_get_native_path(track->get_path(), native)) {
            return std::nullopt;
        }
        return Transition{order, playlist_id, *source, {track, playlist, position}};
    };
    if (order == default_order) return destination(source->m_item + 1);

    const auto count = manager->playlist_get_item_count(playlist);
    if (count < 2) return std::nullopt;
    static std::mt19937 random{std::random_device{}()};
    std::uniform_int_distribution<t_size> pick(0, count - 2);
    for (unsigned attempt = 0; attempt < 8; ++attempt) {
        const auto position = pick(random);
        if (auto pair = destination(position + (position >= source->m_item))) return pair;
    }
    // Most playlists find a destination immediately. Use reservoir sampling for sparse ones.
    std::optional<Transition> chosen;
    t_size eligible = 0;
    for (t_size position = 0; position < count; ++position) {
        if (auto pair = destination(position);
            pair && std::uniform_int_distribution<t_size>(1, ++eligible)(random) == 1) {
            chosen = std::move(pair);
        }
    }
    return chosen;
}

std::vector<t_playback_queue_item> queue_items(const playlist_manager::ptr& manager) {
    pfc::list_t<t_playback_queue_item> items;
    manager->queue_get_contents(items);
    return {items.begin(), items.end()};
}

void log_transition(const std::string& message) {
    console::print("Foo Sonic MERT DJ Stretch: ", message.c_str());
}

void log_radio(const std::string& message) {
    console::print("Foo Sonic MERT Radio: ", message.c_str());
}

PlayedIntermediate played_item(const metadb_handle_ptr& track) {
    PlayedIntermediate item;
    pfc::string8 path;
    if (!track || !filesystem::g_get_native_path(track->get_path(), path)) return item;
    item.path = utf8_path(path.c_str());
    metadb_info_container::ptr info;
    if (track->get_info_ref(info)) {
        const auto tag = [&](const char* name) {
            const auto value = info->info().meta_get(name, 0);
            std::string text = value ? value : "";
            std::replace_if(text.begin(), text.end(), [](char c) {
                return c == '\t' || c == '\r' || c == '\n';
            }, ' ');
            return text;
        };
        item.artist = tag("ARTIST");
        item.title = tag("TITLE");
    }
    return item;
}

bool radio_needed(const metadb_handle_ptr& current) {
    const auto manager = playlist_manager_v5::get();
    const auto player = playback_control::get();
    if (!current || current->get_subsong_index() || player->get_stop_after_current() ||
        manager->queue_is_active()) {
        return false;
    }
    const auto order = manager->playback_order_get_active();
    if (order != default_order && order != random_order) return false;
    const auto location = playing_playlist_track(manager, player);
    if (!location) return true;
    if (order == random_order) return manager->playlist_get_item_count(location->m_playlist) < 2;
    return location->m_item + 1 >= manager->playlist_get_item_count(location->m_playlist);
}

class StretchJob : public threaded_process_callback {
public:
    using Complete = std::function<void(const std::optional<metadb_handle_list>&, bool)>;

    StretchJob(SearchRequest request, std::vector<JourneyStop> stops, JourneyOptions settings,
               std::shared_ptr<std::atomic_bool> cancelled, Complete done)
        : request_(std::move(request)), stops_(std::move(stops)), settings_(std::move(settings)),
          cancelled_(std::move(cancelled)), done_(std::move(done)) {}

    void run(threaded_process_status&, abort_callback& abort) override {
        const auto guard = [&] {
            abort.check();
            if (cancelled_->load()) throw exception_aborted();
        };
        try {
            guard();
            if (settings_.auto_max) {
                log_transition("Starting Auto transition with up to " + std::to_string(*settings_.auto_max) + " tracks.");
            } else {
                log_transition("Starting fixed transition with " + std::to_string(stops_.front().tracks_after) + " tracks.");
            }
            const auto route = find_journey(request_.root, request_.database, stops_, settings_,
                [](std::ostream&) {}, [](std::size_t, std::size_t) {}, guard, log_transition);
            metadb_handle_list tracks;
            for (auto track = route.begin() + 1; track != route.end() - 1; ++track) {
                guard();
                std::error_code error;
                if (!is_local_audio_file(utf8_path(*track), error)) {
                    throw std::runtime_error("Could not access an intermediate track: " + *track);
                }
                pfc::string8 normalized;
                filesystem::g_get_canonical_path(track->c_str(), normalized);
                tracks.add_item(metadb::get()->handle_create(normalized.c_str(), 0));
            }
            tracks_ = std::move(tracks);
        } catch (const exception_aborted&) {
            throw;
        } catch (const std::exception& error) {
            log_transition(std::string("Transition failed. ") + error.what());
        }
    }

    void on_done(ctx_t, bool aborted) override {
        done_(tracks_, aborted || cancelled_->load());
    }

private:
    SearchRequest request_;
    std::vector<JourneyStop> stops_;
    JourneyOptions settings_;
    std::shared_ptr<std::atomic_bool> cancelled_;
    Complete done_;
    std::optional<metadb_handle_list> tracks_;
};

class RadioJob : public threaded_process_callback {
public:
    using Complete = std::function<void(const std::optional<metadb_handle_ptr>&, bool)>;

    RadioJob(SearchRequest request, std::filesystem::path seed, JourneyOptions settings,
             std::shared_ptr<std::atomic_bool> cancelled, Complete done)
        : request_(std::move(request)), seed_(std::move(seed)), settings_(std::move(settings)),
          cancelled_(std::move(cancelled)), done_(std::move(done)) {}

    void run(threaded_process_status&, abort_callback& abort) override {
        const auto guard = [&] {
            abort.check();
            if (cancelled_->load()) throw exception_aborted();
        };
        try {
            guard();
            const auto next = find_radio_next(request_.root, request_.database, seed_, settings_,
                guard, log_radio);
            if (!next) {
                log_radio("No eligible next track was found.");
                return;
            }
            guard();
            std::error_code error;
            if (!is_local_audio_file(utf8_path(*next), error)) {
                throw std::runtime_error("Could not access the next radio track: " + *next);
            }
            pfc::string8 normalized;
            filesystem::g_get_canonical_path(next->c_str(), normalized);
            track_ = metadb::get()->handle_create(normalized.c_str(), 0);
        } catch (const exception_aborted&) {
            throw;
        } catch (const std::exception& error) {
            log_radio(std::string("Next track failed. ") + error.what());
        }
    }

    void on_done(ctx_t, bool aborted) override {
        done_(track_, aborted || cancelled_->load());
    }

private:
    SearchRequest request_;
    std::filesystem::path seed_;
    JourneyOptions settings_;
    std::shared_ptr<std::atomic_bool> cancelled_;
    Complete done_;
    std::optional<metadb_handle_ptr> track_;
};

class Stretch {
public:
    bool enabled() const { return enabled_; }

    void toggle(const SearchRequest& request, StretchOptions (*options)()) {
        ++revision_;
        if (enabled_) {
            enabled_ = false;
            cancel();
            withdraw();
            played_.clear();
            return;
        }
        request_ = request;
        options_ = options;
        enabled_ = true;
        requested_ = true;
        plan();
    }

    void track_started(metadb_handle_ptr track) {
        cancel();
        const auto revision = ++revision_;
        fb2k::inMainThread([this, track, revision] {
            safely([&] {
                if (!enabled_ || revision != revision_) return;
                if (track == expected_ && queued_pair_ && track != queued_pair_->destination.m_handle) {
                    remember_intermediate(track);
                }
                if (!owned_.empty() && track != expected_) withdraw();
                expected_.release();
                requested_ = true;
                plan();
            });
        });
    }

    void stopped(bool shutting_down) {
        ++revision_;
        cancel();
        played_.clear();
        if (shutting_down) enabled_ = false;
        if (owned_.empty()) return;
        fb2k::inMainThread([this, revision = revision_] {
            safely([&] { if (revision == revision_) withdraw(); });
        });
    }

    void clock_tick() {
        if (!enabled_ || owned_.empty() || !queued_pair_) return;
        const auto player = playback_control::get();
        const auto manager = playlist_manager_v5::get();
        const auto& pair = *queued_pair_;
        metadb_handle_ptr current;
        const bool source_changed = player->get_now_playing(current) && current == pair.source.m_handle &&
            playing_playlist_track(manager, player) != pair.source;
        if (source_changed || player->get_stop_after_current() || manager->playback_order_get_active() != pair.order ||
            !destination_matches(manager, pair)) {
            fb2k::inMainThread([this, revision = revision_] {
                safely([&] { if (revision == revision_) withdraw(); });
            });
        }
    }

    void queue_changed(playback_queue_callback::t_change_origin origin) {
        if (editing_ || !enabled_) return;
        if (origin == playback_queue_callback::changed_playback_advance) {
            if (owned_.empty()) return;
            auto current = queue_items(playlist_manager::get());
            if (current.size() < owned_.size() && std::equal(
                    current.begin(), current.end(), owned_.end() - current.size())) {
                const auto consumed = owned_.size() - current.size();
                expected_ = owned_[consumed - 1].m_handle;
                owned_ = std::move(current);
            }
            return;
        }

        cancel();
        if (owned_.empty()) return;
        if (origin == playback_queue_callback::changed_user_added) {
            fb2k::inMainThread([this] { safely([&] { withdraw(); }); });
        } else {
            // If the user removes queued entries, only retain ownership of the visible survivors.
            auto current = queue_items(playlist_manager::get());
            auto remaining = owned_.begin();
            for (const auto& item : current) {
                remaining = std::find(remaining, owned_.end(), item);
                if (remaining == owned_.end()) {
                    owned_.clear();
                    return;
                }
                ++remaining;
            }
            owned_ = std::move(current);
            if (!owned_.empty() && queued_pair_ && queued_pair_->order == random_order &&
                owned_.back() != queued_pair_->destination) {
                fb2k::inMainThread([this] { safely([&] { withdraw(); }); });
            }
        }
    }

    template <class Callback>
    static void safely(Callback&& callback) noexcept {
        try {
            callback();
        } catch (const std::exception& error) {
            console::print("Foo Sonic MERT DJ Stretch: ", error.what());
        }
    }

private:
    void remember_intermediate(const metadb_handle_ptr& track) {
        auto item = played_item(track);
        if (!item.path.empty()) played_.push_back(std::move(item));
    }

    void cancel() {
        requested_ = false;
        if (cancelled_) cancelled_->store(true);
    }

    void withdraw() {
        if (owned_.empty()) return;
        const auto manager = playlist_manager::get();
        const auto current = queue_items(manager);
        const auto owned = std::exchange(owned_, {});
        queued_pair_.reset();
        expected_.release();
        if (current.size() >= owned.size() && std::equal(owned.begin(), owned.end(), current.begin())) {
            const pfc::vartoggle_t<bool> edit(editing_, true);
            manager->queue_remove_mask(pfc::bit_array_range(0, owned.size()));
        }
    }

    void plan() {
        if (!enabled_ || !requested_ || cancelled_) return;
        requested_ = false;
        const auto manager = playlist_manager::get();
        const auto options = options_();
        if (!options.count || manager->queue_is_active()) return;
        const auto pair = next_transition();
        if (!pair) return;
        pfc::string8 from, to;
        if (!filesystem::g_get_native_path(pair->source.m_handle->get_path(), from) ||
            !filesystem::g_get_native_path(pair->destination.m_handle->get_path(), to)) return;
        std::vector<JourneyStop> stops{{utf8_path(from.c_str()), options.count}, {utf8_path(to.c_str()), 0}};
        JourneyOptions settings;
        settings.device = request_.device;
        settings.use_boundaries = options.use_boundaries;
        if (options.automatic) settings.auto_max = options.count;
        settings.played = played_;
        cancelled_ = std::make_shared<std::atomic_bool>(false);
        try {
            auto job = fb2k::service_new<StretchJob>(request_, std::move(stops), std::move(settings), cancelled_,
                [this, pair = *pair, options](const std::optional<metadb_handle_list>& tracks, bool aborted) noexcept {
                    cancelled_.reset();
                    safely([&] {
                        if (aborted) log_transition("Transition canceled.");
                        else if (tracks) finish_transition(pair, options, *tracks);
                        plan();
                    });
                });
            threaded_process::g_run_modeless(job, threaded_process::flag_silent, core_api::get_main_window(),
                "Foo Sonic MERT DJ Stretch");
        } catch (...) {
            cancelled_.reset();
            throw;
        }
    }

    void finish_transition(const Transition& pair, const StretchOptions& options, metadb_handle_list_cref tracks) {
        const auto manager = playlist_manager_v5::get();
        const auto player = playback_control::get();
        if (!enabled_ || options_() != options || manager->queue_is_active() || player->get_stop_after_current() ||
            manager->playback_order_get_active() != pair.order || playing_playlist_track(manager, player) != pair.source ||
            !destination_matches(manager, pair)) {
            log_transition("Transition no longer current.");
            return;
        }
        const auto added = tracks.get_count();
        if (!added) {
            log_transition("Auto chose a direct transition.");
            if (pair.order != random_order) return;
        }
        const pfc::vartoggle_t<bool> edit(editing_, true);
        for (const auto& track : tracks) manager->queue_add_item(track);
        // Keep the chosen destination anchored to its original playlist row.
        manager->queue_add_item_playlist(pair.destination.m_playlist, pair.destination.m_item);
        owned_ = queue_items(manager);
        queued_pair_ = pair;
        if (added) log_transition("Queued " + std::to_string(added) + " intermediate tracks.");
        else log_transition("Queued the Random destination for direct playback.");
    }

    SearchRequest request_;
    StretchOptions (*options_)() = nullptr;
    std::shared_ptr<std::atomic_bool> cancelled_;
    std::vector<t_playback_queue_item> owned_;
    std::vector<PlayedIntermediate> played_;
    std::optional<Transition> queued_pair_;
    metadb_handle_ptr expected_;
    std::uint64_t revision_ = 0;
    bool enabled_ = false;
    bool requested_ = false;
    bool editing_ = false;
};

Stretch stretch;

class Radio {
public:
    bool enabled() const { return enabled_; }

    void toggle(const SearchRequest& request) {
        ++revision_;
        if (enabled_) {
            enabled_ = false;
            cancel();
            withdraw();
            played_.clear();
            return;
        }
        request_ = request;
        enabled_ = true;
        played_.clear();
        metadb_handle_ptr current;
        if (playback_control::get()->get_now_playing(current) && current) {
            remember(current);
            requested_ = true;
            plan();
        }
    }

    void track_started(metadb_handle_ptr track) {
        cancel();
        const auto revision = ++revision_;
        fb2k::inMainThread([this, track, revision] {
            safely([&] {
                if (!enabled_ || revision != revision_) return;
                if (!owned_.empty() && track != expected_) withdraw();
                expected_.release();
                remember(track);
                requested_ = true;
                plan();
            });
        });
    }

    void stopped(bool shutting_down) {
        ++revision_;
        cancel();
        if (shutting_down) {
            enabled_ = false;
            played_.clear();
        }
        if (owned_.empty()) return;
        fb2k::inMainThread([this, revision = revision_] {
            safely([&] { if (revision == revision_) withdraw(); });
        });
    }

    void clock_tick() {
        if (!enabled_ || owned_.empty()) return;
        const auto manager = playlist_manager_v5::get();
        const auto player = playback_control::get();
        const auto current = queue_items(manager);
        if (player->get_stop_after_current() || current.empty() || current.front() != owned_.front()) {
            fb2k::inMainThread([this, revision = revision_] {
                safely([&] { if (revision == revision_) withdraw(); });
            });
        }
    }

    void queue_changed(playback_queue_callback::t_change_origin origin) {
        if (editing_ || !enabled_) return;
        if (origin == playback_queue_callback::changed_playback_advance) {
            if (owned_.empty()) return;
            auto current = queue_items(playlist_manager::get());
            if (current.size() < owned_.size() && std::equal(
                    current.begin(), current.end(), owned_.end() - current.size())) {
                const auto consumed = owned_.size() - current.size();
                expected_ = owned_[consumed - 1].m_handle;
                owned_ = std::move(current);
            }
            return;
        }
        cancel();
        if (origin == playback_queue_callback::changed_user_added) {
            if (!owned_.empty()) fb2k::inMainThread([this] { safely([&] { withdraw(); }); });
            return;
        }
        if (!owned_.empty()) {
            const auto current = queue_items(playlist_manager::get());
            if (std::find(current.begin(), current.end(), owned_.front()) == current.end()) owned_.clear();
        }
        if (!playlist_manager::get()->queue_is_active()) {
            fb2k::inMainThread([this] {
                safely([&] {
                    if (!enabled_) return;
                    requested_ = true;
                    plan();
                });
            });
        }
    }

    template <class Callback>
    static void safely(Callback&& callback) noexcept {
        try {
            callback();
        } catch (const std::exception& error) {
            console::print("Foo Sonic MERT Radio: ", error.what());
        }
    }

private:
    void remember(const metadb_handle_ptr& track) {
        auto item = played_item(track);
        if (item.path.empty()) return;
        if (!played_.empty() && played_.back().path == item.path) return;
        played_.push_back(std::move(item));
        if (played_.size() > radio_history_limit) played_.erase(played_.begin());
    }

    void cancel() {
        requested_ = false;
        if (cancelled_) cancelled_->store(true);
    }

    void withdraw() {
        if (owned_.empty()) return;
        const auto manager = playlist_manager::get();
        const auto current = queue_items(manager);
        const auto owned = std::exchange(owned_, {});
        expected_.release();
        if (!owned.empty() && !current.empty() && current.front() == owned.front()) {
            const pfc::vartoggle_t<bool> edit(editing_, true);
            manager->queue_remove_mask(pfc::bit_array_range(0, 1));
        }
    }

    void plan() {
        if (!enabled_ || !requested_ || cancelled_) return;
        requested_ = false;
        const auto player = playback_control::get();
        metadb_handle_ptr current;
        if (!player->get_now_playing(current) || !current) return;
        if (!owned_.empty() || !radio_needed(current)) return;
        pfc::string8 native;
        if (!filesystem::g_get_native_path(current->get_path(), native)) return;
        log_radio("Planning the next track.");
        JourneyOptions settings;
        settings.device = request_.device;
        settings.played = played_;
        cancelled_ = std::make_shared<std::atomic_bool>(false);
        try {
            auto job = fb2k::service_new<RadioJob>(request_, utf8_path(native.c_str()), std::move(settings),
                cancelled_, [this, current, revision = revision_](
                    const std::optional<metadb_handle_ptr>& next, bool aborted) noexcept {
                    cancelled_.reset();
                    safely([&] {
                        if (!enabled_) return;
                        if (revision == revision_) {
                            if (aborted) {
                                log_radio("Next track canceled.");
                                return;
                            }
                            if (!next || !*next) return;
                            finish_next(current, *next);
                            return;
                        }
                        if (requested_) plan();
                    });
                });
            threaded_process::g_run_modeless(job, threaded_process::flag_silent, core_api::get_main_window(),
                "Foo Sonic MERT Radio");
        } catch (...) {
            cancelled_.reset();
            throw;
        }
    }

    void finish_next(const metadb_handle_ptr& current, const metadb_handle_ptr& next) {
        const auto manager = playlist_manager_v5::get();
        const auto player = playback_control::get();
        metadb_handle_ptr now;
        if (!player->get_now_playing(now) || now != current || !radio_needed(current)) return;
        const pfc::vartoggle_t<bool> edit(editing_, true);
        manager->queue_add_item(next);
        owned_ = queue_items(manager);
        log_radio("Queued the next radio track.");
    }

    SearchRequest request_;
    std::shared_ptr<std::atomic_bool> cancelled_;
    std::vector<t_playback_queue_item> owned_;
    std::vector<PlayedIntermediate> played_;
    metadb_handle_ptr expected_;
    std::uint64_t revision_ = 0;
    bool enabled_ = false;
    bool requested_ = false;
    bool editing_ = false;
};

Radio radio;

class StretchPlayback : public play_callback_static {
public:
    unsigned get_flags() override {
        return flag_on_playback_new_track | flag_on_playback_stop | flag_on_playback_time;
    }

    void on_playback_new_track(metadb_handle_ptr track) noexcept override {
        if (stretch.enabled()) Stretch::safely([&] { stretch.track_started(track); });
        if (radio.enabled()) Radio::safely([&] { radio.track_started(track); });
    }
    void on_playback_stop(play_control::t_stop_reason reason) noexcept override {
        if (reason != play_control::stop_reason_starting_another) {
            Stretch::safely([&] { stretch.stopped(reason == play_control::stop_reason_shutting_down); });
            Radio::safely([&] { radio.stopped(reason == play_control::stop_reason_shutting_down); });
        }
    }
    void on_playback_time(double) noexcept override {
        Stretch::safely([&] { stretch.clock_tick(); });
        Radio::safely([&] { radio.clock_tick(); });
    }
    void on_playback_starting(play_control::t_track_command, bool) noexcept override {}
    void on_playback_seek(double) noexcept override {}
    void on_playback_pause(bool) noexcept override {}
    void on_playback_edited(metadb_handle_ptr) noexcept override {}
    void on_playback_dynamic_info(const file_info&) noexcept override {}
    void on_playback_dynamic_info_track(const file_info&) noexcept override {}
    void on_volume_change(float) noexcept override {}
};

class StretchQueue : public playback_queue_callback {
public:
    void on_changed(t_change_origin origin) noexcept override {
        Stretch::safely([&] { stretch.queue_changed(origin); });
        Radio::safely([&] { radio.queue_changed(origin); });
    }
};

play_callback_static_factory_t<StretchPlayback> playback_events;
service_factory_single_t<StretchQueue> queue_events;

}

bool dj_stretch_enabled() { return stretch.enabled(); }

void toggle_dj_stretch(const SearchRequest& request, StretchOptions (*options)()) {
    stretch.toggle(request, options);
}

bool sonic_radio_enabled() { return radio.enabled(); }

void toggle_sonic_radio(const SearchRequest& request) {
    radio.toggle(request);
}

}
