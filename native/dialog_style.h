#pragma once

#include <windows.h>

namespace sonic {

// Gives the dialog's group boxes and list boxes a subtle one-pixel border that
// follows the current foobar2000 light or dark colour scheme.
void apply_subtle_borders(HWND dialog);

}
