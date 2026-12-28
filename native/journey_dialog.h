#pragma once

#include "search.h"

namespace sonic {

struct JourneyEntry {
    JourneyStop stop;
    std::string title;
};

using PreviewJourney = std::function<bool(HWND, const std::vector<JourneyEntry>&, const JourneyOptions&, metadb_handle_list&)>;
using JourneyAccepted = std::function<void(std::vector<JourneyEntry>, const JourneyOptions&, metadb_handle_list)>;

void edit_journey(std::vector<JourneyEntry> entries, JourneyOptions settings,
                  PreviewJourney preview, JourneyAccepted on_accept);

}
