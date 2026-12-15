// physics.h: hair and cloth chains for our models (plan section 5.2, "Hair and cloth physics", milestone A5).
//
// An .fxm model (tools/render/fxm.py, chains from tools/render/chains.py) may carry chains of joints after the game's
// skeleton: each hangs from a game joint (its anchor) and swings. Every frame simulate() takes the game's joint world
// matrices, steps the chains at a fixed rate (position-based dynamics: Verlet integration, a pull back towards where
// the animation alone would put each joint, gravity, wind, segment lengths, a swing limit, and collision capsules on
// the body), and writes the world matrices of the chain joints, so the skin follows them.
//
// No Direct3D here: ffxo_render.cpp and the offline test (tests/physics_test.cpp) both include it.
//
// Matrices are row-vector form (p' = p * M, rows 0-2 the axes, row 3 the translation), in game space (game units,
// Y down: gravity is +Y).
#pragma once

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

namespace phys {

struct V3 { float x, y, z; };
inline V3 operator+(V3 a, V3 b) { return { a.x + b.x, a.y + b.y, a.z + b.z }; }
inline V3 operator-(V3 a, V3 b) { return { a.x - b.x, a.y - b.y, a.z - b.z }; }
inline V3 operator*(V3 a, float s) { return { a.x * s, a.y * s, a.z * s }; }
inline float dot(V3 a, V3 b) { return a.x * b.x + a.y * b.y + a.z * b.z; }
inline V3 cross(V3 a, V3 b) { return { a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x }; }
inline float length(V3 a) { return std::sqrt(dot(a, a)); }
inline V3 lerp(V3 a, V3 b, float t) { return a + (b - a) * t; }
inline bool finite(V3 a) { return std::isfinite(a.x) && std::isfinite(a.y) && std::isfinite(a.z); }

struct M4 { float m[16]; };
inline M4 mul(const M4& a, const M4& b) {   // p * a * b
    M4 r;
    for (int i = 0; i < 4; i++)
        for (int k = 0; k < 4; k++)
            r.m[i * 4 + k] = a.m[i * 4] * b.m[k] + a.m[i * 4 + 1] * b.m[4 + k] + a.m[i * 4 + 2] * b.m[8 + k] + a.m[i * 4 + 3] * b.m[12 + k];
    return r;
}
inline V3 row(const M4& a, int i) { return { a.m[i * 4], a.m[i * 4 + 1], a.m[i * 4 + 2] }; }
inline void set_row(M4& a, int i, V3 v) { a.m[i * 4] = v.x; a.m[i * 4 + 1] = v.y; a.m[i * 4 + 2] = v.z; }
inline V3 trans(const M4& a) { return row(a, 3); }
inline V3 vec(V3 v, const M4& a) { return row(a, 0) * v.x + row(a, 1) * v.y + row(a, 2) * v.z; }
inline V3 point(V3 p, const M4& a) { return vec(p, a) + trans(a); }

inline bool inverse(const M4& a, M4& out) {
    const float* m = a.m;
    float inv[16];
    inv[0] = m[5] * m[10] * m[15] - m[5] * m[11] * m[14] - m[9] * m[6] * m[15] + m[9] * m[7] * m[14] + m[13] * m[6] * m[11] - m[13] * m[7] * m[10];
    inv[4] = -m[4] * m[10] * m[15] + m[4] * m[11] * m[14] + m[8] * m[6] * m[15] - m[8] * m[7] * m[14] - m[12] * m[6] * m[11] + m[12] * m[7] * m[10];
    inv[8] = m[4] * m[9] * m[15] - m[4] * m[11] * m[13] - m[8] * m[5] * m[15] + m[8] * m[7] * m[13] + m[12] * m[5] * m[11] - m[12] * m[7] * m[9];
    inv[12] = -m[4] * m[9] * m[14] + m[4] * m[10] * m[13] + m[8] * m[5] * m[14] - m[8] * m[6] * m[13] - m[12] * m[5] * m[10] + m[12] * m[6] * m[9];
    inv[1] = -m[1] * m[10] * m[15] + m[1] * m[11] * m[14] + m[9] * m[2] * m[15] - m[9] * m[3] * m[14] - m[13] * m[2] * m[11] + m[13] * m[3] * m[10];
    inv[5] = m[0] * m[10] * m[15] - m[0] * m[11] * m[14] - m[8] * m[2] * m[15] + m[8] * m[3] * m[14] + m[12] * m[2] * m[11] - m[12] * m[3] * m[10];
    inv[9] = -m[0] * m[9] * m[15] + m[0] * m[11] * m[13] + m[8] * m[1] * m[15] - m[8] * m[3] * m[13] - m[12] * m[1] * m[11] + m[12] * m[3] * m[9];
    inv[13] = m[0] * m[9] * m[14] - m[0] * m[10] * m[13] - m[8] * m[1] * m[14] + m[8] * m[2] * m[13] + m[12] * m[1] * m[10] - m[12] * m[2] * m[9];
    inv[2] = m[1] * m[6] * m[15] - m[1] * m[7] * m[14] - m[5] * m[2] * m[15] + m[5] * m[3] * m[14] + m[13] * m[2] * m[7] - m[13] * m[3] * m[6];
    inv[6] = -m[0] * m[6] * m[15] + m[0] * m[7] * m[14] + m[4] * m[2] * m[15] - m[4] * m[3] * m[14] - m[12] * m[2] * m[7] + m[12] * m[3] * m[6];
    inv[10] = m[0] * m[5] * m[15] - m[0] * m[7] * m[13] - m[4] * m[1] * m[15] + m[4] * m[3] * m[13] + m[12] * m[1] * m[7] - m[12] * m[3] * m[5];
    inv[14] = -m[0] * m[5] * m[14] + m[0] * m[6] * m[13] + m[4] * m[1] * m[14] - m[4] * m[2] * m[13] - m[12] * m[1] * m[6] + m[12] * m[2] * m[5];
    inv[3] = -m[1] * m[6] * m[11] + m[1] * m[7] * m[10] + m[5] * m[2] * m[11] - m[5] * m[3] * m[10] - m[9] * m[2] * m[7] + m[9] * m[3] * m[6];
    inv[7] = m[0] * m[6] * m[11] - m[0] * m[7] * m[10] - m[4] * m[2] * m[11] + m[4] * m[3] * m[10] + m[8] * m[2] * m[7] - m[8] * m[3] * m[6];
    inv[11] = -m[0] * m[5] * m[11] + m[0] * m[7] * m[9] + m[4] * m[1] * m[11] - m[4] * m[3] * m[9] - m[8] * m[1] * m[7] + m[8] * m[3] * m[5];
    inv[15] = m[0] * m[5] * m[10] - m[0] * m[6] * m[9] - m[4] * m[1] * m[10] + m[4] * m[2] * m[9] + m[8] * m[1] * m[6] - m[8] * m[2] * m[5];
    float det = m[0] * inv[0] + m[1] * inv[4] + m[2] * inv[8] + m[3] * inv[12];
    if (std::fabs(det) < 1e-20f) return false;
    for (int i = 0; i < 16; i++) out.m[i] = inv[i] / det;
    return true;
}

// v turned about the unit axis k by the angle with cosine c and sine s
inline V3 turn(V3 v, V3 k, float c, float s) { return v * c + cross(k, v) * s + k * (dot(k, v) * (1 - c)); }

// The settings of a chain, per 1/60 s step (tools/render/chains.py documents them).
enum Param { STIFFNESS, DAMPING, GRAVITY, FOLLOW, RADIUS, LIMIT, WIND, PARAMS };
inline const char* const PARAM_NAMES[PARAMS] = { "stiffness", "damping", "gravity", "follow", "radius", "limit", "wind" };

struct Chain { int first, count, anchor, group; uint32_t mask; float p[PARAMS]; };
struct Collider { int joint; float radius; V3 a, b; };   // a, b in the joint's bind-local space

// For every model: settings that apply to all chains.
struct Settings {
    bool enabled = true;
    bool debug = false;          // draw the chains' joints and the colliders (ffxo_render.cpp)
    V3 wind = { 0, 0, 0 };       // game units/s^2
    float gust = 0.5f;           // how much the wind varies (0 = steady)
    float hz = 60;               // steps a second
    float teleport = 8;          // a chain's anchor moving further than this in one frame starts it again
    float cut_distance = 8;      // a camera move further than this in one frame is a cut
    float cut_degrees = 30;      // and so is a turn of more than this
};
inline Settings g_settings;

struct Rig {
    // from the .fxm
    int joints = 0, game_joints = 0;
    std::vector<int> parent;
    std::vector<M4> bind_local;          // joint's bind world x inverse(its parent's bind world)
    std::vector<float> rest;             // per joint: bind distance to its parent
    std::vector<std::string> groups;
    std::vector<Chain> chains;
    std::vector<Collider> colliders;
    // state, per joint (only ours are used)
    std::vector<V3> x, xp, tp;           // position, position a step ago, animated position at the last step
    bool valid = false;
    double last_time = 0, acc = 0, sim_time = 0;
    V3 last_eye{}, last_fwd{};
    bool have_camera = false;
    bool reset_asked = false;
    std::vector<float> last_world;       // the matrices of the last frame (debug drawing)
    // diagnostics
    unsigned long long frames = 0, steps = 0, resets = 0, contacts = 0, limited = 0;
    std::string last_reset = "none";
    float worst_stretch = 0;
};

// The .fxm version this reads (tools/render/fxm.py): FXM3 added the chains (A5), FXM4 the face (A6).
constexpr char FXM_MAGIC[5] = "FXM4";
constexpr uint32_t FXM_VERSION = 4;

// Reads the chains of an .fxm file (d: the whole file). False with `err` set if it is not one or is cut short.
inline bool parse(Rig& r, const unsigned char* d, size_t n, std::string& err) {
    struct Header { char magic[4]; uint32_t version, joints, vertices, indices, submeshes, textures, game_joints; };
    const size_t JOINT = 32 + 4 + 64, SUBMESH = 48, CHAIN = 64, COLLIDER = 32, GROUP_NAME = 32;
    Header h;
    if (n < sizeof h) { err = "file too short"; return false; }
    memcpy(&h, d, sizeof h);
    if (memcmp(h.magic, FXM_MAGIC, 4) != 0 || h.version != FXM_VERSION) { err = "not an FXM4 file (tools/render/fxm.py build)"; return false; }
    if (h.game_joints == 0 || h.game_joints > h.joints) { err = "bad game joint count"; return false; }
    size_t at = sizeof h;
    if (at + h.joints * JOINT > n) { err = "file too short for its joints"; return false; }
    r = Rig();
    r.joints = (int)h.joints;
    r.game_joints = (int)h.game_joints;
    std::vector<M4> bind(h.joints);
    r.parent.resize(h.joints);
    r.bind_local.resize(h.joints);
    r.rest.assign(h.joints, 0);
    for (uint32_t j = 0; j < h.joints; j++) {
        int32_t p; M4 ibm;
        memcpy(&p, d + at + 32, 4);
        memcpy(ibm.m, d + at + 36, 64);
        at += JOINT;
        if (p < -1 || p >= (int)j) { err = "a parent is not before its joint"; return false; }
        r.parent[j] = p;
        if (!inverse(ibm, bind[j])) { err = "a bind matrix does not invert"; return false; }
    }
    for (uint32_t j = 0; j < h.joints; j++) {
        int p = r.parent[j];
        M4 pi;
        if (p >= 0 && inverse(bind[(size_t)p], pi)) {
            r.bind_local[j] = mul(bind[j], pi);
            r.rest[j] = length(trans(bind[j]) - trans(bind[(size_t)p]));
        } else {
            r.bind_local[j] = bind[j];
        }
    }
    at += (size_t)h.submeshes * SUBMESH;
    if (at + 16 > n) { err = "file too short for its physics"; return false; }
    uint32_t ph[4];
    memcpy(ph, d + at, 16);
    at += 16;
    if (at + ph[0] * GROUP_NAME + ph[1] * CHAIN + ph[2] * COLLIDER > n || ph[2] > 32) { err = "physics block cut short"; return false; }
    for (uint32_t i = 0; i < ph[0]; i++) {
        char name[GROUP_NAME + 1] = {};
        memcpy(name, d + at, GROUP_NAME);
        r.groups.push_back(name);
        at += GROUP_NAME;
    }
    for (uint32_t i = 0; i < ph[1]; i++) {
        uint32_t u[5]; float p[PARAMS];
        memcpy(u, d + at, 20);
        memcpy(p, d + at + 20, sizeof p);
        at += CHAIN;
        Chain c = { (int)u[0], (int)u[1], (int)u[2], (int)u[3], u[4], {} };
        memcpy(c.p, p, sizeof p);
        if (c.first < r.game_joints || c.count < 2 || c.first + c.count > r.joints || c.anchor < 0 || c.anchor >= r.game_joints
            || r.parent[(size_t)c.first] != c.anchor || c.group >= (int)r.groups.size()) { err = "a chain does not fit the skeleton"; return false; }
        for (int k = 1; k < c.count; k++)
            if (r.parent[(size_t)(c.first + k)] != c.first + k - 1) { err = "a chain's joints are not in a line"; return false; }
        r.chains.push_back(c);
    }
    for (uint32_t i = 0; i < ph[2]; i++) {
        Collider c;
        memcpy(&c.joint, d + at, 4);
        memcpy(&c.radius, d + at + 4, 4);
        memcpy(&c.a, d + at + 8, 12);
        memcpy(&c.b, d + at + 20, 12);
        at += COLLIDER;
        if (c.joint < 0 || c.joint >= r.joints) { err = "a collider is on a joint that is not there"; return false; }
        r.colliders.push_back(c);
    }
    r.x.assign(h.joints, V3{});
    r.xp = r.x;
    r.tp = r.x;
    return true;
}

// Size of the physics block that starts at d (n bytes left), or 0 if it does not fit.
inline size_t block_size(const unsigned char* d, size_t n) {
    if (n < 16) return 0;
    uint32_t ph[4];
    memcpy(ph, d, 16);
    size_t s = 16 + (size_t)ph[0] * 32 + (size_t)ph[1] * 64 + (size_t)ph[2] * 32;
    return s <= n ? s : 0;
}

inline M4& at(float* world, int j) { return *reinterpret_cast<M4*>(world + 16 * j); }

// One frame: `world` holds the game's joint world matrices (16 floats each) for the first game_joints joints, and room
// for all `joints`; the chain joints' matrices are written. `now` in seconds. `clip` (16 floats, world to clip) and
// `eye` (3) are the game's camera, to start the chains again at a camera cut; either may be null. Returns the number
// of chain joints posed.
inline int simulate(Rig& r, float* world, double now, const float* clip, const float* eye) {
    const Settings& S = g_settings;
    r.frames++;
    // where the animation alone puts each chain joint: rigid on its anchor
    for (const Chain& c : r.chains)
        for (int k = 0; k < c.count; k++) {
            int j = c.first + k;
            at(world, j) = mul(r.bind_local[(size_t)j], at(world, r.parent[(size_t)j]));
        }
    int posed = 0;
    for (const Chain& c : r.chains) posed += c.count;
    if (!S.enabled || r.chains.empty()) {
        r.valid = false;
        r.last_world.assign(world, world + 16 * r.joints);
        return posed;
    }
    std::vector<V3> T((size_t)r.joints);
    for (const Chain& c : r.chains)
        for (int k = 0; k < c.count; k++) T[(size_t)(c.first + k)] = trans(at(world, c.first + k));

    // start again? (first frame, a pause, a teleport, a camera cut, asked)
    const char* why = nullptr;
    double dt = now - r.last_time;
    if (!r.valid) why = "start";
    else if (r.reset_asked) why = "asked";
    else if (dt > 0.25 || dt < 0) why = "pause";
    if (!why)
        for (const Chain& c : r.chains)
            if (length(T[(size_t)c.first] - r.tp[(size_t)c.first]) > S.teleport) { why = "teleport"; break; }
    if (clip && eye) {
        V3 e = { eye[0], eye[1], eye[2] };
        V3 f = { clip[3], clip[7], clip[11] };   // the w column: depth grows along it
        float fl = length(f);
        if (fl > 1e-6f) {
            f = f * (1 / fl);
            if (!why && r.have_camera && (length(e - r.last_eye) > S.cut_distance || dot(f, r.last_fwd) < std::cos(S.cut_degrees * 0.0174533f)))
                why = "camera cut";
            r.last_eye = e; r.last_fwd = f; r.have_camera = true;
        }
    }
    r.last_time = now;
    if (why) {
        for (const Chain& c : r.chains)
            for (int k = 0; k < c.count; k++) {
                size_t j = (size_t)(c.first + k);
                r.x[j] = r.xp[j] = r.tp[j] = T[j];
            }
        r.valid = true;
        r.reset_asked = false;
        r.acc = 0;
        r.resets++;
        r.last_reset = why;
    } else {
        r.acc += dt;
        int n = (int)(r.acc * S.hz);
        if (n > 8) { n = 8; r.acc = 0; }
        else r.acc -= n / (double)S.hz;
        const float h = 1 / S.hz;
        for (int s = 0; s < n; s++) {
            float a0 = s / (float)n, a1 = (s + 1) / (float)n;
            r.sim_time += h;
            float t = (float)r.sim_time;
            for (size_t ci = 0; ci < r.chains.size(); ci++) {
                const Chain& c = r.chains[ci];
                const float* p = c.p;
                size_t j0 = (size_t)c.first;
                V3 root0 = lerp(r.tp[j0], T[j0], a0), root1 = lerp(r.tp[j0], T[j0], a1);
                V3 carry = (root1 - root0) * p[FOLLOW];
                r.x[j0] = r.xp[j0] = root1;
                float g = 1 + S.gust * std::sin(2.1f * t + 1.3f * ci) * std::sin(0.7f * t + 0.4f * ci);
                V3 acc = V3{ 0, 98.0f * p[GRAVITY], 0 } + S.wind * (p[WIND] * g);
                for (int k = 1; k < c.count; k++) {
                    size_t j = j0 + (size_t)k;
                    V3 v = (r.x[j] - r.xp[j]) * (1 - p[DAMPING]);
                    r.xp[j] = r.x[j] + carry;
                    V3 nx = r.x[j] + v + acc * (h * h) + carry;
                    nx = nx + (lerp(r.tp[j], T[j], a1) - nx) * p[STIFFNESS];
                    r.x[j] = nx;
                }
                for (int it = 0; it < 2; it++)
                    for (int k = 1; k < c.count; k++) {
                        size_t j = j0 + (size_t)k;
                        V3 xk = r.x[j];
                        // stay out of the colliders
                        for (size_t li = 0; li < r.colliders.size(); li++) {
                            if (!(c.mask >> li & 1)) continue;
                            const Collider& col = r.colliders[li];
                            const M4& W = at(world, col.joint);
                            V3 a = point(col.a, W), b = point(col.b, W), ab = b - a;
                            float L = dot(ab, ab);
                            float u = L < 1e-12f ? 0 : std::fmin(std::fmax(dot(xk - a, ab) / L, 0.f), 1.f);
                            V3 q = a + ab * u, d = xk - q;
                            float dist = length(d), R = col.radius + p[RADIUS];
                            if (dist < R && dist > 1e-6f) { xk = q + d * (R / dist); r.contacts++; }
                        }
                        // no further than the limit from the animated direction
                        V3 up = r.x[j - 1];
                        V3 d = xk - up, want = lerp(r.tp[j], T[j], a1) - lerp(r.tp[j - 1], T[j - 1], a1);
                        float dl = length(d), wl = length(want);
                        if (dl > 1e-6f && wl > 1e-6f) {
                            V3 dn = d * (1 / dl), wn = want * (1 / wl);
                            float cl = std::cos(p[LIMIT] * 0.0174533f), c0 = dot(dn, wn);
                            if (c0 < cl) {
                                V3 side = dn - wn * c0;
                                float sl = length(side);
                                if (sl > 1e-6f) {
                                    dn = wn * cl + side * (std::sqrt(std::fmax(1 - cl * cl, 0.f)) / sl);
                                    r.limited++;
                                }
                            }
                            // and at its length from the joint above
                            xk = up + dn * r.rest[j];
                        }
                        r.x[j] = xk;
                    }
            }
            r.steps++;
        }
        if (n > 0)
            for (const Chain& c : r.chains)
                for (int k = 0; k < c.count; k++) r.tp[(size_t)(c.first + k)] = T[(size_t)(c.first + k)];
    }

    // pose the chain joints: each turned so that its child lands where the simulation put it
    float worst = 0;
    bool bad = false;
    for (const Chain& c : r.chains)
        for (int k = 0; k < c.count; k++) {
            int j = c.first + k;
            M4 F = mul(r.bind_local[(size_t)j], at(world, r.parent[(size_t)j]));
            if (k + 1 < c.count) {
                V3 rv = vec(trans(r.bind_local[(size_t)j + 1]), F);
                V3 want = r.x[(size_t)j + 1] - trans(F);
                float rl = length(rv), wl = length(want);
                if (!finite(want)) bad = true;
                else if (rl > 1e-6f && wl > 1e-6f) {
                    V3 rn = rv * (1 / rl), wn = want * (1 / wl);
                    V3 axis = cross(rn, wn);
                    float s = length(axis), co = dot(rn, wn);
                    if (s > 1e-7f) {
                        axis = axis * (1 / s);
                        for (int i = 0; i < 3; i++) set_row(F, i, turn(row(F, i), axis, co, s));
                    }
                    worst = std::fmax(worst, std::fabs(wl - rl) / rl);
                }
            }
            at(world, j) = F;
        }
    r.worst_stretch = worst;
    if (bad) {   // something went wrong (no finite position): pose rigidly and start again next frame
        for (const Chain& c : r.chains)
            for (int k = 0; k < c.count; k++)
                at(world, c.first + k) = mul(r.bind_local[(size_t)(c.first + k)], at(world, r.parent[(size_t)(c.first + k)]));
        r.valid = false;
    }
    r.last_world.assign(world, world + 16 * r.joints);
    return posed;
}

// Sets a chain setting for one group (or all, for "" or "all"). Returns how many chains changed, -1 for an unknown name.
inline int set_param(Rig& r, const char* group, const char* name, float value) {
    int p = -1;
    for (int i = 0; i < PARAMS; i++) if (strcmp(name, PARAM_NAMES[i]) == 0) p = i;
    if (p < 0) return -1;
    int n = 0;
    for (Chain& c : r.chains)
        if (!group[0] || strcmp(group, "all") == 0 || r.groups[(size_t)c.group] == group) { c.p[p] = value; n++; }
    return n;
}

// "hair: 10 chains, stiffness 0.18, ...; hood: ..." (each group's settings as its first chain has them)
inline std::string describe(const Rig& r) {
    std::string s;
    for (size_t g = 0; g < r.groups.size(); g++) {
        int n = 0;
        const Chain* first = nullptr;
        for (const Chain& c : r.chains) if (c.group == (int)g) { n++; if (!first) first = &c; }
        if (!first) continue;
        char t[256];
        snprintf(t, sizeof t, "%s%s: %d chains of %d, stiffness %.3g, damping %.3g, gravity %.3g, follow %.3g, radius %.3g, limit %.3g, wind %.3g",
                 s.empty() ? "" : "; ", r.groups[g].c_str(), n, first->count, first->p[STIFFNESS], first->p[DAMPING],
                 first->p[GRAVITY], first->p[FOLLOW], first->p[RADIUS], first->p[LIMIT], first->p[WIND]);
        s += t;
    }
    return s;
}

}  // namespace phys
