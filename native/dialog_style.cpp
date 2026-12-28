#include "dialog_style.h"

#include <commctrl.h>
#include <cwchar>

namespace sonic {
namespace {

constexpr UINT_PTR groupbox_subclass_id = 1;
constexpr UINT_PTR frame_subclass_id = 2;

struct ControlColors {
    COLORREF background;
    COLORREF text;
};

UINT dark_mode_message() {
    static const UINT message = RegisterWindowMessageW(L"libPPUI:msgSetDarkMode");
    return message;
}

COLORREF blend_color(COLORREF background, COLORREF text, unsigned percent) {
    const auto mix = [percent](BYTE from, BYTE to) {
        return static_cast<BYTE>((static_cast<unsigned>(from) * (100 - percent) +
                                  static_cast<unsigned>(to) * percent + 50) / 100);
    };
    return RGB(mix(GetRValue(background), GetRValue(text)),
               mix(GetGValue(background), GetGValue(text)),
               mix(GetBValue(background), GetBValue(text)));
}

ControlColors query_control_colors(HWND control, UINT message) {
    const bool window_color = message == WM_CTLCOLORLISTBOX || message == WM_CTLCOLOREDIT;
    COLORREF background = GetSysColor(window_color ? COLOR_WINDOW : COLOR_BTNFACE);
    COLORREF text = GetSysColor(COLOR_WINDOWTEXT);
    const HWND parent = GetParent(control);
    const HDC dc = GetDC(control);
    if (!dc) return {background, text};
    SetBkColor(dc, background);
    SetTextColor(dc, text);
    const auto brush = reinterpret_cast<HBRUSH>(SendMessageW(parent, message,
        reinterpret_cast<WPARAM>(dc),
        message == WM_CTLCOLORDLG ? reinterpret_cast<LPARAM>(parent) : reinterpret_cast<LPARAM>(control)));
    if (brush == static_cast<HBRUSH>(GetStockObject(DC_BRUSH))) {
        background = GetDCBrushColor(dc);
    } else if (brush) {
        LOGBRUSH entry{};
        if (GetObjectW(brush, sizeof(entry), &entry) == sizeof(entry) && entry.lbStyle == BS_SOLID) {
            background = entry.lbColor;
        }
    }
    const COLORREF queried_text = GetTextColor(dc);
    if (queried_text != CLR_INVALID) text = queried_text;
    ReleaseDC(control, dc);
    return {background, text};
}

void paint_groupbox(HWND window, HDC dc) {
    RECT client{};
    if (!GetClientRect(window, &client) || client.right <= 0 || client.bottom <= 0) return;
    const auto colors = query_control_colors(window, WM_CTLCOLORDLG);
    const auto border = blend_color(colors.background, colors.text, 20);

    SetDCBrushColor(dc, colors.background);
    FillRect(dc, &client, static_cast<HBRUSH>(GetStockObject(DC_BRUSH)));

    const auto font = reinterpret_cast<HFONT>(SendMessageW(window, WM_GETFONT, 0, 0));
    const HGDIOBJ old_font = font ? SelectObject(dc, font) : nullptr;
    TEXTMETRICW metrics{};
    GetTextMetricsW(dc, &metrics);
    const int line_top = metrics.tmHeight > 2 ? metrics.tmHeight / 2 : 0;
    const int dpi = GetDeviceCaps(dc, LOGPIXELSX);
    const int scale = dpi > 0 ? dpi : 96;
    const int margin = MulDiv(10, scale, 96);
    const int padding = MulDiv(2, scale, 96);
    const int corner = MulDiv(8, scale, 96);

    const HPEN pen = CreatePen(PS_SOLID, 1, border);
    const HGDIOBJ old_pen = SelectObject(dc, pen);
    const HGDIOBJ old_brush = SelectObject(dc, GetStockObject(NULL_BRUSH));
    RoundRect(dc, client.left, line_top, client.right, client.bottom, corner, corner);
    SelectObject(dc, old_brush);
    SelectObject(dc, old_pen);
    DeleteObject(pen);

    wchar_t text[256]{};
    const int length = GetWindowTextW(window, text, static_cast<int>(sizeof(text) / sizeof(text[0])));
    if (length > 0) {
        RECT measure{0, 0, 0, 0};
        DrawTextW(dc, text, length, &measure, DT_CALCRECT | DT_SINGLELINE | DT_NOPREFIX);
        RECT gap{margin - padding, line_top, margin + measure.right + padding, line_top + 1};
        if (gap.left < client.left) gap.left = client.left;
        if (gap.right > client.right) gap.right = client.right;
        SetDCBrushColor(dc, colors.background);
        FillRect(dc, &gap, static_cast<HBRUSH>(GetStockObject(DC_BRUSH)));

        SetBkMode(dc, TRANSPARENT);
        const auto label_color = IsWindowEnabled(window) ? colors.text
            : blend_color(colors.background, colors.text, 50);
        SetTextColor(dc, label_color);
        RECT label{margin, 0, client.right - margin, metrics.tmHeight + 2};
        DrawTextW(dc, text, length, &label, DT_SINGLELINE | DT_LEFT | DT_TOP | DT_NOPREFIX);
    }
    if (old_font) SelectObject(dc, old_font);
}

void paint_frame_border(HWND window) {
    RECT bounds{};
    if (!GetWindowRect(window, &bounds)) return;
    const int width = bounds.right - bounds.left;
    const int height = bounds.bottom - bounds.top;
    if (width <= 0 || height <= 0) return;
    const HDC dc = GetWindowDC(window);
    if (!dc) return;
    wchar_t class_name[32]{};
    GetClassNameW(window, class_name, static_cast<int>(sizeof(class_name) / sizeof(class_name[0])));
    UINT color_message = WM_CTLCOLORLISTBOX;
    if (_wcsicmp(class_name, L"Edit") == 0) {
        const bool readonly = (GetWindowLongPtrW(window, GWL_STYLE) & ES_READONLY) != 0;
        color_message = readonly ? WM_CTLCOLORSTATIC : WM_CTLCOLOREDIT;
    }
    const auto colors = query_control_colors(window, color_message);
    const auto border = blend_color(colors.background, colors.text, 20);
    SetDCBrushColor(dc, border);
    const auto brush = static_cast<HBRUSH>(GetStockObject(DC_BRUSH));
    const RECT top{0, 0, width, 1};
    const RECT bottom{0, height - 1, width, height};
    const RECT left{0, 0, 1, height};
    const RECT right{width - 1, 0, width, height};
    FillRect(dc, &top, brush);
    FillRect(dc, &bottom, brush);
    FillRect(dc, &left, brush);
    FillRect(dc, &right, brush);
    ReleaseDC(window, dc);
}

void refresh_border(HWND window, bool include_frame) {
    RedrawWindow(window, nullptr, nullptr,
                 RDW_INVALIDATE | RDW_ERASE | (include_frame ? RDW_FRAME : 0) | RDW_UPDATENOW);
}

LRESULT CALLBACK groupbox_subclass_proc(HWND window, UINT message, WPARAM wparam, LPARAM lparam,
                                        UINT_PTR, DWORD_PTR) {
    if (message == WM_ERASEBKGND) return 1;
    if (message == WM_PAINT) {
        PAINTSTRUCT paint{};
        const HDC dc = BeginPaint(window, &paint);
        paint_groupbox(window, dc);
        EndPaint(window, &paint);
        return 0;
    }
    if (message == WM_PRINTCLIENT) {
        paint_groupbox(window, reinterpret_cast<HDC>(wparam));
        return 0;
    }
    if (message == WM_THEMECHANGED || message == WM_SYSCOLORCHANGE ||
        message == dark_mode_message()) {
        const LRESULT result = DefSubclassProc(window, message, wparam, lparam);
        refresh_border(window, false);
        return result;
    }
    if (message == WM_NCDESTROY) {
        RemoveWindowSubclass(window, groupbox_subclass_proc, groupbox_subclass_id);
    }
    return DefSubclassProc(window, message, wparam, lparam);
}

LRESULT CALLBACK frame_subclass_proc(HWND window, UINT message, WPARAM wparam, LPARAM lparam,
                                     UINT_PTR, DWORD_PTR) {
    if (message == WM_NCPAINT) {
        const LRESULT result = DefSubclassProc(window, message, wparam, lparam);
        paint_frame_border(window);
        return result;
    }
    if (message == WM_THEMECHANGED || message == WM_SYSCOLORCHANGE ||
        message == dark_mode_message()) {
        const LRESULT result = DefSubclassProc(window, message, wparam, lparam);
        refresh_border(window, true);
        return result;
    }
    if (message == WM_NCDESTROY) {
        RemoveWindowSubclass(window, frame_subclass_proc, frame_subclass_id);
    }
    return DefSubclassProc(window, message, wparam, lparam);
}

} // namespace

void apply_subtle_borders(HWND dialog) {
    if (!dialog) return;
    EnumChildWindows(dialog, [](HWND child, LPARAM) -> BOOL {
        wchar_t class_name[32]{};
        GetClassNameW(child, class_name, static_cast<int>(sizeof(class_name) / sizeof(class_name[0])));
        const auto style = GetWindowLongPtrW(child, GWL_STYLE);
        const auto exstyle = GetWindowLongPtrW(child, GWL_EXSTYLE);
        if (_wcsicmp(class_name, L"Button") == 0) {
            if ((style & BS_TYPEMASK) == BS_GROUPBOX) {
                SetWindowSubclass(child, groupbox_subclass_proc, groupbox_subclass_id, 0);
            }
            return TRUE;
        }
        const bool frame_control =
            _wcsicmp(class_name, L"ListBox") == 0 || _wcsicmp(class_name, L"Edit") == 0 ||
            _wcsicmp(class_name, L"SysListView32") == 0 ||
            _wcsicmp(class_name, L"libPPUI:CListControl") == 0;
        if (!frame_control) return TRUE;

        const bool bordered = (style & WS_BORDER) != 0 ||
            (exstyle & (WS_EX_CLIENTEDGE | WS_EX_STATICEDGE)) != 0;
        if (!bordered) return TRUE;

        // The dialog manager can give edit and list controls a two-pixel
        // WS_EX_CLIENTEDGE border. Normalize everything to a one-pixel
        // WS_EX_STATICEDGE frame that we repaint ourselves.
        const auto normalized_style = static_cast<LONG_PTR>(style & ~WS_BORDER);
        const auto normalized_exstyle = static_cast<LONG_PTR>(
            (exstyle & ~WS_EX_CLIENTEDGE) | WS_EX_STATICEDGE);
        SetWindowSubclass(child, frame_subclass_proc, frame_subclass_id, 0);
        if (normalized_style != style || normalized_exstyle != exstyle) {
            if (normalized_style != style) SetWindowLongPtrW(child, GWL_STYLE, normalized_style);
            if (normalized_exstyle != exstyle) {
                SetWindowLongPtrW(child, GWL_EXSTYLE, normalized_exstyle);
            }
            SetWindowPos(child, nullptr, 0, 0, 0, 0,
                         SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED);
        }
        return TRUE;
    }, 0);
}

} // namespace sonic
