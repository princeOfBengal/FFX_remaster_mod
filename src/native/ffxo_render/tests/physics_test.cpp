// Offline checks of the chain solver (physics.h), without the game: scripts/test-physics.ps1 builds and runs it.
//
//   physics_test [model.fxm]
//
// Synthetic chains: hanging under gravity, the swing limit, a collider, a teleport, a camera cut, and the result at
// 30 and 144 frames a second. With a model (content/models/render/build/tidus.fxm): its chains through a minute of
// made-up motion (walking, turning, the head shaking, uneven frame times), checking that nothing blows up, lengths
// hold, joints stay out of the colliders they collide with, and a model at rest with no gravity keeps its bind pose.
#include "../physics.h"

#include <cstdio>
#include <random>

using namespace phys;

static int g_failures;
#define CHECK(cond, ...) do { if (!(cond)) { g_failures++; printf("FAIL %s:%d: ", __FILE__, __LINE__); printf(__VA_ARGS__); printf("\n"); } } while (0)

static M4 identity() { M4 m = {}; m.m[0] = m.m[5] = m.m[10] = m.m[15] = 1; return m; }
static M4 translate(V3 t) { M4 m = identity(); set_row(m, 3, t); return m; }
static M4 rotate_y(float a) {
    M4 m = identity();
    m.m[0] = std::cos(a); m.m[2] = -std::sin(a); m.m[8] = std::sin(a); m.m[10] = std::cos(a);
    return m;
}

// A rig of game joint 0 (the anchor, at the origin) and one chain of `n` joints along +X, `step` apart.
static Rig line_rig(int n, float step, float p[PARAMS]) {
    Rig r;
    r.joints = 1 + n;
    r.game_joints = 1;
    r.parent.push_back(-1);
    r.bind_local.push_back(identity());
    r.rest.push_back(0);
    for (int k = 0; k < n; k++) {
        r.parent.push_back(k);   // joint k+1's parent: the anchor (0) for the first, then the one before
        r.bind_local.push_back(translate({ k == 0 ? 0.f : step, 0, 0 }));
        r.rest.push_back(k == 0 ? 0.f : step);
    }
    r.groups.push_back("test");
    Chain c = { 1, n, 0, 0, 0xFFFFFFFFu, {} };
    memcpy(c.p, p, sizeof c.p);
    r.chains.push_back(c);
    r.x.assign((size_t)r.joints, V3{});
    r.xp = r.x; r.tp = r.x;
    return r;
}

static void run(Rig& r, std::vector<float>& world, const M4& anchor, double& t, double seconds, double fps) {
    for (double end = t + seconds; t < end; t += 1 / fps) {
        at(world.data(), 0) = anchor;
        simulate(r, world.data(), t, nullptr, nullptr);
    }
}

static V3 pos(const std::vector<float>& w, int j) { return trans(*reinterpret_cast<const M4*>(w.data() + 16 * j)); }

static void synthetic() {
    g_settings = Settings();
    float p[PARAMS] = { 0, 0.05f, 1, 0, 0.1f, 180, 0 };   // free: no stiffness, no limit
    // hanging: a horizontal chain falls until it hangs straight down (+Y), lengths kept
    {
        Rig r = line_rig(4, 1, p);
        std::vector<float> w(16 * 5);
        double t = 0;
        run(r, w, identity(), t, 10, 60);
        V3 tip = pos(w, 4);
        CHECK(std::fabs(tip.x) < 0.05f && std::fabs(tip.y - 3) < 0.05f, "hanging tip at (%.3f, %.3f, %.3f), want (0, 3, 0)", tip.x, tip.y, tip.z);
        for (int k = 2; k <= 4; k++) {
            float l = length(pos(w, k) - pos(w, k - 1));
            CHECK(std::fabs(l - 1) < 1e-3f, "segment %d length %.4f", k, l);
        }
        // the skin follows: each joint's +X axis (the bind direction of its segment) now points down
        V3 ax = row(at(w.data(), 2), 0);
        CHECK(ax.y > 0.99f, "joint 2's axis (%.3f, %.3f, %.3f) should point down", ax.x, ax.y, ax.z);
        printf("hanging: tip (%.3f, %.3f, %.3f), %llu steps, %llu resets\n", tip.x, tip.y, tip.z, r.steps, r.resets);
    }
    // the limit: with 30 degrees, the first segment stops 30 degrees below horizontal
    {
        float q[PARAMS]; memcpy(q, p, sizeof q); q[LIMIT] = 30;
        Rig r = line_rig(2, 1, q);
        std::vector<float> w(16 * 3);
        double t = 0;
        run(r, w, identity(), t, 10, 60);
        V3 d = pos(w, 2) - pos(w, 1);
        float deg = std::atan2(d.y, d.x) * 57.29578f;
        CHECK(std::fabs(deg - 30) < 0.5f, "limited segment at %.2f degrees, want 30", deg);
        printf("limit: %.2f degrees below horizontal\n", deg);
    }
    // stiffness: with full stiffness, gravity barely moves it
    {
        float q[PARAMS]; memcpy(q, p, sizeof q); q[STIFFNESS] = 0.5f;
        Rig r = line_rig(3, 1, q);
        std::vector<float> w(16 * 4);
        double t = 0;
        run(r, w, identity(), t, 5, 60);
        V3 tip = pos(w, 3);
        CHECK(tip.y > 0 && tip.y < 0.2f && tip.x > 1.95f, "stiff tip at (%.3f, %.3f, %.3f)", tip.x, tip.y, tip.z);
        printf("stiff: tip sags to (%.3f, %.3f, %.3f)\n", tip.x, tip.y, tip.z);
    }
    // a collider under the chain: the hanging chain rests on it, outside its radius
    {
        Rig r = line_rig(4, 1, p);
        r.colliders.push_back({ 0, 1.0f, { 0.3f, 2.2f, 0 }, { 0.3f, 2.2f, 0 } });
        std::vector<float> w(16 * 5);
        double t = 0;
        run(r, w, identity(), t, 10, 60);
        float worst = 1e9f;
        for (int k = 2; k <= 4; k++) worst = std::fmin(worst, length(pos(w, k) - V3{ 0.3f, 2.2f, 0 }));
        CHECK(worst > 1.08f, "a joint is %.3f from the collider's centre (radius 1 + 0.1)", worst);
        printf("collider: nearest joint %.3f from its centre, %llu contacts\n", worst, r.contacts);
    }
    // a teleport starts it again; a small move does not
    {
        Rig r = line_rig(3, 1, p);
        std::vector<float> w(16 * 4);
        double t = 0;
        run(r, w, identity(), t, 2, 60);
        unsigned long long before = r.resets;
        run(r, w, translate({ 1, 0, 0 }), t, 0.02, 60);
        CHECK(r.resets == before, "a 1-unit move started the chain again");
        run(r, w, translate({ 100, 0, 0 }), t, 0.02, 60);
        CHECK(r.resets == before + 1 && r.last_reset == "teleport", "a 99-unit jump: %llu resets, last %s", r.resets - before, r.last_reset.c_str());
        V3 tip = pos(w, 3);
        CHECK(std::fabs(tip.x - 102) < 0.2f, "after the teleport the tip is at x %.3f, want about 102 (its animated place)", tip.x);
    }
    // a camera cut
    {
        Rig r = line_rig(2, 1, p);
        std::vector<float> w(16 * 3);
        float clip[16] = {}; clip[11] = 1;       // looking along +Z
        float eye[3] = { 0, 0, -50 };
        double t = 0;
        for (int i = 0; i < 30; i++, t += 1 / 60.0) { at(w.data(), 0) = identity(); simulate(r, w.data(), t, clip, eye); }
        unsigned long long before = r.resets;
        clip[11] = 0; clip[3] = 1;               // now along +X
        at(w.data(), 0) = identity();
        simulate(r, w.data(), t, clip, eye);
        CHECK(r.resets == before + 1 && r.last_reset == "camera cut", "turning the camera 90 degrees in a frame is a cut");
    }
    // frame rate: the chain ends up in the same place at 30 and at 144 frames a second
    {
        float q[PARAMS]; memcpy(q, p, sizeof q); q[STIFFNESS] = 0.05f; q[LIMIT] = 60;
        Rig a = line_rig(3, 1, q), b = line_rig(3, 1, q);
        std::vector<float> wa(16 * 4), wb(16 * 4);
        double ta = 0, tb = 0;
        for (int s = 0; s < 40; s++) {
            M4 m = mul(rotate_y(0.3f * std::sin(s * 0.4f)), translate({ 0.5f * s, 0, 0 }));
            run(a, wa, m, ta, 0.1, 30);
            run(b, wb, m, tb, 0.1, 144);
        }
        float diff = length(pos(wa, 3) - pos(wb, 3));
        CHECK(diff < 0.15f, "tip differs by %.3f between 30 and 144 fps", diff);
        printf("frame rate: tips %.3f apart at 30 and 144 fps\n", diff);
    }
}

static void model(const char* path) {
    FILE* f = nullptr;
    if (fopen_s(&f, path, "rb") != 0 || !f) { printf("FAIL: cannot open %s\n", path); g_failures++; return; }
    std::vector<unsigned char> d;
    fseek(f, 0, SEEK_END); long n = ftell(f); fseek(f, 0, SEEK_SET);
    d.resize((size_t)n);
    size_t got = fread(d.data(), 1, d.size(), f);
    fclose(f);
    Rig r;
    std::string err;
    if (got != d.size() || !parse(r, d.data(), d.size(), err)) { printf("FAIL: %s: %s\n", path, err.c_str()); g_failures++; return; }
    printf("%s: %d joints (%d the game's), %zu chains in %zu groups, %zu colliders\n", path, r.joints, r.game_joints,
           r.chains.size(), r.groups.size(), r.colliders.size());
    printf("  %s\n", describe(r).c_str());

    // the game's joints at the bind pose, moved and turned as a whole, with the head (and everything under it) shaking
    std::vector<M4> bind((size_t)r.joints);
    for (int j = 0; j < r.joints; j++)
        bind[(size_t)j] = r.parent[(size_t)j] >= 0 ? mul(r.bind_local[(size_t)j], bind[(size_t)r.parent[(size_t)j]]) : r.bind_local[(size_t)j];
    auto pose = [&](std::vector<float>& w, M4 place, float shake) {
        std::vector<M4> local((size_t)r.game_joints);
        for (int j = 0; j < r.game_joints; j++) {
            M4 l = r.bind_local[(size_t)j];
            if (j == 35) {   // SkeletonNode_61, the head: turn it about its own origin
                V3 o = trans(l);
                set_row(l, 3, { 0, 0, 0 });
                l = mul(mul(l, rotate_y(shake)), translate(o));
            }
            M4 wj = r.parent[(size_t)j] >= 0 ? mul(l, at(w.data(), r.parent[(size_t)j])) : mul(l, place);
            at(w.data(), j) = wj;
        }
    };
    g_settings = Settings();
    std::vector<float> w(16 * (size_t)r.joints);
    std::mt19937 rng(7);
    std::uniform_real_distribution<float> jitter(0.6f, 1.6f);
    double t = 0;
    float worst_len = 0, worst_inside = 0;
    for (int frame = 0; frame < 60 * 60; frame++) {
        float s = (float)t;
        // walk in a circle, stop and turn, the head shaking now and then
        M4 place = mul(rotate_y(0.4f * s), translate({ 30 * std::cos(0.4f * s), 0, 30 * std::sin(0.4f * s) }));
        if ((frame / 600) % 2) place = rotate_y(3 * std::sin(2 * s));
        pose(w, place, (frame / 300) % 3 == 1 ? 0.6f * std::sin(9 * s) : 0);
        simulate(r, w.data(), t, nullptr, nullptr);
        t += jitter(rng) / 60.0;
        for (const Chain& c : r.chains)
            for (int k = 1; k < c.count; k++) {
                int j = c.first + k;
                V3 a = trans(at(w.data(), j)), b = trans(at(w.data(), j - 1));
                CHECK(finite(a), "joint %d is not finite at frame %d", j, frame);
                worst_len = std::fmax(worst_len, std::fabs(length(a - b) - r.rest[(size_t)j]) / r.rest[(size_t)j]);
                for (size_t li = 0; li < r.colliders.size(); li++) {
                    if (!(c.mask >> li & 1)) continue;
                    const Collider& col = r.colliders[li];
                    V3 ca = point(col.a, at(w.data(), col.joint)), cb = point(col.b, at(w.data(), col.joint)), ab = cb - ca;
                    float L = dot(ab, ab), u = L < 1e-12f ? 0 : std::fmin(std::fmax(dot(a - ca, ab) / L, 0.f), 1.f);
                    worst_inside = std::fmax(worst_inside, col.radius - length(a - (ca + ab * u)));
                }
            }
        if (g_failures > 20) return;
    }
    printf("  a minute of motion: %llu steps, %llu resets (last: %s), %llu contacts, %llu limited; worst length error %.2f%%, "
           "deepest into a collider %.3f units\n", r.steps, r.resets, r.last_reset.c_str(), r.contacts, r.limited, worst_len * 100, worst_inside);
    CHECK(worst_len < 0.01f, "a segment's length is off by %.2f%%", worst_len * 100);
    CHECK(worst_inside < 0.05f, "a joint went %.3f units into a collider's core", worst_inside);

    // at rest at the bind pose with no gravity or wind: the chains keep (or come back to) their bind pose
    for (Chain& c : r.chains) c.p[GRAVITY] = 0;
    float worst_bind = 0;
    for (int frame = 0; frame < 600; frame++) {
        pose(w, identity(), 0);
        simulate(r, w.data(), t, nullptr, nullptr);
        t += 1 / 60.0;
    }
    for (const Chain& c : r.chains)
        for (int k = 0; k < c.count; k++) {
            int j = c.first + k;
            worst_bind = std::fmax(worst_bind, length(trans(at(w.data(), j)) - trans(bind[(size_t)j])));
            for (int i = 0; i < 3; i++) worst_bind = std::fmax(worst_bind, length(row(at(w.data(), j), i) - row(bind[(size_t)j], i)));
        }
    printf("  at rest with no gravity: chain joints %.5f from their bind pose\n", worst_bind);
    CHECK(worst_bind < 1e-3f, "at rest the chains are %.4f from their bind pose", worst_bind);
}

int main(int argc, char** argv) {
    synthetic();
    if (argc > 1) model(argv[1]);
    printf(g_failures ? "%d FAILED\n" : "all passed\n", g_failures);
    return g_failures ? 1 : 0;
}
