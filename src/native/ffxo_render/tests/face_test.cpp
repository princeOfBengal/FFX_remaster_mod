// Offline checks of face.h (plan A6): the anim block layout, reading layers, what the eyes show, our blink, and with a
// model (content/models/render/build/tidus.fxm) its face block and frame hashes.
//
//   face_test [model.fxm]
// Exit code 0 when every check passes. Built and run by scripts/test-render.ps1.
#include "../face.h"
#include "../physics.h"

#include <cmath>
#include <cstdio>
#include <vector>

static int g_failed = 0;
static void check(bool ok, const char* what) {
    printf("%s %s\n", ok ? "ok  " : "FAIL", what);
    if (!ok) g_failed++;
}

static std::vector<unsigned char> read_file(const char* path) {
    std::vector<unsigned char> d;
    FILE* f = nullptr;
    if (fopen_s(&f, path, "rb") != 0 || !f) return d;
    fseek(f, 0, SEEK_END); long n = ftell(f); fseek(f, 0, SEEK_SET);
    d.resize((size_t)n);
    if (fread(d.data(), 1, (size_t)n, f) != (size_t)n) d.clear();
    fclose(f);
    return d;
}

static void layout() {
    check(face::anim_block(7136) == 6672 && face::anim_block(7040) == 6568 && face::anim_block(2192) == 1728,
          "anim block: 7136 -> 6672, 7040 -> 6568, 2192 -> 1728 (from the shader reflection)");
    check(face::anim_block(7072) < 0 && face::anim_block(6992) < 0, "anim block: none in the plain layouts (7072, 6992)");
    // a made-up copy of the constants: layer 2 at (0.35, 0.68) size (0.09, 0.06), weight 0.75
    std::vector<unsigned char> cb(7136, 0);
    int a = face::anim_block(7136);
    float t[2] = { 0.35f, 0.68f }, s[2] = { 0.09f, 0.06f }, w = 0.75f;
    memcpy(&cb[(size_t)a + 16], t, 8); memcpy(&cb[(size_t)a + 24], s, 8); memcpy(&cb[(size_t)a + 104], &w, 4);
    face::Layer L[face::LAYERS];
    face::read_layers(cb.data(), 7136, L);
    check(L[1].translate[0] == 0.35f && L[1].scale[1] == 0.06f && L[1].weight == 0.75f && L[0].weight == 0 && L[1].frame == -1,
          "read_layers: layer 2's rectangle and weight, the others off");
}

static face::Face made_up_face() {
    face::Face f;
    f.segment = 9; f.open = 0; f.half = 1; f.closed = 2;
    const char* names[4] = { "open", "half", "closed", "frown" };
    for (int i = 0; i < 4; i++) {
        face::Frame fr = {};
        snprintf(fr.name, sizeof fr.name, "%s", names[i]);
        fr.hash = 100u + (uint32_t)i; fr.texture = i;
        fr.kind = i == 0 ? face::OPEN : i == 1 ? face::HALF : i == 2 ? face::CLOSED : face::OTHER;
        f.frames.push_back(fr);
    }
    return f;
}

static void eyes() {
    face::Face f = made_up_face();
    face::Layer L[face::LAYERS] = {};
    for (auto& l : L) l.frame = -1;
    check(face::game_eyes(f, L) == face::OTHER, "eyes: no layer of ours, nothing known");
    L[0].frame = 0; L[0].weight = 1;
    check(face::game_eyes(f, L) == face::OPEN, "eyes: an open frame at full weight");
    L[3].frame = 2; L[3].weight = 0.4f;
    check(face::game_eyes(f, L) == face::OPEN, "eyes: a closed frame at 0.4 under an open one at 1 stays open");
    L[3].weight = 1; L[0].weight = 0.3f;
    int which = -1;
    check(face::game_eyes(f, L, &which) == face::CLOSED && which == 3, "eyes: the heaviest layer wins (closed, layer 4)");
    check(face::frame_of(f, 102u) == 2 && face::frame_of(f, 7u) == -1, "frame_of: a hash finds its frame, an unknown one none");
}

// Steps a blink at 60 frames a second for `seconds`, the game's eyes closing for 0.15 s every `game_every` s (0 = never).
struct Run { int ours = 0, closed_frames = 0, half_frames = 0, overlaps = 0; double longest = 0; };
static Run run_blinks(int mode, double game_every, double seconds) {
    face::g_settings = face::Settings();
    face::g_settings.blink = mode;
    face::Blink b;
    Run r;
    int prev = face::OTHER;
    double start = -1;
    for (int i = 0; i < (int)(seconds * 60); i++) {
        double now = i / 60.0;
        bool game_closed = game_every > 0 && std::fmod(now, game_every) < 0.15;
        int k = b.update(now, game_closed ? face::CLOSED : face::OPEN);
        if (k != face::OTHER && prev == face::OTHER) { r.ours++; start = now; }
        if (k == face::OTHER && prev != face::OTHER && now - start > r.longest) r.longest = now - start;
        if (k == face::CLOSED) r.closed_frames++;
        if (k == face::HALF) r.half_frames++;
        if (k != face::OTHER && game_closed) r.overlaps++;
        prev = k;
    }
    return r;
}

static void blinks() {
    Run r = run_blinks(1, 0, 120);
    char t[200];
    snprintf(t, sizeof t, "blink auto, the game never blinks: %d blinks in 2 minutes (11-20 expected), longest %.2f s, %d closed and %d half frames",
             r.ours, r.longest, r.closed_frames, r.half_frames);
    check(r.ours >= 11 && r.ours <= 20 && r.longest <= 0.22 && r.closed_frames > 0 && r.half_frames > 0, t);
    r = run_blinks(1, 2.0, 120);
    snprintf(t, sizeof t, "blink auto, the game blinks every 2 s: ours %d, never at the same time (%d frames together)", r.ours, r.overlaps);
    check(r.ours == 0 && r.overlaps == 0, t);
    r = run_blinks(1, 9.0, 120);
    snprintf(t, sizeof t, "blink auto, the game blinks every 9 s: ours %d in between, %d frames together", r.ours, r.overlaps);
    check(r.ours > 5 && r.overlaps == 0, t);
    r = run_blinks(0, 0, 60);
    check(r.ours == 0, "blink game: none of ours");
    r = run_blinks(2, 2.0, 120);
    snprintf(t, sizeof t, "blink always: %d blinks in 2 minutes whatever the game does", r.ours);
    check(r.ours >= 11, t);
}

static void model(const char* path) {
    std::vector<unsigned char> d = read_file(path);
    if (d.empty()) { check(false, "model: file read"); return; }
    struct Header { char magic[4]; uint32_t version, joints, vertices, indices, submeshes, textures, game_joints; } h;
    memcpy(&h, d.data(), sizeof h);
    check(memcmp(h.magic, phys::FXM_MAGIC, 4) == 0 && h.version == phys::FXM_VERSION, "model: an FXM4 file");
    size_t at = sizeof h + h.joints * 100 + h.submeshes * 48;
    size_t ph = phys::block_size(d.data() + at, d.size() - at);
    check(ph > 0, "model: its physics block");
    at += ph;
    face::Face f;
    std::string err;
    size_t fb = face::parse(f, d.data() + at, d.size() - at, err);
    char t[200];
    snprintf(t, sizeof t, "model: face block (segment %d, %zu frames, open %d half %d closed %d) %s", f.segment, f.frames.size(),
             f.open, f.half, f.closed, err.c_str());
    check(fb > 0 && f.any() && f.open >= 0 && f.half >= 0 && f.closed >= 0, t);
    at += fb;
    // the textures follow: hash each frame's largest level row by row (as the runtime reads a mapped texture, whose rows
    // may be padded) and compare
    struct Tex { uint32_t format, width, height, levels, size, reserved; };
    std::vector<std::pair<size_t, Tex>> texs;
    for (uint32_t i = 0; i < h.textures; i++) {
        Tex x; memcpy(&x, d.data() + at, sizeof x);
        texs.push_back({ at + sizeof x, x });
        at += sizeof x + x.size + (4 - x.size % 4) % 4;
    }
    int matched = 0, kinds[4] = {};
    for (size_t i = 0; i < f.frames.size(); i++) {
        const face::Frame& fr = f.frames[i];
        const Tex& x = texs[(size_t)fr.texture].second;
        bool bc1 = x.format >= 70 && x.format <= 72;
        uint32_t row = ((x.width + 3) / 4) * (bc1 ? 8 : 16), rows = (x.height + 3) / 4;
        std::vector<unsigned char> padded((size_t)rows * (row + 64), 0xCD);
        for (uint32_t y = 0; y < rows; y++) memcpy(&padded[(size_t)y * (row + 64)], d.data() + texs[(size_t)fr.texture].first + (size_t)y * row, row);
        uint32_t hh = 2166136261u;
        for (uint32_t y = 0; y < rows; y++) hh = face::fnv1a(&padded[(size_t)y * (row + 64)], row, hh);
        int found = face::frame_of(f, hh);
        if (found >= 0 && f.frames[(size_t)found].hash == fr.hash) matched++;
        kinds[fr.kind]++;
    }
    snprintf(t, sizeof t, "model: every frame's hash found again from its texture read row by row (%d of %zu)", matched, f.frames.size());
    check(matched == (int)f.frames.size(), t);
    snprintf(t, sizeof t, "model: one open, one half and one closed frame (%d, %d, %d; %d others)", kinds[1], kinds[2], kinds[3], kinds[0]);
    check(kinds[1] == 1 && kinds[2] == 1 && kinds[3] == 1, t);
    check(f.eye_rect[0] > 0.3f && f.eye_rect[2] < 0.5f && f.eye_rect[1] > 0.6f && f.eye_rect[3] < 0.8f, "model: the eye rectangle is on the face");
}

int main(int argc, char** argv) {
    layout();
    eyes();
    blinks();
    if (argc > 1) model(argv[1]);
    printf(g_failed ? "%d FAILED\n" : "all passed\n", g_failed);
    return g_failed ? 1 : 0;
}
