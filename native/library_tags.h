#pragma once

#include <cstddef>
#include <functional>
#include <iosfwd>

#include <foobar2000/SDK/foobar2000.h>

namespace sonic {

using LibraryTagProgress = std::function<void(std::size_t index, std::size_t total)>;

void write_library_tags(std::ostream& output, metadb_handle_list_cref items,
                        abort_callback& abort, const LibraryTagProgress& progress = {});

}
