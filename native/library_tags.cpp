#include "library_tags.h"

#include <algorithm>
#include <cmath>
#include <ostream>
#include <string>
#include <string_view>

namespace sonic {

void write_library_tags(std::ostream& output, metadb_handle_list_cref items,
                        abort_callback& abort, const LibraryTagProgress& progress) {
    const auto total = items.get_count();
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
        if (progress && total && index % 2048 == 0) progress(index, total);
        const auto& track = items[index];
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
    if (progress) progress(1, 1);
}

}
