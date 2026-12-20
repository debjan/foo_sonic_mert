#pragma once

#include "search.h"

namespace sonic {

inline constexpr unsigned default_stretch_tracks = 3;

struct StretchOptions {
    unsigned count;
    bool automatic;
    bool use_boundaries = true;
    bool operator==(const StretchOptions&) const = default;
};

bool dj_stretch_enabled();
void toggle_dj_stretch(const SearchRequest& request, StretchOptions (*options)());

}
