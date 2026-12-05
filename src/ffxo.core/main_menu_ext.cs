using System.Runtime.InteropServices;

namespace FFXO.Core;

/// <summary>
///     Adds "Quests" (quest log), "Settings" and "Quit Game" entries to the game's native main menu (prototype for plan milestone D2).
///     Main menu internals (docs/re/ffx-exe.md, "Main menu"):
///     <list type="bullet">
///       <item>FUN_008e1c60(window_flag, mode) builds the entry list: 8-byte entries {int type; short enabled;
///       short needs_character} at +0x1471568, count at +0x1471688, widest label at +0x1471550.</item>
///       <item>FUN_008ddf80(type) / FUN_008ddf60(type) return the label / help text (message table 9).</item>
///       <item>FUN_008e24c0(index) opens the submenu for the selected entry; afterwards the main menu waits
///       (state 0x1A) until the flag at +0x1471554 is set, then resumes.</item>
///     </list>
///     Our entry uses type 0x1E, which the game never puts in its availability mask.
/// </summary>
public static unsafe class MainMenuExt {
    // types the game never puts in its availability mask (its position table, VA 0xC5B2D4, is 0 for 0x15-0x1F)
    public const int QUEST_TYPE = 0x1D, ENTRY_TYPE = 0x1E, QUIT_TYPE = 0x1F;

    private const nint ENTRIES = 0x1471568, COUNT = 0x1471688, LABEL_WIDTH = 0x1471550, SUBMENU_DONE = 0x1471554;
    private const int MAX_ENTRIES = 36;

    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate void d_build(int window_flag, uint mode);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate nint d_text(uint type);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate uint d_open(uint index);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate int d_text_width(nint text);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate void d_menu_open(int id, int arg);    // FUN_008aa100
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate void d_menu_deactivate(int id);       // FUN_008aad70
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate void d_button(int index, float x, float y, float z, int anim); // FUN_008e22a0

    // Button column layout, read by FUN_008e22a0: y = 194 + index * ROW_PITCH; the frame is cut from a texture at
    // v = index * FRAME_V_PITCH (one slice per position, 11 slices). Both are patched around our calls only.
    private const nint ROW_PITCH = 0x75EEC8;        // float 75.0 (shared with other menus)
    private const nint FRAME_V_PITCH = 0x766878;    // double 74.7 (only FUN_008e22a0)
    private const int NATIVE_ROWS = 11;
    private static d_button? _h_button, _n_button;
    [DllImport("kernel32.dll")] private static extern bool VirtualProtect(nint addr, nuint size, uint prot, out uint old);

    private const int MAIN_MENU_ID = 1;
    private const nint GAME_WINDOW = 0x8C9CE8;          // DAT_00cc9ce8: the game's HWND
    private const uint WM_CLOSE = 0x10;
    private const nint DIALOG_PTR = 0x1FCC120;          // DAT_023cc120: the open message/choice window
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate void d_dialog(nint text, nint choice0, nint choice1);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate void d_void();
    private static bool _quit_dialog_open;
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate void d_menu_ctrl(nint menu);
    private static d_menu_ctrl? _h_main_ctrl, _n_main_ctrl;
    private const int DIALOG_LAYER = 8;                  // windows draw by layer (+0x3E, 0..8); the main menu window is 7
    private static int _quit_dialog_delay = -1;          // frames left before the dialog is created (-1: none pending)
    private static int _quit_dialog_frames;
    public static Action<string>? log;
    private static byte* _quit_question, _yes, _no;
    [DllImport("user32.dll")] private static extern int PostMessageW(nint hwnd, uint msg, nint wparam, nint lparam);

    private static d_build? _h_build, _n_build;
    private static d_text? _h_label, _n_label, _h_help, _n_help;
    private static d_open? _h_open, _n_open;

    private static byte* _label, _help, _quit_label, _quit_help, _quest_label, _quest_help;
    public static int appended;

    public static bool install(FhModule owner) {
        _quest_label = encode("Quests");
        _quest_help  = encode("View active and completed quests.");
        _label = encode("Settings");
        _help  = encode("Change FFX Overhaul and game settings.");
        _quit_label = encode("Quit Game");
        _quit_help  = encode("Close the game and return to the desktop.");
        _quit_question = encode("Are you sure you want to quit?{LF}(Unsaved progress will not be saved)");
        _yes = encode("Yes");
        _no  = encode("No");
        _h_build = h_build; _h_label = h_label; _h_help = h_help; _h_open = h_open;
        return new FhCallHandle<d_build>(new FhCallLocation(0x4E1C60, 0)).hook(owner, _h_build)
            && new FhCallHandle<d_text>(new FhCallLocation(0x4DDF80, 0)).hook(owner, _h_label)
            && new FhCallHandle<d_text>(new FhCallLocation(0x4DDF60, 0)).hook(owner, _h_help)
            && new FhCallHandle<d_open>(new FhCallLocation(0x4E24C0, 0)).hook(owner, _h_open)
            && install_button_hook(owner)
            && new FhCallHandle<d_menu_ctrl>(new FhCallLocation(0x4E0350, 0)).hook(owner, _h_main_ctrl = h_main_ctrl);
    }

    private static bool install_button_hook(FhModule owner) {
        nint base_addr = (nint)FhUtil.ptr_at<byte>(0);
        if (!VirtualProtect(base_addr + ROW_PITCH, 4, 0x04 /* PAGE_READWRITE */, out _)) return false;
        if (!VirtualProtect(base_addr + FRAME_V_PITCH, 8, 0x04, out _)) return false;
        _h_button = h_button;
        return new FhCallHandle<d_button>(new FhCallLocation(0x4E22A0, 0)).hook(owner, _h_button);
    }

    /// <summary>Draws one main menu button. With more than 11 entries the rows are squeezed to fit the panel, and
    /// positions past the 11th reuse the 11th frame slice (the texture has no more).</summary>
    private static void h_button(int index, float x, float y, float z, int anim) {
        _n_button ??= new FhCallHandle<d_button>(new FhCallLocation(0x4E22A0, 0)).chain_from(_h_button!).fnptr;
        int count = *FhUtil.ptr_at<int>(COUNT);
        if (count <= NATIVE_ROWS && index < NATIVE_ROWS) { _n_button!(index, x, y, z, anim); return; }
        float* row_pitch = FhUtil.ptr_at<float>(ROW_PITCH);
        double* frame_pitch = FhUtil.ptr_at<double>(FRAME_V_PITCH);
        float old_row = *row_pitch;
        double old_frame = *frame_pitch;
        if (count > NATIVE_ROWS) *row_pitch = old_row * (NATIVE_ROWS - 1) / (count - 1);
        if (index >= NATIVE_ROWS) *frame_pitch = old_frame * (NATIVE_ROWS - 1) / index;
        try { _n_button!(index, x, y, z, anim); }
        finally { *row_pitch = old_row; *frame_pitch = old_frame; }
    }

    private static byte* encode(string text) {
        byte[] utf8 = System.Text.Encoding.UTF8.GetBytes(text);
        byte* buf = (byte*)NativeMemory.AllocZeroed(256);
        FhEncoding.encode(utf8, new Span<byte>(buf, 255), FhLangId.English, FhGameId.FFX);
        return buf;
    }

    private static void h_build(int window_flag, uint mode) {
        _n_build ??= new FhCallHandle<d_build>(new FhCallLocation(0x4E1C60, 0)).chain_from(_h_build!).fnptr;
        _n_build!(window_flag, mode);
        // only the normal main menu (special modes 0xC-0x10 and 0x18 build single-entry lists)
        if (mode is >= 0xC and <= 0x10 or 0x18) return;
        int* count = FhUtil.ptr_at<int>(COUNT);
        if (*count <= 0) return;
        append(count, QUEST_TYPE, _quest_label);
        append(count, ENTRY_TYPE, _label);
        append(count, QUIT_TYPE, _quit_label);
    }

    private static void append(int* count, int type, byte* label) {
        if (*count >= MAX_ENTRIES) return;
        int* entry = FhUtil.ptr_at<int>(ENTRIES) + *count * 2;
        entry[0] = type;
        ((short*)(entry + 1))[0] = 1;   // enabled
        ((short*)(entry + 1))[1] = 0;   // no character selection
        (*count)++;
        appended++;
        int w = new FhCallHandle<d_text_width>(new FhCallLocation(0x4DC9E0, 0)).fnptr!((nint)label);
        int* width = FhUtil.ptr_at<int>(LABEL_WIDTH);
        if (w > *width) *width = w;
    }

    private static nint h_label(uint type) {
        if (type == QUEST_TYPE) return (nint)_quest_label;
        if (type == ENTRY_TYPE) return (nint)_label;
        if (type == QUIT_TYPE) return (nint)_quit_label;
        _n_label ??= new FhCallHandle<d_text>(new FhCallLocation(0x4DDF80, 0)).chain_from(_h_label!).fnptr;
        return _n_label!(type);
    }

    private static nint h_help(uint type) {
        if (type == QUEST_TYPE) return (nint)_quest_help;
        if (type == ENTRY_TYPE) return (nint)_help;
        if (type == QUIT_TYPE) return (nint)_quit_help;
        _n_help ??= new FhCallHandle<d_text>(new FhCallLocation(0x4DDF60, 0)).chain_from(_h_help!).fnptr;
        return _n_help!(type);
    }

    private static uint h_open(uint index) {
        int* entries = FhUtil.ptr_at<int>(ENTRIES);
        if (index < MAX_ENTRIES && entries[index * 2] == QUEST_TYPE) {
            // the quest log uses the same Config screen as Settings, with a different option list
            if (NativeSettings.prepare_quest_log()) {
                new FhCallHandle<d_menu_open>(new FhCallLocation(0x4AA100, 0)).fnptr!(NativeSettings.CONFIG_MENU_ID, 0);
                new FhCallHandle<d_menu_deactivate>(new FhCallLocation(0x4AAD70, 0)).fnptr!(MAIN_MENU_ID);
            }
            else not_opened("Quests");
            return QUEST_TYPE;
        }
        if (index < MAX_ENTRIES && entries[index * 2] == ENTRY_TYPE) {
            // open the game's Config screen with our options, the way the main menu opens any submenu: open it, then
            // deactivate the main menu. Config's own close path re-opens the main menu (FUN_008aad70(10), FUN_008aa100(1, 0)).
            if (NativeSettings.prepare()) {
                new FhCallHandle<d_menu_open>(new FhCallLocation(0x4AA100, 0)).fnptr!(NativeSettings.CONFIG_MENU_ID, 0);
                new FhCallHandle<d_menu_deactivate>(new FhCallLocation(0x4AAD70, 0)).fnptr!(MAIN_MENU_ID);
            }
            else not_opened("Settings");
            return ENTRY_TYPE;
        }
        if (index < MAX_ENTRIES && entries[index * 2] == QUIT_TYPE) {
            // the game's Yes/No dialog (FUN_008e33a0(question, choice 0, choice 1); its cursor starts on choice 1, "No").
            // The main menu stays active underneath, waiting like it does for a submenu; update() polls the answer.
            // Created a few frames later, once confirm is released: created now, it took the same confirm press that
            // chose "Quit Game" and answered itself at once.
            _quit_dialog_delay = 2;
            return QUIT_TYPE;
        }
        NativeSettings.restore();
        _n_open ??= new FhCallHandle<d_open>(new FhCallLocation(0x4E24C0, 0)).chain_from(_h_open!).fnptr;
        return _n_open!(index);
    }

    // the main menu waits for a submenu it was told about; when ours could not open, it is re-opened instead
    private static bool _reopen_menu;

    private static void not_opened(string what) {
        log?.Invoke($"Main menu: {what} could not open (the Config screen is not registered); back to the main menu");
        _reopen_menu = true;
    }

    /// <summary>Call from PostUpdate (game thread).</summary>
    public static void update() {
        NativeSettings.update();
        if (_reopen_menu) { _reopen_menu = false; return_to_main_menu(); }
        if (_quit_dialog_delay >= 0) {
            if (_quit_dialog_delay > 0) _quit_dialog_delay--;
            else if ((*FhInput.raw & 0x20) == 0) {           // confirm released
                _quit_dialog_delay = -1;
                new FhCallHandle<d_dialog>(new FhCallLocation(0x4E33A0, 0)).fnptr!((nint)_quit_question, (nint)_yes, (nint)_no);
                nint created = FhUtil.get_at<nint>(DIALOG_PTR);
                if (created != 0) *(byte*)(created + 0x3E) = DIALOG_LAYER;   // above the main menu, not behind it
                _quit_dialog_open = true;
                _quit_dialog_frames = 0;
            }
            return;
        }
        if (!_quit_dialog_open) return;
        _quit_dialog_frames++;
        nint dialog = FhUtil.get_at<nint>(DIALOG_PTR);
        if (dialog == 0) { log?.Invoke($"Quit dialog: gone after {_quit_dialog_frames} frames"); _quit_dialog_open = false; return_to_main_menu(); return; }
        sbyte state = *(sbyte*)(dialog + 0x45);            // 0 open, > 0 answered, < 0 cancelled
        if (state == 0) return;
        short choice = *(short*)(dialog + 0x48);
        log?.Invoke($"Quit dialog: state {state}, choice {choice} after {_quit_dialog_frames} frames");
        _quit_dialog_open = false;
        new FhCallHandle<d_void>(new FhCallLocation(0x4E2DE0, 0)).fnptr!();   // FUN_008e2de0: close the dialog
        if (state > 0 && choice == 0) {
            nint hwnd = FhUtil.get_at<nint>(GAME_WINDOW);
            if (hwnd != 0) PostMessageW(hwnd, WM_CLOSE, 0, 0);   // the game's own shutdown path (saves GameSetting.ini)
        }
        else return_to_main_menu();
    }

    /// <summary>Main menu ctrl (FUN_008e0350): frozen while the quit dialog is pending or open, so the dialog alone
    /// takes input. The menu is still drawn.</summary>
    private static void h_main_ctrl(nint menu) {
        if (_quit_dialog_open || _quit_dialog_delay >= 0) return;
        _n_main_ctrl ??= new FhCallHandle<d_menu_ctrl>(new FhCallLocation(0x4E0350, 0)).chain_from(_h_main_ctrl!).fnptr;
        _n_main_ctrl!(menu);
    }

    /// <summary>What a submenu does when it closes: deactivate and re-open the main menu (rebuilds it, ends its wait).</summary>
    private static void return_to_main_menu() {
        new FhCallHandle<d_menu_deactivate>(new FhCallLocation(0x4AAD70, 0)).fnptr!(MAIN_MENU_ID);
        new FhCallHandle<d_menu_open>(new FhCallLocation(0x4AA100, 0)).fnptr!(MAIN_MENU_ID, 0);
    }
}
