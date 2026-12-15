// face.h: the face of our models (plan section 5.2, "Faces", milestone A6).
//
// The game animates eyes by texture, not bones: a character's face is drawn by a phyrechrlitshader variant with up to
// six "anim" layers, each a small texture (Tidus: c001_anim_n0..n22, 128x64, eye and brow states) laid over a rectangle
// of the atlas and blended in by a weight (docs/re/ffx-exe.md, "Faces"). Its mouth is two joints under the head, which
// our skin follows already.
//
// So our face mirrors the game's: at the game's face draw, ffxo_render.cpp copies the layers it binds (rectangles,
// weights, textures) and our shader lays them over our face the same way. Each texture is told apart by a hash of its
// pixels, matched against the frames the .fxm lists (tools/render/fxm.py, "face"), so we know what the eyes are doing
// (open, half, closed). Over that, a blink of our own when the game has not blinked for a while.
//
// No Direct3D here: ffxo_render.cpp and the offline test (tests/face_test.cpp) both include it.
#pragma once

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <random>
#include <string>
#include <vector>

namespace face {

const int LAYERS = 6;   // the game's anim layers (AnimSampler .. AnimSampler6)

// What an eye frame shows.
enum Kind { OTHER = 0, OPEN = 1, HALF = 2, CLOSED = 3 };
inline const char* const KIND_NAMES[4] = { "other", "open", "half", "closed" };

struct Frame { char name[16]; uint32_t hash; int texture; int kind; };

// The face block of an .fxm file (FXM4, after the chains):
//   u32 frame count (0 = no face), i32 face segment, 4 floats eye rectangle (u0, v0, u1, v1 on the base texture),
//   i32 open, half and closed frame (-1 none), then per frame: name (16 bytes), u32 hash, i32 texture index.
struct Face {
    int segment = -1;
    float eye_rect[4] = {};
    int open = -1, half = -1, closed = -1;
    std::vector<Frame> frames;
    bool any() const { return segment >= 0 && !frames.empty(); }
};

const size_t HEAD_BYTES = 4 + 4 + 16 + 12, FRAME_BYTES = 16 + 4 + 4;

// Reads the block at d (n bytes left): the bytes it takes, or 0 if it is cut short or wrong.
inline size_t parse(Face& f, const unsigned char* d, size_t n, std::string& err) {
    f = Face();
    if (n < HEAD_BYTES) { err = "file too short for its face"; return 0; }
    uint32_t count; memcpy(&count, d, 4);
    if (count > 256) { err = "too many face frames"; return 0; }
    if (n < HEAD_BYTES + count * FRAME_BYTES) { err = "file too short for its face frames"; return 0; }
    memcpy(&f.segment, d + 4, 4);
    memcpy(f.eye_rect, d + 8, 16);
    memcpy(&f.open, d + 24, 4); memcpy(&f.half, d + 28, 4); memcpy(&f.closed, d + 32, 4);
    for (uint32_t i = 0; i < count; i++) {
        const unsigned char* p = d + HEAD_BYTES + i * FRAME_BYTES;
        Frame fr = {};
        memcpy(fr.name, p, 16); fr.name[15] = 0;
        memcpy(&fr.hash, p + 16, 4); memcpy(&fr.texture, p + 20, 4);
        fr.kind = (int)i == f.open ? OPEN : (int)i == f.half ? HALF : (int)i == f.closed ? CLOSED : OTHER;
        f.frames.push_back(fr);
    }
    if (count == 0) f.segment = -1;
    for (int k : { f.open, f.half, f.closed })
        if (k < -1 || k >= (int)count) { err = "a face frame index is out of range"; return 0; }
    return HEAD_BYTES + count * FRAME_BYTES;
}

// FNV-1a, 32 bits: how fxm.py and the runtime tell the game's frame textures apart (over the largest level's bytes).
inline uint32_t fnv1a(const unsigned char* p, size_t n, uint32_t h = 2166136261u) {
    for (size_t i = 0; i < n; i++) { h ^= p[i]; h *= 16777619u; }
    return h;
}

inline int frame_of(const Face& f, uint32_t hash) {
    for (size_t i = 0; i < f.frames.size(); i++)
        if (f.frames[i].hash == hash) return (int)i;
    return -1;
}

// Where the game's anim block sits in a phyrechrlitshader pixel shader's $Globals of this size (bytes), or -1 if no
// variant of that size has one. From every variant in phyrechrlitshader.fx: per layer k (0-5) AnimTranslate at
// +16k and AnimScale at +16k+8 (float2 each), AlphaThreshold at +96, layer weights at +100+4k.
inline int anim_block(unsigned size) {
    switch (size) {
    case 7040: return 6568;
    case 2192: case 7104: case 7120: case 7136: case 7152: case 7168: case 7184: case 7200: case 7216: case 7248:
    case 7280: case 7312: return (int)size - 464;
    default: return -1;
    }
}

// One layer as the game's shader uses it: uv' = (uv - translate) / scale, drawn where uv' is inside (0.001, 0.999).
struct Layer { float translate[2], scale[2], weight; int frame; };   // frame: index in Face::frames, -1 not ours

// Reads the six layers from the anim block of a copy of the game's constants.
inline void read_layers(const unsigned char* cb, unsigned size, Layer out[LAYERS]) {
    int a = anim_block(size);
    for (int k = 0; k < LAYERS; k++) {
        Layer& l = out[k];
        l = Layer{ {0, 0}, {0, 0}, 0, -1 };
        if (a < 0) continue;
        memcpy(l.translate, cb + a + 16 * k, 8);
        memcpy(l.scale, cb + a + 16 * k + 8, 8);
        memcpy(&l.weight, cb + a + 100 + 4 * k, 4);
    }
}

// What the game's eyes show: the kind of the heaviest layer that is one of our frames (OTHER if none is), and which.
inline int game_eyes(const Face& f, const Layer layers[LAYERS], int* which = nullptr) {
    int best = -1; float w = 0.5f;
    for (int k = 0; k < LAYERS; k++)
        if (layers[k].frame >= 0 && layers[k].frame < (int)f.frames.size() && layers[k].weight >= w) { best = k; w = layers[k].weight; }
    if (which) *which = best;
    return best < 0 ? OTHER : f.frames[(size_t)layers[best].frame].kind;
}

// Settings (ffxo_render_face_set).
struct Settings {
    bool mirror = true;           // lay the game's anim layers over our face
    int blink = 1;                // 0 only the game's blinks, 1 ours when the game has not blinked for a while, 2 ours always
    float interval_min = 6.0f, interval_max = 10.0f;  // seconds without a blink before ours (the game blinks about every 3.7 s in the field)
    float duration = 0.2f;        // seconds, half - closed - half
};
inline Settings g_settings;

// Our blink: when to start one, and which frame it shows now.
struct Blink {
    std::mt19937 rng{ 1234567u };
    double next = -1, start = -1, game_closed_at = -1e9;
    unsigned long long ours = 0, games = 0;
    bool game_was_closed = false;

    double interval() {
        const Settings& S = g_settings;
        float lo = S.interval_min, hi = S.interval_max > lo ? S.interval_max : lo;
        return lo + (hi - lo) * std::uniform_real_distribution<float>(0, 1)(rng);
    }
    void reset() { next = start = -1; game_was_closed = false; }

    // Called once a frame with the time (s) and what the game's eyes show. Returns the kind of frame our blink lays
    // over the eyes now (HALF or CLOSED), or OTHER for none.
    int update(double now, int game_kind) {
        const Settings& S = g_settings;
        bool closed = game_kind == CLOSED || game_kind == HALF;
        if (closed && !game_was_closed) { games++; game_closed_at = now; }
        game_was_closed = closed;
        if (S.blink == 0) { start = -1; return OTHER; }
        if (next < 0) next = now + interval();
        // the game is blinking (or has its eyes shut): ours stops, and waits a full interval from then
        if (S.blink == 1 && closed) { start = -1; next = now + interval(); return OTHER; }
        if (start < 0 && now >= next) { start = now; ours++; }
        if (start < 0) return OTHER;
        double t = (now - start) / (S.duration > 0.02f ? S.duration : 0.02f);
        if (t >= 1 || t < 0) { start = -1; next = now + interval(); return OTHER; }
        return t < 0.25 || t >= 0.75 ? HALF : CLOSED;
    }
};

}  // namespace face
