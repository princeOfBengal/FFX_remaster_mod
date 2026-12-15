// ffxo_render: the FFX Overhaul's own drawing inside the game's frame (plan section 5.2, milestones A2 and A3).
//
// A2 draws debug objects (lit boxes) into the game's scene pass: ffxo.core calls ffxo_render_draw from its hook on
// ID3D11DeviceContext::UpdateSubresource when the game uploads a character draw's constants, so the game's scene
// render target, depth buffer and viewport are bound. The boxes are drawn with depth test and write against that
// depth buffer, with the depth function the game is using, so scenery and characters drawn before or after them
// hide them where they are nearer. Every piece of pipeline state touched is saved first and put back after, so the
// game's next draw sees its own state.
//
// A3 draws our own character models (.fxm, tools/render/fxm.py) skinned on the GPU: ffxo.core hides the game's draws
// of the replaced actor and calls ffxo_render_draw_skinned in place of the first of them, with one skinning matrix
// per joint (inverse bind x the joint's world matrix from the game's live pose, game space).
//
// A4 shades them: base colour and material map (roughness, metal, subsurface, hair) from the .fxm, GGX specular,
// skin that lets red light round into shadow, two-lobe strand highlights on hair, a catch light on wet surfaces
// (eyes). The light is the game's own for that character: the constant buffer the game bound for the draw we replace
// (phyrechrlitshader's $Globals, layout in docs/re/ffx-exe.md) is bound to our pixel shader too, and its light level
// (scene ambient + character ambient + shade colour), key light, fog, eye and view are read from there, so the model
// follows each map's and scene's lighting the way the game's own model does.
//
// A5 makes hair and cloth swing: an .fxm's chains of joints after the game's skeleton are simulated by physics.h
// (ffxo_render_simulate, called by ffxo.core with the game's joint matrices before it skins), with live settings
// (ffxo_render_physics_set), a restart at teleports and camera cuts, and a debug view of the chains and colliders.
//
// A6 gives them the game's face: the game draws eyes as small textures laid over the face (its face shader's six anim
// layers). At the game's face draw (hidden by ffxo.core, which calls ffxo_render_face_capture) the layers' constants
// and textures are copied, read back a frame or two later, and laid over our face the same way; each texture is told
// apart by a hash of its pixels (face.h), so the eyes' state is known, and our own blink is added when the game has
// not blinked for a while.

#include "face.h"
#include "physics.h"

#include <d3d11.h>
#include <d3dcompiler.h>
#include <cfloat>
#include <cstdio>
#include <cstring>
#include <map>
#include <mutex>
#include <string>
#include <vector>

#pragma comment(lib, "d3dcompiler.lib")   // d3dcompiler_47.dll, part of Windows

#define API extern "C" __declspec(dllexport)

// One debug object: a unit box (-0.5..0.5) placed by `model` (row-vector form: p' = p * model, game units, Y down),
// drawn in `colour` (rgb, a unused).
struct DebugObject {
    float model[16];
    float colour[4];
};

namespace {

const char* SHADER = R"(
cbuffer C : register(b0) {
    row_major float4x4 clip_from_game;   // p_clip = p_game * clip_from_game (the game's camera, character world)
    row_major float4x4 model;
    float4 colour;
};
struct VI { float3 p : POSITION; float3 n : NORMAL; };
struct VO { float4 p : SV_Position; float3 n : NORMAL; };
VO vs(VI i) {
    VO o;
    float4 g = mul(float4(i.p, 1), model);
    o.p = mul(g, clip_from_game);
    o.n = mul(float4(i.n, 0), model).xyz;
    return o;
}
float4 ps(VO i) : SV_Target {
    // game space is Y down: the light comes from above (-Y), a little from the side
    float l = 0.35 + 0.65 * saturate(dot(normalize(i.n), normalize(float3(0.4, -0.8, 0.45))));
    return float4(colour.rgb * l, 1);
}
)";

// Our skinned models: the vertex is the .fxm one (72 bytes). bones[j] = inverse bind x world, row-vector form.
// Lighting is done in linear space (the base texture has an sRGB view) and written back in the game's gamma space.
const char* SKINNED_SHADER = R"(
cbuffer C : register(b0) {
    row_major float4x4 clip_from_game;
    float4 tint;   // multiplies the base colour (gamma space), or the flat colour without a base texture
    float4 sub;    // x alpha cutoff (0 = none), y two-sided, z strands along u, w textures present: 1 base, 2 material, 4 normal
    float4 p0;     // x shape (0 = the game's flat light), y specular, z subsurface, w hair highlights
    float4 p1;     // x exposure, y shape by the game's key light (else from above the camera), z debug view, w fog
    float4 p2;     // x the game's Light0 at rows 415-416: 0 not in this layout, 1 there, 2 there if its direction is a unit
    float4 p3;     // A6, on the face: x 1 = lay the layers below over it, y how shut the eyes are (0..1: no wet shine there)
    float4 layer_ts[7];   // per layer: translate (xy) and scale (zw): uv' = (uv - translate) / scale; 0-5 the game's, 6 our blink
    float4 layer_w[2];    // their weights (0 = off)
};
cbuffer B : register(b1) {
    row_major float4x4 bones[256];
};
// The game's character constants for the draw we replace (phyrechrlitshader $Globals, preferably its pixel shader's):
// 3 EyePosition, 4-7 View, 26 GlobalAmbientColor, 27 FogColor + FogNear, 28 FogFar, FogCurve, FogLimit,
// 30 CharacterAmbientLight, 31 CharacterShadeColor + CharacterShadeCoeff, 32-35 LgtMatVec, 36-39 LgtMatClr;
// in 80-bone layouts that have it, 415 Light0.m_direction (towards the light) and 416 Light0.m_colorIntensity.
// All in the game's render space: our game space with X and Y negated.
cbuffer G : register(b2) {
    float4 g[417];
};
Texture2D base_tex : register(t0);
Texture2D mat_tex  : register(t1);
Texture2D nrm_tex  : register(t2);
// A6: the eye frames laid over the face, as the game's face shader lays its anim layers (t3-t8), and our blink (t9)
Texture2D layer0 : register(t3);
Texture2D layer1 : register(t4);
Texture2D layer2 : register(t5);
Texture2D layer3 : register(t6);
Texture2D layer4 : register(t7);
Texture2D layer5 : register(t8);
Texture2D layer6 : register(t9);
SamplerState samp  : register(s0);
SamplerState clamp_samp : register(s1);

static const float3 FLIP = float3(-1, -1, 1);
static const float PI = 3.14159265;

struct VI { float3 p : POSITION; float3 n : NORMAL; float4 t : TANGENT; float2 uv : TEXCOORD0; uint4 j : BLENDINDICES; float4 w : BLENDWEIGHT; };
struct VO { float4 p : SV_Position; float3 wp : TEXCOORD1; float3 n : NORMAL; float4 t : TANGENT; float2 uv : TEXCOORD0; };
struct PO { float4 c : SV_Target0; float4 n : SV_Target1; };

VO vs(VI i) {
    float4x4 m = bones[i.j.x] * i.w.x + bones[i.j.y] * i.w.y + bones[i.j.z] * i.w.z + bones[i.j.w] * i.w.w;
    VO o;
    float4 gp = mul(float4(i.p, 1), m);
    o.p = mul(gp, clip_from_game);
    o.wp = gp.xyz * FLIP;
    o.n = mul(float4(i.n, 0), m).xyz * FLIP;
    o.t = float4(mul(float4(i.t.xyz, 0), m).xyz * FLIP, i.t.w);
    o.uv = i.uv;
    return o;
}

float3 lin(float3 c) { return pow(max(c, 0), 2.2); }
float3 gam(float3 c) { return pow(max(c, 0), 1 / 2.2); }
float ggx(float nh, float a) { float a2 = a * a; float d = nh * nh * (a2 - 1) + 1; return a2 / (PI * d * d); }
float vis(float nv, float nl, float a) { float k = a * 0.5; return 0.25 / ((nv * (1 - k) + k) * (nl * (1 - k) + k)); }
float3 fresnel(float3 f0, float c) { return f0 + (1 - f0) * pow(1 - c, 5); }
float strand(float3 T, float3 H, float e) { float th = dot(T, H); return pow(sqrt(saturate(1 - th * th)), e) * smoothstep(-1, 0, th); }

// The game's light for this character, as its own pixel shader has it (gamma space): the level, its Light0 (added as
// colour x half-Lambert squared), and how far its vertex key light lifts that (only where it is above 1). Its fog:
// how much, and the colour it fades to.
float3 game_level() { return g[26].rgb + g[30].rgb + g[31].rgb * g[31].w; }
bool game_has_light0() {
    if (p2.x < 0.5) return false;
    float l = length(g[415].xyz);
    bool ok = l > 0.95 && l < 1.05 && all(g[416].rgb >= 0) && any(g[416].rgb > 0);
    return p2.x < 1.5 ? any(g[416].rgb > 0) && l > 0.5 : ok;
}
float3 game_light0_dir() { return normalize(g[415].xyz); }
float3 game_light0(float3 n) {
    if (!game_has_light0()) return 0;
    float h = dot(game_light0_dir(), n) * 0.5 + 0.5;
    return g[416].rgb * h * h;
}
float3 game_key_dir() { return -float3(g[32].x, g[33].x, g[34].x); }
// The camera, from the View rows (rotation rows with the translation in w; the game's fog depth is row 6's dot):
// EyePosition (row 3) is not always the camera.
float3 game_camera() { return -(g[4].w * g[4].xyz + g[5].w * g[5].xyz + g[6].w * g[6].xyz); }
float3 game_boost(float3 n) {
    float h = (dot(game_key_dir(), n) + 1) * 0.5;
    return max(float3(g[36].x, g[37].x, g[38].x) * min(h * h, 1) * g[39].x, 1);
}
float game_fog(float3 wp) {
    float depth = abs(dot(float4(wp, 1), g[6]));
    float f = saturate((depth - g[27].w) / (g[28].x - g[27].w + 0.01));
    return min(pow(max(f, 1e-6), g[28].y), g[28].z);
}
float3 game_fog_colour() {
    float3 c = g[27].rgb;
    return clamp(c, 0.4, 0.58) * 1.08 + min(c, 0.4) * 2.1 - 0.47;
}

// One eye-frame layer over the base colour (linear): where uv' = (uv - translate) / scale falls inside the frame, the
// frame (stored as the game has it, gamma space) blended in by the layer's weight, as the game's face shader does.
float4 layer(float4 c, Texture2D t, float4 ts, float w, float2 uv) {
    float2 s = abs(ts.zw) > 1e-6 ? ts.zw : float2(1, 1);
    float2 q = (uv - ts.xy) / s;
    float4 a = t.Sample(clamp_samp, q);
    bool inside = all(q >= 0.001) && all(q <= 0.999) && w > 0 && abs(ts.z) > 1e-6 && abs(ts.w) > 1e-6;
    return inside ? lerp(c, float4(lin(a.rgb), a.a), saturate(w)) : c;
}

PO ps(VO i) {
    uint has = (uint)sub.w;
    float4 base = (has & 1) ? base_tex.Sample(samp, i.uv) : float4(1, 1, 1, 1);
    if (p3.x > 0) {
        base = layer(base, layer0, layer_ts[0], layer_w[0].x, i.uv);
        base = layer(base, layer1, layer_ts[1], layer_w[0].y, i.uv);
        base = layer(base, layer2, layer_ts[2], layer_w[0].z, i.uv);
        base = layer(base, layer3, layer_ts[3], layer_w[0].w, i.uv);
        base = layer(base, layer4, layer_ts[4], layer_w[1].x, i.uv);
        base = layer(base, layer5, layer_ts[5], layer_w[1].y, i.uv);
        base = layer(base, layer6, layer_ts[6], layer_w[1].z, i.uv);
    }
    if (sub.x > 0) clip(base.a - sub.x);
    float4 mat = (has & 2) ? mat_tex.Sample(samp, i.uv) : float4(0.6, 0, 0, 0);
    float3 albedo = base.rgb * lin(tint.rgb);
    float rough = clamp(mat.r, 0.03, 1), metal = mat.g, sss = saturate(mat.b * p0.z), hairy = mat.a;

    float3 ng = normalize(i.n);
    float3 V = normalize(game_camera() - i.wp);
    float3 n = ng;
    if (sub.y > 0 && dot(n, V) < 0) n = -n;            // two-sided: the side facing the camera
    float3 t = i.t.xyz - n * dot(n, i.t.xyz);
    t = dot(t, t) > 1e-12 ? normalize(t) : float3(1, 0, 0);
    float3 b = cross(n, t) * i.t.w;
    if (has & 4) {
        float3 tn = nrm_tex.Sample(samp, i.uv).xyz * 2 - 1;
        n = normalize(tn.x * t + tn.y * b + tn.z * n);
    }
    float nv = max(dot(n, V), 1e-4);

    // the game's light for this character: its level, and its Light0 where the layout has one. The direction that
    // shapes it: Light0, else the vertex key light, else from above the camera.
    float3 A = game_level();
    bool key0 = game_has_light0();
    float3 K = key0 ? g[416].rgb : 0;
    float3 boost = lin(game_boost(ng)) * p1.x;
    float3 kd = key0 ? game_light0_dir() : game_key_dir();
    float3 L = (p1.y > 0 && dot(kd, kd) > 1e-6) ? normalize(kd) : normalize(V + float3(0, 1.4, 0));
    float d = dot(n, L);
    float hl = saturate(d * 0.5 + 0.5);
    // the level: half-Lambert to a power k, scaled so that over the whole sphere it averages 1 (the game's level stays
    // the level); skin uses a lower power in red, so red light reaches further round into the shadow. Light0 is added
    // as the game adds it, half-Lambert squared, with the same lower power in red for skin. With Light0 giving the
    // shape already, the level is shaped half as much.
    float3 k = lerp(1.6, float3(0.85, 1.3, 1.5), sss);
    float3 shape = lerp(1, 0.35 + 0.65 * (k + 1) * pow(hl, k), p0.x * (key0 ? 0.5 : 1));
    float3 wrap = pow(hl, k * 1.25);
    float3 level = lin(A) * boost;
    float3 key = lin(K) * boost;
    float3 irr = lin(A * shape + K * wrap) * boost;
    float3 diffuse = albedo * (1 - metal) * irr;
    float3 light = key0 ? key + 0.25 * level : level;    // what lights the highlights

    // specular from the same direction, as bright as the level would make a light there
    float3 H = normalize(L + V);
    float nl = saturate(d), nh = saturate(dot(n, H)), vh = saturate(dot(V, H));
    float a = rough * rough;
    float3 f0 = lerp(lerp(0.04, 0.028, sss), albedo, metal);
    float a2 = min(a * 2.2, 1);
    float lobe = ggx(nh, a) * vis(nv, nl, a);
    lobe = lerp(lobe, 0.8 * lobe + 0.2 * ggx(nh, a2) * vis(nv, nl, a2), saturate(sss * 2));   // skin: a wider second lobe
    float3 radiance = light * PI * p0.y;
    float3 spec = fresnel(f0, vh) * lobe * nl * radiance;

    // hair: two highlights along the strands (Kajiya-Kay), the second tinted by the hair's colour and shifted to the
    // root; strands run along the texture's v unless the part says u
    float3 T = sub.z > 0 ? t : b;
    float lum = dot(base.rgb, float3(0.3, 0.59, 0.11));
    float shift = (lum - 0.25) * 0.3;
    float3 T1 = normalize(T + n * (shift + 0.06)), T2 = normalize(T + n * (shift - 0.14));
    float3 hue = albedo / max(max(albedo.r, albedo.g), max(albedo.b, 1e-3));
    float3 hair = (strand(T1, H, 90) * 0.3 + strand(T2, H, 24) * 0.35 * hue) * saturate(d + 0.4) * light * p0.w;
    spec = lerp(spec, hair, hairy);

    // wet surfaces (eyes): a catch light from just above the camera, always visible
    float wet = saturate((0.15 - rough) / 0.07) * (1 - metal) * (1 - saturate(p3.y));   // not on shut eyelids
    float3 Lc = normalize(V + float3(0, 0.35, 0)), Hc = normalize(Lc + V);
    spec += wet * fresnel(0.04, saturate(dot(V, Hc))) * ggx(saturate(dot(n, Hc)), 0.08) * vis(nv, saturate(dot(n, Lc)), 0.08) * (level + key * 0.5) * PI * 0.5 * p0.y;

    // what the surroundings reflect: the level (and some of Light0), brighter from above. Only smooth surfaces show
    // it, and non-metals a quarter as much: the game's textures paint black far darker than anything that reflects,
    // and an even reflection over them turns its dark leather and cloth grey.
    float3 fr = f0 + (max(1 - rough, f0) - f0) * pow(1 - nv, 5);
    float3 env = fr * lin(A + K * 0.5) * boost * lerp(0.5, 1.1, saturate(n.y * 0.5 + 0.5)) * (1 - rough) * (1 - rough)
               * lerp(0.25, 1, metal) * p0.y * (1 - hairy * 0.5);

    float3 lit = diffuse + spec + env;
    int view = (int)p1.z;
    if (view == 1) lit = albedo;
    else if (view == 3) lit = 0.5 * (1 - metal) * irr + spec + env;
    float3 o = gam(lit);
    if (view == 2) o = mat.rgb + float3(0, mat.a, 0) * 0.5;
    else if (view == 4) o = n * 0.5 + 0.5;
    else if (view == 6) o = nv;                    // facing the camera: white, edge-on: black
    else if (view == 5) o = gam(base.rgb) * tint.rgb * (A + game_light0(ng)) * game_boost(ng);   // the game's own formula
    if (p1.w > 0 && view != 2 && view != 4 && view != 6) o = lerp(o, game_fog_colour(), game_fog(i.wp));

    PO r;
    r.c = float4(saturate(o), 1);
    // the game's second target: the view-space normal (its ambient occlusion reads it)
    r.n = float4(normalize(float3(dot(ng, g[4].xyz), dot(ng, g[5].xyz), dot(ng, g[6].xyz))), 0.5);
    return r;
}
)";

struct Constants {
    float clip_from_game[16];
    float model[16];
    float colour[4];
};

struct SkinConstants {
    float clip_from_game[16];
    float tint[4];
    float sub[4];
    float p0[4];
    float p1[4];
    float p2[4];
    float p3[4];
    float layer_ts[7][4];
    float layer_w[8];
};

const int MAX_BONES = 256;

// Whether a phyrechrlitshader $Globals of this size (80-bone layouts) has Light0 at byte 6640 (rows 415-416), from
// every layout in phyrechrlitshader.fx: 0 never, 1 always, 2 some layouts of this size (the shader checks that the
// direction there is a unit vector).
float light0_mode(UINT size) {
    switch (size) {
    case 7008: case 7072: case 7136: case 7168: case 7200: return 1;
    case 7040: case 7104: return 2;
    default: return 0;
    }
}

struct Vertex { float p[3], n[3]; };

// ---- .fxm models (layout: tools/render/fxm.py)
struct Submesh { UINT first, count, segment, flags; INT tex[3]; float alpha_cutoff; float colour[4]; };
static_assert(sizeof(Submesh) == 48, "FXM2 submesh record");
const UINT FLAG_TWO_SIDED = 1, FLAG_STRAND_U = 2;
struct Model {
    std::wstring path;
    bool loaded = false, failed = false;
    std::string note = "not loaded yet";
    UINT joints = 0, vertices = 0, indices = 0;
    std::vector<Submesh> subs;
    std::vector<ID3D11ShaderResourceView*> textures;
    ID3D11Buffer* vb = nullptr;
    ID3D11Buffer* ib = nullptr;
    // A5: its hair and cloth chains (read from the file at the first simulate, on the render thread)
    phys::Rig rig;
    bool rig_read = false, rig_failed = false;
    std::string rig_note = "chains not read yet";
    // A6: its face, and what the game's face draw showed (render thread)
    face::Face face;
    struct Pending { ID3D11ShaderResourceView* srv[face::LAYERS]; bool used; };
    ID3D11Buffer* staging[3] = {};                 // copies of the game's pixel shader constants at its face draw
    Pending pending[3] = {};                       // the textures it bound with each copy
    UINT staging_size = 0;
    int staging_next = 0;
    ID3D11ShaderResourceView* layer_srv[face::LAYERS] = {};   // the game's layers in use (from the last copy read)
    face::Layer layers[face::LAYERS] = {};
    std::map<ID3D11Resource*, int> known;          // the game's textures: which of our frames each is (-1 none)
    face::Blink blink;
    int ours = face::OTHER;                        // what our blink lays over the eyes this frame
    double face_frame_at = -1, layers_at = -1;     // when the blink was last stepped, the layers last read
    unsigned long long face_draws = 0, face_reads = 0, face_no_layout = 0;
    UINT game_size = 0;
    volatile bool face_reset_asked = false;        // set from the game thread, acted on at the next face draw or our draw
};
std::vector<Model> g_models;
ID3D11VertexShader* g_skin_vs;
ID3D11PixelShader*  g_skin_ps;
ID3D11InputLayout*  g_skin_layout;
ID3D11Buffer*       g_bones_cb;
ID3D11Buffer*       g_skin_cb;
ID3D11SamplerState* g_sampler;
ID3D11SamplerState* g_clamp_sampler;      // A6: the eye frames (clamped, so a frame never wraps)
unsigned            g_skinned_draws, g_no_game_constants;

// Shading parameters (ffxo_render_set_shading): shape, specular, subsurface, hair; exposure, key light, view, fog.
float g_shading[8] = { 0.6f, 1.0f, 1.0f, 1.0f, 1.0f, 1.0f, 0.0f, 1.0f };

// The game's character constants, copied once on request (ffxo_render_capture_game_constants) for diagnostics.
std::mutex          g_capture_lock;
bool                g_capture_wanted, g_capture_copied;
ID3D11Buffer*       g_capture_staging;
UINT                g_capture_size;
std::vector<float>  g_captured;
int                 g_capture_stage;        // 0 the buffer our shader reads, 1 the game's VS slot 0, 2 its PS slot 0
char                g_capture_note[160];

ID3D11Device*            g_dev;
ID3D11VertexShader*      g_vs;
ID3D11PixelShader*       g_ps;
ID3D11InputLayout*       g_layout;
ID3D11Buffer*            g_vb;
ID3D11Buffer*            g_ib;
ID3D11Buffer*            g_cb;
ID3D11RasterizerState*   g_rs;
ID3D11BlendState*        g_bs;
ID3D11DepthStencilState* g_dss[9];   // by D3D11_COMPARISON_FUNC (1..8)
bool                     g_failed;
char                     g_status[1024] = "not started";
char                     g_targets[512] = "";
unsigned                 g_draws, g_skipped;

template <class T> void release(T*& p) { if (p) { p->Release(); p = nullptr; } }

bool fail(const char* what, HRESULT hr) {
    snprintf(g_status, sizeof g_status, "%s failed (0x%08lX)", what, (unsigned long)hr);
    g_failed = true;
    return false;
}

bool init(ID3D11DeviceContext* ctx) {
    ctx->GetDevice(&g_dev);
    ID3DBlob *vsb = nullptr, *psb = nullptr, *err = nullptr;
    HRESULT hr = D3DCompile(SHADER, strlen(SHADER), "ffxo_render", nullptr, nullptr, "vs", "vs_4_0", 0, 0, &vsb, &err);
    if (FAILED(hr)) {
        snprintf(g_status, sizeof g_status, "vertex shader: %s", err ? (const char*)err->GetBufferPointer() : "?");
        release(err);
        g_failed = true;
        return false;
    }
    hr = D3DCompile(SHADER, strlen(SHADER), "ffxo_render", nullptr, nullptr, "ps", "ps_4_0", 0, 0, &psb, &err);
    if (FAILED(hr)) {
        snprintf(g_status, sizeof g_status, "pixel shader: %s", err ? (const char*)err->GetBufferPointer() : "?");
        release(err); release(vsb);
        g_failed = true;
        return false;
    }
    hr = g_dev->CreateVertexShader(vsb->GetBufferPointer(), vsb->GetBufferSize(), nullptr, &g_vs);
    if (SUCCEEDED(hr)) hr = g_dev->CreatePixelShader(psb->GetBufferPointer(), psb->GetBufferSize(), nullptr, &g_ps);
    D3D11_INPUT_ELEMENT_DESC el[] = {
        { "POSITION", 0, DXGI_FORMAT_R32G32B32_FLOAT, 0, 0,  D3D11_INPUT_PER_VERTEX_DATA, 0 },
        { "NORMAL",   0, DXGI_FORMAT_R32G32B32_FLOAT, 0, 12, D3D11_INPUT_PER_VERTEX_DATA, 0 },
    };
    if (SUCCEEDED(hr)) hr = g_dev->CreateInputLayout(el, 2, vsb->GetBufferPointer(), vsb->GetBufferSize(), &g_layout);
    release(vsb); release(psb);
    if (FAILED(hr)) return fail("shader objects", hr);

    // a unit box: 6 faces of 4 vertices with the face normal
    Vertex v[24];
    unsigned short ix[36];
    const float N[6][3] = { {1,0,0}, {-1,0,0}, {0,1,0}, {0,-1,0}, {0,0,1}, {0,0,-1} };
    for (int f = 0; f < 6; f++) {
        const float* n = N[f];
        // two axes across the face
        float u[3] = { n[1] != 0 || n[2] != 0 ? 1.f : 0.f, n[0] != 0 ? 1.f : 0.f, 0 };
        float w[3] = { n[1]*u[2] - n[2]*u[1], n[2]*u[0] - n[0]*u[2], n[0]*u[1] - n[1]*u[0] };
        const float s[4][2] = { {-1,-1}, {1,-1}, {1,1}, {-1,1} };
        for (int k = 0; k < 4; k++) {
            Vertex& o = v[f * 4 + k];
            for (int a = 0; a < 3; a++) {
                o.p[a] = 0.5f * (n[a] + s[k][0] * u[a] + s[k][1] * w[a]);
                o.n[a] = n[a];
            }
        }
        unsigned short b = (unsigned short)(f * 4);
        unsigned short q[6] = { b, (unsigned short)(b + 1), (unsigned short)(b + 2), b, (unsigned short)(b + 2), (unsigned short)(b + 3) };
        memcpy(ix + f * 6, q, sizeof q);
    }
    D3D11_BUFFER_DESC bd = {};
    D3D11_SUBRESOURCE_DATA sd = {};
    bd.Usage = D3D11_USAGE_IMMUTABLE;
    bd.ByteWidth = sizeof v; bd.BindFlags = D3D11_BIND_VERTEX_BUFFER; sd.pSysMem = v;
    hr = g_dev->CreateBuffer(&bd, &sd, &g_vb);
    bd.ByteWidth = sizeof ix; bd.BindFlags = D3D11_BIND_INDEX_BUFFER; sd.pSysMem = ix;
    if (SUCCEEDED(hr)) hr = g_dev->CreateBuffer(&bd, &sd, &g_ib);
    bd.Usage = D3D11_USAGE_DYNAMIC; bd.CPUAccessFlags = D3D11_CPU_ACCESS_WRITE;
    bd.ByteWidth = sizeof(Constants); bd.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
    if (SUCCEEDED(hr)) hr = g_dev->CreateBuffer(&bd, nullptr, &g_cb);
    if (FAILED(hr)) return fail("buffers", hr);

    D3D11_RASTERIZER_DESC rd = {};
    rd.FillMode = D3D11_FILL_SOLID;
    rd.CullMode = D3D11_CULL_NONE;   // the character world matrix mirrors two axes: no winding to rely on
    rd.DepthClipEnable = TRUE;
    hr = g_dev->CreateRasterizerState(&rd, &g_rs);
    D3D11_BLEND_DESC bld = {};
    bld.RenderTarget[0].RenderTargetWriteMask = D3D11_COLOR_WRITE_ENABLE_ALL;
    if (SUCCEEDED(hr)) hr = g_dev->CreateBlendState(&bld, &g_bs);
    if (FAILED(hr)) return fail("render states", hr);

    // skinned models
    hr = D3DCompile(SKINNED_SHADER, strlen(SKINNED_SHADER), "ffxo_render_skinned", nullptr, nullptr, "vs", "vs_4_0", 0, 0, &vsb, &err);
    if (SUCCEEDED(hr)) hr = D3DCompile(SKINNED_SHADER, strlen(SKINNED_SHADER), "ffxo_render_skinned", nullptr, nullptr, "ps", "ps_4_0", 0, 0, &psb, &err);
    if (FAILED(hr)) {
        snprintf(g_status, sizeof g_status, "skinned shader: %s", err ? (const char*)err->GetBufferPointer() : "?");
        release(err); release(vsb);
        g_failed = true;
        return false;
    }
    hr = g_dev->CreateVertexShader(vsb->GetBufferPointer(), vsb->GetBufferSize(), nullptr, &g_skin_vs);
    if (SUCCEEDED(hr)) hr = g_dev->CreatePixelShader(psb->GetBufferPointer(), psb->GetBufferSize(), nullptr, &g_skin_ps);
    D3D11_INPUT_ELEMENT_DESC sel[] = {
        { "POSITION",     0, DXGI_FORMAT_R32G32B32_FLOAT,    0, 0,  D3D11_INPUT_PER_VERTEX_DATA, 0 },
        { "NORMAL",       0, DXGI_FORMAT_R32G32B32_FLOAT,    0, 12, D3D11_INPUT_PER_VERTEX_DATA, 0 },
        { "TANGENT",      0, DXGI_FORMAT_R32G32B32A32_FLOAT, 0, 24, D3D11_INPUT_PER_VERTEX_DATA, 0 },
        { "TEXCOORD",     0, DXGI_FORMAT_R32G32_FLOAT,       0, 40, D3D11_INPUT_PER_VERTEX_DATA, 0 },
        { "BLENDINDICES", 0, DXGI_FORMAT_R16G16B16A16_UINT,  0, 48, D3D11_INPUT_PER_VERTEX_DATA, 0 },
        { "BLENDWEIGHT",  0, DXGI_FORMAT_R32G32B32A32_FLOAT, 0, 56, D3D11_INPUT_PER_VERTEX_DATA, 0 },
    };
    if (SUCCEEDED(hr)) hr = g_dev->CreateInputLayout(sel, 6, vsb->GetBufferPointer(), vsb->GetBufferSize(), &g_skin_layout);
    release(vsb); release(psb);
    D3D11_BUFFER_DESC cbd = {};
    cbd.Usage = D3D11_USAGE_DYNAMIC; cbd.CPUAccessFlags = D3D11_CPU_ACCESS_WRITE;
    cbd.ByteWidth = MAX_BONES * 64; cbd.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
    if (SUCCEEDED(hr)) hr = g_dev->CreateBuffer(&cbd, nullptr, &g_bones_cb);
    cbd.ByteWidth = sizeof(SkinConstants);
    if (SUCCEEDED(hr)) hr = g_dev->CreateBuffer(&cbd, nullptr, &g_skin_cb);
    D3D11_SAMPLER_DESC smp = {};
    smp.Filter = D3D11_FILTER_ANISOTROPIC;
    smp.AddressU = smp.AddressV = smp.AddressW = D3D11_TEXTURE_ADDRESS_WRAP;
    smp.MaxAnisotropy = 8;
    smp.ComparisonFunc = D3D11_COMPARISON_NEVER;
    smp.MaxLOD = FLT_MAX;
    if (SUCCEEDED(hr)) hr = g_dev->CreateSamplerState(&smp, &g_sampler);
    smp.Filter = D3D11_FILTER_MIN_MAG_MIP_LINEAR;
    smp.AddressU = smp.AddressV = smp.AddressW = D3D11_TEXTURE_ADDRESS_CLAMP;
    if (SUCCEEDED(hr)) hr = g_dev->CreateSamplerState(&smp, &g_clamp_sampler);
    if (FAILED(hr)) return fail("skinned shader objects", hr);
    snprintf(g_status, sizeof g_status, "ready");
    return true;
}

std::vector<unsigned char> read_file(const std::wstring& path) {
    std::vector<unsigned char> d;
    FILE* f = nullptr;
    if (_wfopen_s(&f, path.c_str(), L"rb") != 0 || !f) return d;
    fseek(f, 0, SEEK_END); long n = ftell(f); fseek(f, 0, SEEK_SET);
    if (n > 0) { d.resize((size_t)n); if (fread(d.data(), 1, (size_t)n, f) != (size_t)n) d.clear(); }
    fclose(f);
    return d;
}

// Reads an .fxm file and creates its GPU buffers (CPU copies are dropped right after).
bool load_model(Model& m) {
    m.loaded = true;
    std::vector<unsigned char> d = read_file(m.path);
    if (d.empty()) { m.failed = true; m.note = "file not found or empty"; return false; }
    struct Header { char magic[4]; UINT version, joints, vertices, indices, submeshes, textures, game_joints; };
    struct TexHeader { UINT format, width, height, levels, size, reserved; };
    const size_t JOINT = 32 + 4 + 64, VERT = 72;
    if (d.size() < sizeof(Header)) { m.failed = true; m.note = "file too short"; return false; }
    Header h; memcpy(&h, d.data(), sizeof h);
    if (memcmp(h.magic, phys::FXM_MAGIC, 4) != 0 || h.version != phys::FXM_VERSION) { m.failed = true; m.note = "not an FXM4 file (tools/render/fxm.py build)"; return false; }
    if (h.joints > MAX_BONES) { m.failed = true; m.note = "more than 256 joints"; return false; }
    size_t at = sizeof h + h.joints * JOINT;
    if (at + (size_t)h.submeshes * sizeof(Submesh) > d.size()) { m.failed = true; m.note = "file too short for its submeshes"; return false; }
    for (UINT i = 0; i < h.submeshes; i++) {
        Submesh s; memcpy(&s, d.data() + at, sizeof s);
        at += sizeof s;
        m.subs.push_back(s);
    }
    size_t physics = phys::block_size(d.data() + at, d.size() - at);
    if (!physics) { m.failed = true; m.note = "file too short for its chains"; return false; }
    at += physics;
    std::string face_err;
    size_t face_bytes = face::parse(m.face, d.data() + at, d.size() - at, face_err);
    if (!face_bytes) { m.failed = true; m.note = face_err; return false; }
    at += face_bytes;
    HRESULT hr = S_OK;
    for (UINT i = 0; i < h.textures && SUCCEEDED(hr); i++) {
        TexHeader th;
        if (at + sizeof th > d.size()) { m.failed = true; m.note = "file too short for its textures"; return false; }
        memcpy(&th, d.data() + at, sizeof th);
        at += sizeof th;
        if (at + th.size > d.size() || th.levels == 0 || th.levels > 16) { m.failed = true; m.note = "a texture is cut short"; return false; }
        bool block = th.format >= 70 && th.format <= 84;   // BC1-BC5
        UINT block_bytes = (th.format >= 70 && th.format <= 72) || (th.format >= 79 && th.format <= 81) ? 8 : 16;
        D3D11_SUBRESOURCE_DATA levels[16] = {};
        size_t off = at;
        for (UINT l = 0; l < th.levels; l++) {
            UINT w = th.width >> l ? th.width >> l : 1, hh = th.height >> l ? th.height >> l : 1;
            UINT pitch = block ? ((w + 3) / 4) * block_bytes : w * 4;
            UINT rows = block ? (hh + 3) / 4 : hh;
            levels[l].pSysMem = d.data() + off;
            levels[l].SysMemPitch = pitch;
            off += (size_t)pitch * rows;
        }
        if (off != at + th.size) { m.failed = true; m.note = "a texture's levels do not add up to its size"; return false; }
        D3D11_TEXTURE2D_DESC td = {};
        td.Width = th.width; td.Height = th.height; td.MipLevels = th.levels; td.ArraySize = 1;
        td.Format = (DXGI_FORMAT)th.format; td.SampleDesc.Count = 1;
        td.Usage = D3D11_USAGE_IMMUTABLE; td.BindFlags = D3D11_BIND_SHADER_RESOURCE;
        ID3D11Texture2D* tex = nullptr;
        ID3D11ShaderResourceView* srv = nullptr;
        hr = g_dev->CreateTexture2D(&td, levels, &tex);
        if (SUCCEEDED(hr)) hr = g_dev->CreateShaderResourceView(tex, nullptr, &srv);
        release(tex);
        m.textures.push_back(srv);
        at += th.size + ((4 - th.size % 4) % 4);
    }
    if (FAILED(hr)) { m.failed = true; m.note = "a texture could not be made"; return false; }
    size_t vert_at = at, idx_at = vert_at + (size_t)h.vertices * VERT;
    if (idx_at + (size_t)h.indices * 4 != d.size()) { m.failed = true; m.note = "size does not match its header"; return false; }
    for (const Submesh& s : m.subs)
        for (INT t : s.tex)
            if (t < -1 || t >= (INT)m.textures.size()) { m.failed = true; m.note = "a submesh names a texture that is not there"; return false; }
    for (const face::Frame& f : m.face.frames)
        if (f.texture < 0 || f.texture >= (int)m.textures.size()) { m.failed = true; m.note = "a face frame names a texture that is not there"; return false; }
    m.joints = h.joints; m.vertices = h.vertices; m.indices = h.indices;
    D3D11_BUFFER_DESC bd = {};
    D3D11_SUBRESOURCE_DATA sd = {};
    bd.Usage = D3D11_USAGE_IMMUTABLE;
    bd.ByteWidth = h.vertices * (UINT)VERT; bd.BindFlags = D3D11_BIND_VERTEX_BUFFER; sd.pSysMem = d.data() + vert_at;
    hr = g_dev->CreateBuffer(&bd, &sd, &m.vb);
    bd.ByteWidth = h.indices * 4; bd.BindFlags = D3D11_BIND_INDEX_BUFFER; sd.pSysMem = d.data() + idx_at;
    if (SUCCEEDED(hr)) hr = g_dev->CreateBuffer(&bd, &sd, &m.ib);
    if (FAILED(hr)) { m.failed = true; m.note = "buffers could not be made"; return false; }
    char t[200];
    snprintf(t, sizeof t, "%u joints, %u vertices, %u triangles, %u submeshes, %u textures, %zu face frames", h.joints, h.vertices,
             h.indices / 3, h.submeshes, h.textures, m.face.frames.size());
    m.note = t;
    return true;
}

// Render thread: a copy of the game's constants `cb` for diagnostics, when one was asked for. The copy goes to a
// staging buffer at one draw and is read back at a later one, so the GPU is never waited on.
void capture_game_constants(ID3D11DeviceContext* ctx, ID3D11Buffer* cb) {
    std::lock_guard<std::mutex> lock(g_capture_lock);
    if (g_capture_copied && g_capture_staging) {
        D3D11_MAPPED_SUBRESOURCE ms;
        if (SUCCEEDED(ctx->Map(g_capture_staging, 0, D3D11_MAP_READ, D3D11_MAP_FLAG_DO_NOT_WAIT, &ms))) {
            g_captured.assign((const float*)ms.pData, (const float*)ms.pData + g_capture_size / 4);
            ctx->Unmap(g_capture_staging, 0);
            g_capture_copied = false;
        }
        return;
    }
    if (!g_capture_wanted || !cb) return;
    D3D11_BUFFER_DESC bd; cb->GetDesc(&bd);
    if (!g_capture_staging || g_capture_size != bd.ByteWidth) {
        release(g_capture_staging);
        D3D11_BUFFER_DESC sd = {};
        sd.ByteWidth = bd.ByteWidth; sd.Usage = D3D11_USAGE_STAGING; sd.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        if (FAILED(g_dev->CreateBuffer(&sd, nullptr, &g_capture_staging))) return;
        g_capture_size = bd.ByteWidth;
    }
    ctx->CopyResource(g_capture_staging, cb);
    g_capture_wanted = false;
    g_capture_copied = true;
}

double seconds_now() {
    LARGE_INTEGER f, c;
    QueryPerformanceFrequency(&f);
    QueryPerformanceCounter(&c);
    return (double)c.QuadPart / (double)f.QuadPart;
}

// ---- A6: the face

// Which of the model's frames the game's texture behind `srv` is: its largest level is read back once (a short wait
// on the GPU, once per texture) and hashed as fxm.py hashed the frames. -1 if it is none of them.
int identify_frame(ID3D11DeviceContext* ctx, Model& m, ID3D11ShaderResourceView* srv) {
    if (!srv) return -1;
    ID3D11Resource* r = nullptr;
    srv->GetResource(&r);
    if (!r) return -1;
    auto it = m.known.find(r);
    if (it != m.known.end()) { r->Release(); return it->second; }
    int frame = -1;
    ID3D11Texture2D* tex = nullptr;
    if (SUCCEEDED(r->QueryInterface(__uuidof(ID3D11Texture2D), (void**)&tex))) {
        D3D11_TEXTURE2D_DESC d; tex->GetDesc(&d);
        bool fits = d.Width <= 512 && d.Height <= 512 && d.ArraySize == 1 && d.SampleDesc.Count == 1;
        bool block = d.Format >= DXGI_FORMAT_BC1_TYPELESS && d.Format <= DXGI_FORMAT_BC5_SNORM;
        UINT bb = (d.Format >= DXGI_FORMAT_BC1_TYPELESS && d.Format <= DXGI_FORMAT_BC1_UNORM_SRGB) ||
                  (d.Format >= DXGI_FORMAT_BC4_TYPELESS && d.Format <= DXGI_FORMAT_BC4_SNORM) ? 8 : 16;
        UINT row = block ? ((d.Width + 3) / 4) * bb : d.Width * 4, rows = block ? (d.Height + 3) / 4 : d.Height;
        D3D11_TEXTURE2D_DESC sd = d;
        sd.MipLevels = 1; sd.Usage = D3D11_USAGE_STAGING; sd.BindFlags = 0; sd.CPUAccessFlags = D3D11_CPU_ACCESS_READ; sd.MiscFlags = 0;
        ID3D11Texture2D* st = nullptr;
        if (fits && SUCCEEDED(g_dev->CreateTexture2D(&sd, nullptr, &st))) {
            ctx->CopySubresourceRegion(st, 0, 0, 0, 0, tex, 0, nullptr);
            D3D11_MAPPED_SUBRESOURCE ms;
            if (SUCCEEDED(ctx->Map(st, 0, D3D11_MAP_READ, 0, &ms))) {
                uint32_t h = 2166136261u;
                for (UINT y = 0; y < rows; y++) h = face::fnv1a((const unsigned char*)ms.pData + (size_t)y * ms.RowPitch, row, h);
                ctx->Unmap(st, 0);
                frame = face::frame_of(m.face, h);
            }
            st->Release();
        }
        tex->Release();
    }
    m.known[r] = frame;   // kept as a key only (the game owns it); cleared at room changes
    r->Release();
    return frame;
}

// The oldest copy of the game's face constants that the GPU has finished: its layers become the ones we lay over our
// face, with the textures bound with it.
void face_read_back(ID3D11DeviceContext* ctx, Model& m) {
    for (int k = 0; k < 3; k++) {
        int i = (m.staging_next + k) % 3;   // oldest first: the next to be written over
        Model::Pending& p = m.pending[i];
        if (!p.used || !m.staging[i]) continue;
        D3D11_MAPPED_SUBRESOURCE ms;
        if (FAILED(ctx->Map(m.staging[i], 0, D3D11_MAP_READ, D3D11_MAP_FLAG_DO_NOT_WAIT, &ms))) break;
        face::read_layers((const unsigned char*)ms.pData, m.staging_size, m.layers);
        ctx->Unmap(m.staging[i], 0);
        for (int l = 0; l < face::LAYERS; l++) {
            release(m.layer_srv[l]);
            m.layer_srv[l] = p.srv[l];   // the reference moves over
            p.srv[l] = nullptr;
            m.layers[l].frame = m.layers[l].weight > 0 ? identify_frame(ctx, m, m.layer_srv[l]) : -1;
        }
        p.used = false;
        m.face_reads++;
        m.layers_at = seconds_now();
    }
}

// The game is about to draw the face segment (a draw we hide): copy the constants and textures of its anim layers.
void face_forget(Model& m);

void face_capture(ID3D11DeviceContext* ctx, Model& m) {
    if (m.face_reset_asked) { m.face_reset_asked = false; face_forget(m); }
    m.face_draws++;
    ID3D11Buffer* cb = nullptr;
    ctx->PSGetConstantBuffers(0, 1, &cb);
    if (!cb) return;
    D3D11_BUFFER_DESC bd; cb->GetDesc(&bd);
    m.game_size = bd.ByteWidth;
    if (face::anim_block(bd.ByteWidth) < 0) { m.face_no_layout++; cb->Release(); return; }
    if (m.staging_size != bd.ByteWidth) {
        for (int i = 0; i < 3; i++) {
            release(m.staging[i]);
            for (auto& s : m.pending[i].srv) release(s);
            m.pending[i].used = false;
        }
        D3D11_BUFFER_DESC sd = {};
        sd.ByteWidth = bd.ByteWidth; sd.Usage = D3D11_USAGE_STAGING; sd.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        for (int i = 0; i < 3; i++) g_dev->CreateBuffer(&sd, nullptr, &m.staging[i]);
        m.staging_size = bd.ByteWidth;
    }
    int i = m.staging_next;
    if (m.staging[i]) {
        Model::Pending& p = m.pending[i];
        for (auto& s : p.srv) release(s);
        ctx->CopyResource(m.staging[i], cb);
        ctx->PSGetShaderResources(1, face::LAYERS, p.srv);   // AnimSampler .. AnimSampler6 (t1-t6), referenced
        p.used = true;
        m.staging_next = (i + 1) % 3;
    }
    cb->Release();
    face_read_back(ctx, m);
}

// Once a frame, at our draw: what the game's eyes show, and our blink over it.
void face_step(Model& m) {
    if (m.face_reset_asked) { m.face_reset_asked = false; face_forget(m); }
    double now = seconds_now();
    if (now - m.face_frame_at < 0.004) return;
    m.face_frame_at = now;
    bool fresh = now - m.layers_at < 0.5;
    int game = fresh ? face::game_eyes(m.face, m.layers) : face::OTHER;
    m.ours = m.face.closed >= 0 ? m.blink.update(now, game) : face::OTHER;
}

// The face part of a submesh's constants and its textures (t3-t9): the game's layers if they are fresh, our blink.
void face_fill(Model& m, SkinConstants* k, ID3D11ShaderResourceView* srv[7]) {
    const face::Settings& S = face::g_settings;
    bool fresh = seconds_now() - m.layers_at < 0.5;
    float shut = 0;
    int eye_layer = -1;
    if (fresh) face::game_eyes(m.face, m.layers, &eye_layer);
    for (int l = 0; l < face::LAYERS; l++) {
        const face::Layer& L = m.layers[l];
        bool on = S.mirror && fresh && L.weight > 0 && m.layer_srv[l];
        k->layer_ts[l][0] = L.translate[0]; k->layer_ts[l][1] = L.translate[1];
        k->layer_ts[l][2] = L.scale[0];     k->layer_ts[l][3] = L.scale[1];
        k->layer_w[l] = on ? L.weight : 0;
        srv[l] = on ? m.layer_srv[l] : nullptr;
        if (on && L.frame >= 0) {
            int kind = m.face.frames[(size_t)L.frame].kind;
            shut += L.weight * (kind == face::CLOSED ? 1.f : kind == face::HALF ? 0.5f : 0.f);
        }
    }
    // our blink, over the rectangle the game's eye frame uses (else the spec's)
    int f = m.ours == face::CLOSED ? m.face.closed : m.ours == face::HALF ? m.face.half : -1;
    if (f >= 0) {
        const float* r = m.face.eye_rect;
        float ts[4] = { r[0], r[1], r[2] - r[0], r[3] - r[1] };
        if (eye_layer >= 0) {
            const face::Layer& L = m.layers[eye_layer];
            ts[0] = L.translate[0]; ts[1] = L.translate[1]; ts[2] = L.scale[0]; ts[3] = L.scale[1];
        }
        memcpy(k->layer_ts[6], ts, sizeof ts);
        k->layer_w[6] = 1;
        srv[6] = m.textures[(size_t)m.face.frames[(size_t)f].texture];
        shut = m.ours == face::CLOSED ? 1.f : (shut > 0.5f ? shut : 0.5f);
    } else {
        k->layer_w[6] = 0;
        srv[6] = nullptr;
    }
    k->p3[0] = 1;
    k->p3[1] = shut > 1 ? 1 : shut;
}

// Lets go of everything the face holds of the game's (a room change: its textures may be freed and their addresses reused).
void face_forget(Model& m) {
    for (int i = 0; i < 3; i++) { for (auto& s : m.pending[i].srv) release(s); m.pending[i].used = false; }
    for (auto& s : m.layer_srv) release(s);
    for (auto& l : m.layers) l = face::Layer{};
    m.known.clear();
    m.layers_at = -1;
    m.blink.reset();
}

// The depth-stencil state for the depth function the game is drawing with (test and write, no stencil).
ID3D11DepthStencilState* depth_state(ID3D11DepthStencilState* game) {
    D3D11_COMPARISON_FUNC func = D3D11_COMPARISON_LESS_EQUAL;
    if (game) {
        D3D11_DEPTH_STENCIL_DESC d;
        game->GetDesc(&d);
        if (d.DepthEnable && d.DepthFunc >= D3D11_COMPARISON_LESS && d.DepthFunc <= D3D11_COMPARISON_GREATER_EQUAL
            && d.DepthFunc != D3D11_COMPARISON_EQUAL)
            func = d.DepthFunc;
    }
    if (!g_dss[func]) {
        D3D11_DEPTH_STENCIL_DESC d = {};
        d.DepthEnable = TRUE;
        d.DepthWriteMask = D3D11_DEPTH_WRITE_MASK_ALL;
        d.DepthFunc = func;
        if (FAILED(g_dev->CreateDepthStencilState(&d, &g_dss[func]))) return nullptr;
    }
    return g_dss[func];
}

void describe_targets(ID3D11RenderTargetView* rtv, ID3D11DepthStencilView* dsv, ID3D11DepthStencilState* game_dss) {
    char rt[160] = "none", ds[160] = "none", st[96] = "none";
    if (rtv) {
        ID3D11Resource* r = nullptr; rtv->GetResource(&r);
        ID3D11Texture2D* t = nullptr;
        if (r && SUCCEEDED(r->QueryInterface(__uuidof(ID3D11Texture2D), (void**)&t))) {
            D3D11_TEXTURE2D_DESC d; t->GetDesc(&d);
            snprintf(rt, sizeof rt, "%ux%u format %d samples %u", d.Width, d.Height, (int)d.Format, d.SampleDesc.Count);
        }
        release(t); release(r);
    }
    if (dsv) {
        D3D11_DEPTH_STENCIL_VIEW_DESC vd; dsv->GetDesc(&vd);
        ID3D11Resource* r = nullptr; dsv->GetResource(&r);
        ID3D11Texture2D* t = nullptr;
        if (r && SUCCEEDED(r->QueryInterface(__uuidof(ID3D11Texture2D), (void**)&t))) {
            D3D11_TEXTURE2D_DESC d; t->GetDesc(&d);
            snprintf(ds, sizeof ds, "%ux%u view format %d", d.Width, d.Height, (int)vd.Format);
        }
        release(t); release(r);
    }
    if (game_dss) {
        D3D11_DEPTH_STENCIL_DESC d; game_dss->GetDesc(&d);
        snprintf(st, sizeof st, "depth %s, write %s, func %d, stencil %s", d.DepthEnable ? "on" : "off",
                 d.DepthWriteMask ? "on" : "off", (int)d.DepthFunc, d.StencilEnable ? "on" : "off");
    }
    snprintf(g_targets, sizeof g_targets, "render target %s; depth %s; game's depth state: %s", rt, ds, st);
}

// Everything ffxo_render_draw changes, as the game had it.
struct Saved {
    ID3D11RasterizerState* rs;
    ID3D11BlendState* bs; float blend_factor[4]; UINT sample_mask;
    ID3D11DepthStencilState* dss; UINT stencil_ref;
    ID3D11VertexShader* vs; ID3D11ClassInstance* vs_ci[256]; UINT vs_nci;
    ID3D11PixelShader* ps;  ID3D11ClassInstance* ps_ci[256]; UINT ps_nci;
    ID3D11GeometryShader* gs; ID3D11ClassInstance* gs_ci[256]; UINT gs_nci;
    ID3D11HullShader* hs; ID3D11ClassInstance* hs_ci[256]; UINT hs_nci;
    ID3D11DomainShader* ds; ID3D11ClassInstance* ds_ci[256]; UINT ds_nci;
    ID3D11Buffer* vs_cb[2]; ID3D11Buffer* ps_cb[3];
    ID3D11ShaderResourceView* ps_srv[10]; ID3D11SamplerState* ps_samp[2];
    D3D11_PRIMITIVE_TOPOLOGY topology;
    ID3D11Buffer* ib; DXGI_FORMAT ib_format; UINT ib_offset;
    ID3D11Buffer* vb; UINT vb_stride, vb_offset;
    ID3D11InputLayout* layout;
};

void save(ID3D11DeviceContext* c, Saved& s) {
    c->RSGetState(&s.rs);
    c->OMGetBlendState(&s.bs, s.blend_factor, &s.sample_mask);
    c->OMGetDepthStencilState(&s.dss, &s.stencil_ref);
    s.vs_nci = s.ps_nci = s.gs_nci = s.hs_nci = s.ds_nci = 256;
    c->VSGetShader(&s.vs, s.vs_ci, &s.vs_nci);
    c->PSGetShader(&s.ps, s.ps_ci, &s.ps_nci);
    c->GSGetShader(&s.gs, s.gs_ci, &s.gs_nci);
    c->HSGetShader(&s.hs, s.hs_ci, &s.hs_nci);
    c->DSGetShader(&s.ds, s.ds_ci, &s.ds_nci);
    c->VSGetConstantBuffers(0, 2, s.vs_cb);
    c->PSGetConstantBuffers(0, 3, s.ps_cb);
    c->PSGetShaderResources(0, 10, s.ps_srv);
    c->PSGetSamplers(0, 2, s.ps_samp);
    c->IAGetPrimitiveTopology(&s.topology);
    c->IAGetIndexBuffer(&s.ib, &s.ib_format, &s.ib_offset);
    c->IAGetVertexBuffers(0, 1, &s.vb, &s.vb_stride, &s.vb_offset);
    c->IAGetInputLayout(&s.layout);
}

void restore(ID3D11DeviceContext* c, Saved& s) {
    c->RSSetState(s.rs); release(s.rs);
    c->OMSetBlendState(s.bs, s.blend_factor, s.sample_mask); release(s.bs);
    c->OMSetDepthStencilState(s.dss, s.stencil_ref); release(s.dss);
    c->VSSetShader(s.vs, s.vs_ci, s.vs_nci); release(s.vs);
    c->PSSetShader(s.ps, s.ps_ci, s.ps_nci); release(s.ps);
    c->GSSetShader(s.gs, s.gs_ci, s.gs_nci); release(s.gs);
    c->HSSetShader(s.hs, s.hs_ci, s.hs_nci); release(s.hs);
    c->DSSetShader(s.ds, s.ds_ci, s.ds_nci); release(s.ds);
    for (UINT i = 0; i < s.vs_nci; i++) release(s.vs_ci[i]);
    for (UINT i = 0; i < s.ps_nci; i++) release(s.ps_ci[i]);
    for (UINT i = 0; i < s.gs_nci; i++) release(s.gs_ci[i]);
    for (UINT i = 0; i < s.hs_nci; i++) release(s.hs_ci[i]);
    for (UINT i = 0; i < s.ds_nci; i++) release(s.ds_ci[i]);
    c->VSSetConstantBuffers(0, 2, s.vs_cb); release(s.vs_cb[0]); release(s.vs_cb[1]);
    c->PSSetConstantBuffers(0, 3, s.ps_cb);
    for (auto& b : s.ps_cb) release(b);
    c->PSSetShaderResources(0, 10, s.ps_srv);
    for (auto& v : s.ps_srv) release(v);
    c->PSSetSamplers(0, 2, s.ps_samp); release(s.ps_samp[0]); release(s.ps_samp[1]);
    c->IASetPrimitiveTopology(s.topology);
    c->IASetIndexBuffer(s.ib, s.ib_format, s.ib_offset); release(s.ib);
    c->IASetVertexBuffers(0, 1, &s.vb, &s.vb_stride, &s.vb_offset); release(s.vb);
    c->IASetInputLayout(s.layout); release(s.layout);
}

// The depth state to draw with if the game's scene targets are bound (null otherwise: skip).
ID3D11DepthStencilState* scene_depth_state(ID3D11DeviceContext* ctx) {
    ID3D11RenderTargetView* rtv = nullptr;
    ID3D11DepthStencilView* dsv = nullptr;
    ctx->OMGetRenderTargets(1, &rtv, &dsv);
    ID3D11DepthStencilState* game_dss = nullptr; UINT ref = 0;
    ctx->OMGetDepthStencilState(&game_dss, &ref);
    if (!g_targets[0] || (g_draws + g_skinned_draws) % 1800 == 0) describe_targets(rtv, dsv, game_dss);
    bool usable = rtv && dsv;
    ID3D11DepthStencilState* dss = usable ? depth_state(game_dss) : nullptr;
    release(rtv); release(dsv); release(game_dss);
    return dss;
}

// Our common pipeline state (the shaders and input are set by the caller).
void set_common(ID3D11DeviceContext* ctx, ID3D11DepthStencilState* dss) {
    ctx->RSSetState(g_rs);
    const float zero[4] = {};
    ctx->OMSetBlendState(g_bs, zero, 0xFFFFFFFF);
    ctx->OMSetDepthStencilState(dss, 0);
    ctx->GSSetShader(nullptr, nullptr, 0);
    ctx->HSSetShader(nullptr, nullptr, 0);
    ctx->DSSetShader(nullptr, nullptr, 0);
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
}

// Lit boxes with the game's currently bound targets (ffxo_render_draw). Returns the number drawn, or -1.
int draw_boxes(ID3D11DeviceContext* ctx, const float* clip_from_game, const DebugObject* objs, int count) {
    if (count <= 0) return 0;
    ID3D11DepthStencilState* dss = scene_depth_state(ctx);
    if (!dss) { g_skipped++; return -1; }
    Saved s;
    save(ctx, s);
    set_common(ctx, dss);
    ctx->VSSetShader(g_vs, nullptr, 0);
    ctx->PSSetShader(g_ps, nullptr, 0);
    ctx->IASetInputLayout(g_layout);
    UINT stride = sizeof(Vertex), offset = 0;
    ctx->IASetVertexBuffers(0, 1, &g_vb, &stride, &offset);
    ctx->IASetIndexBuffer(g_ib, DXGI_FORMAT_R16_UINT, 0);
    ctx->VSSetConstantBuffers(0, 1, &g_cb);
    ctx->PSSetConstantBuffers(0, 1, &g_cb);
    int drawn = 0;
    for (int i = 0; i < count; i++) {
        D3D11_MAPPED_SUBRESOURCE m;
        if (FAILED(ctx->Map(g_cb, 0, D3D11_MAP_WRITE_DISCARD, 0, &m))) break;
        Constants* k = (Constants*)m.pData;
        memcpy(k->clip_from_game, clip_from_game, sizeof k->clip_from_game);
        memcpy(k->model, objs[i].model, sizeof k->model);
        memcpy(k->colour, objs[i].colour, sizeof k->colour);
        ctx->Unmap(g_cb, 0);
        ctx->DrawIndexed(36, 0, 0);
        drawn++;
    }
    restore(ctx, s);
    return drawn;
}

// A5 debug view: a small box at each chain joint (a colour per group) and a box around each collider (red), where the
// last simulate put them.
void draw_chains(ID3D11DeviceContext* ctx, const float* clip_from_game, const Model& m) {
    const phys::Rig& r = m.rig;
    if (r.last_world.size() < (size_t)r.joints * 16) return;
    const float* w = r.last_world.data();
    static const float COLOURS[6][3] = { {1, 0.8f, 0.2f}, {0.3f, 0.9f, 0.4f}, {0.3f, 0.6f, 1}, {0.9f, 0.4f, 0.9f}, {0.3f, 0.9f, 0.9f}, {1, 1, 1} };
    std::vector<DebugObject> objs;
    for (const phys::Chain& c : r.chains)
        for (int k = 0; k < c.count; k++) {
            phys::V3 p = phys::trans(*(const phys::M4*)(w + 16 * (c.first + k)));
            DebugObject o = {};
            o.model[0] = o.model[5] = o.model[10] = k == 0 ? 0.3f : 0.2f;
            o.model[12] = p.x; o.model[13] = p.y; o.model[14] = p.z; o.model[15] = 1;
            const float* col = COLOURS[c.group % 6];
            o.colour[0] = col[0]; o.colour[1] = col[1]; o.colour[2] = col[2]; o.colour[3] = 1;
            objs.push_back(o);
        }
    for (const phys::Collider& c : r.colliders) {
        const phys::M4& W = *(const phys::M4*)(w + 16 * c.joint);
        phys::V3 a = phys::point(c.a, W), b = phys::point(c.b, W), ab = b - a;
        float len = phys::length(ab);
        phys::V3 z = len > 1e-4f ? ab * (1 / len) : phys::V3{ 0, 1, 0 };
        phys::V3 x = phys::cross(z, std::fabs(z.y) < 0.9f ? phys::V3{ 0, 1, 0 } : phys::V3{ 1, 0, 0 });
        x = x * (1 / phys::length(x));
        phys::V3 y = phys::cross(z, x);
        float d = 2 * c.radius * 0.7f;   // about the capsule's cross-section, so the chains around it still show
        DebugObject o = {};
        phys::V3 rows[4] = { x * d, y * d, z * (len + d), (a + b) * 0.5f };
        for (int i = 0; i < 4; i++) { o.model[i * 4] = rows[i].x; o.model[i * 4 + 1] = rows[i].y; o.model[i * 4 + 2] = rows[i].z; }
        o.model[15] = 1;
        o.colour[0] = 0.85f; o.colour[1] = 0.15f; o.colour[2] = 0.15f; o.colour[3] = 1;
        objs.push_back(o);
    }
    draw_boxes(ctx, clip_from_game, objs.data(), (int)objs.size());
}

}  // namespace

// Registers an .fxm model to draw with ffxo_render_draw_skinned; it is loaded at its first draw (the device is only
// known then). Returns its id.
API int ffxo_render_load_model(const wchar_t* path) {
    if (!path) return -1;
    for (size_t i = 0; i < g_models.size(); i++)
        if (g_models[i].path == path) return (int)i;
    Model m;
    m.path = path;
    g_models.push_back(m);
    return (int)g_models.size() - 1;
}

// Draws model `id` skinned by `bones` (count x 16 floats, row-vector form: p_game = p_model * bones[j], blended by
// the vertex weights), with the game's currently bound targets and camera `clip_from_game`. Returns the number of
// submeshes drawn, or -1 (see ffxo_render_status).
API int ffxo_render_draw_skinned(ID3D11DeviceContext* ctx, const float* clip_from_game, int id, const float* bones, int count) {
    if (!ctx || g_failed) return -1;
    if (!g_dev && !init(ctx)) return -1;
    if (id < 0 || id >= (int)g_models.size()) return -1;
    Model& m = g_models[(size_t)id];
    if (!m.loaded) load_model(m);
    if (m.failed) return -1;
    if (count < (int)m.joints) return -1;
    ID3D11DepthStencilState* dss = scene_depth_state(ctx);
    if (!dss) { g_skipped++; return -1; }

    Saved s;
    save(ctx, s);
    // the game's character constants for the draw being replaced: our pixel shader reads its light, fog and camera
    // from them. Its pixel shader's buffer (PS slot 0) when that is an 80-bone layout, since only the pixel shader's
    // carries Light0; else its vertex shader's (VS slot 0). The rows up to 83 are the same in every layout.
    D3D11_BUFFER_DESC vd = {}, pd = {};
    if (s.vs_cb[0]) s.vs_cb[0]->GetDesc(&vd);
    if (s.ps_cb[0]) s.ps_cb[0]->GetDesc(&pd);
    bool use_ps = s.ps_cb[0] && pd.ByteWidth >= 6912 && pd.ByteWidth <= 7200;
    ID3D11Buffer* game_cb = use_ps ? s.ps_cb[0] : s.vs_cb[0];
    UINT game_size = use_ps ? pd.ByteWidth : vd.ByteWidth;
    if (!game_cb || game_size < 84 * 16) { g_no_game_constants++; restore(ctx, s); return -1; }
    float light0 = light0_mode(game_size);
    if (g_capture_wanted) {
        static const char* names[3] = { "the buffer we read", "VS slot 0", "PS slot 0" };
        snprintf(g_capture_note, sizeof g_capture_note, "captured from %s; we read the game's %s (%u bytes, Light0 %s); "
                 "its VS slot 0 holds %u bytes, its PS slot 0 %u", names[g_capture_stage], use_ps ? "PS slot 0" : "VS slot 0",
                 game_size, light0 == 0 ? "none" : light0 == 1 ? "at row 415" : "at row 415 if its direction is a unit",
                 vd.ByteWidth, pd.ByteWidth);
    }
    capture_game_constants(ctx, g_capture_stage == 1 ? s.vs_cb[0] : g_capture_stage == 2 ? s.ps_cb[0] : game_cb);
    set_common(ctx, dss);
    ctx->VSSetShader(g_skin_vs, nullptr, 0);
    ctx->PSSetShader(g_skin_ps, nullptr, 0);
    ctx->IASetInputLayout(g_skin_layout);
    UINT stride = 72, offset = 0;
    ctx->IASetVertexBuffers(0, 1, &m.vb, &stride, &offset);
    ctx->IASetIndexBuffer(m.ib, DXGI_FORMAT_R32_UINT, 0);
    ID3D11SamplerState* samplers[2] = { g_sampler, g_clamp_sampler };
    ctx->PSSetSamplers(0, 2, samplers);
    if (m.face.any()) face_step(m);
    D3D11_MAPPED_SUBRESOURCE mb;
    int drawn = 0;
    if (SUCCEEDED(ctx->Map(g_bones_cb, 0, D3D11_MAP_WRITE_DISCARD, 0, &mb))) {
        memcpy(mb.pData, bones, (size_t)m.joints * 64);
        ctx->Unmap(g_bones_cb, 0);
        ID3D11Buffer* cbs[3] = { g_skin_cb, g_bones_cb, game_cb };
        ctx->VSSetConstantBuffers(0, 2, cbs);
        ctx->PSSetConstantBuffers(0, 3, cbs);
        for (const Submesh& sm : m.subs) {
            D3D11_MAPPED_SUBRESOURCE mc;
            if (FAILED(ctx->Map(g_skin_cb, 0, D3D11_MAP_WRITE_DISCARD, 0, &mc))) break;
            SkinConstants* k = (SkinConstants*)mc.pData;
            memcpy(k->clip_from_game, clip_from_game, sizeof k->clip_from_game);
            memcpy(k->tint, sm.colour, sizeof k->tint);
            ID3D11ShaderResourceView* srv[10] = {};
            UINT has = 0;
            for (int t = 0; t < 3; t++)
                if (sm.tex[t] >= 0 && m.textures[(size_t)sm.tex[t]]) { srv[t] = m.textures[(size_t)sm.tex[t]]; has |= 1u << t; }
            k->sub[0] = sm.alpha_cutoff;
            k->sub[1] = (sm.flags & FLAG_TWO_SIDED) ? 1.f : 0.f;
            k->sub[2] = (sm.flags & FLAG_STRAND_U) ? 1.f : 0.f;
            k->sub[3] = (float)has;
            memcpy(k->p0, g_shading, sizeof k->p0);
            memcpy(k->p1, g_shading + 4, sizeof k->p1);
            k->p2[0] = light0; k->p2[1] = k->p2[2] = k->p2[3] = 0;
            memset(k->p3, 0, sizeof k->p3 + sizeof k->layer_ts + sizeof k->layer_w);
            bool face_sub = m.face.any() && (int)sm.segment == m.face.segment;
            if (face_sub) face_fill(m, k, srv + 3);
            ctx->Unmap(g_skin_cb, 0);
            ctx->PSSetShaderResources(0, face_sub ? 10 : 3, srv);
            ctx->DrawIndexed(sm.count, sm.first, 0);
            drawn++;
        }
    }
    restore(ctx, s);
    g_skinned_draws++;
    if (phys::g_settings.debug && m.rig_read && !m.rig_failed) draw_chains(ctx, clip_from_game, m);
    return drawn;
}

// A5: poses the chain joints of model `id` for this frame. `world` holds the game's joint world matrices (16 floats
// each, row-vector form, game space) for the model's game joints, with room for all `count` joints; the chains' are
// written. `clip` (16 floats) and `eye` (3) are the game's camera (either may be null). Returns the number of chain
// joints posed (0 if the model has none), or -1 (see ffxo_render_physics_status).
API int ffxo_render_simulate(int id, float* world, int count, const float* clip, const float* eye) {
    if (id < 0 || id >= (int)g_models.size() || !world) return -1;
    Model& m = g_models[(size_t)id];
    if (!m.rig_read) {
        m.rig_read = true;
        std::vector<unsigned char> d = read_file(m.path);
        std::string err;
        if (d.empty()) { m.rig_failed = true; m.rig_note = "file not found or empty"; }
        else if (!phys::parse(m.rig, d.data(), d.size(), err)) { m.rig_failed = true; m.rig_note = err; }
        else {
            char t[160];
            snprintf(t, sizeof t, "%zu chains in %zu groups, %zu colliders, %d joints (%d the game's)", m.rig.chains.size(),
                     m.rig.groups.size(), m.rig.colliders.size(), m.rig.joints, m.rig.game_joints);
            m.rig_note = t;
        }
    }
    if (m.rig_failed || count != m.rig.joints) return -1;
    LARGE_INTEGER f, c;
    QueryPerformanceFrequency(&f);
    QueryPerformanceCounter(&c);
    return phys::simulate(m.rig, world, (double)c.QuadPart / (double)f.QuadPart, clip, eye);
}

// A5 settings. For a chain setting (stiffness, damping, gravity, follow, radius, limit, wind): `group` is a group name
// (hair, hood, ...) or "all"; returns the number of chains changed. For one that applies to every chain (enabled,
// debug, wind_x, wind_y, wind_z, gust, hz, teleport, cut_distance, cut_degrees), `group` is ignored; returns 1.
// -1 for an unknown name.
API int ffxo_render_physics_set(const char* group, const char* name, float value) {
    if (!group || !name) return -1;
    phys::Settings& S = phys::g_settings;
    struct { const char* n; float* f; } globals[] = {
        { "wind_x", &S.wind.x }, { "wind_y", &S.wind.y }, { "wind_z", &S.wind.z }, { "gust", &S.gust },
        { "teleport", &S.teleport }, { "cut_distance", &S.cut_distance }, { "cut_degrees", &S.cut_degrees },
    };
    if (strcmp(name, "enabled") == 0) { S.enabled = value != 0; return 1; }
    if (strcmp(name, "debug") == 0) { S.debug = value != 0; return 1; }
    if (strcmp(name, "hz") == 0) { S.hz = value < 15 ? 15 : value > 240 ? 240 : value; return 1; }
    for (auto& g : globals) if (strcmp(name, g.n) == 0) { *g.f = value; return 1; }
    int n = -1;
    for (Model& m : g_models)
        if (m.rig_read && !m.rig_failed) {
            int k = phys::set_param(m.rig, group, name, value);
            if (k < 0) return -1;
            n = (n < 0 ? 0 : n) + k;
        }
    return n < 0 ? 0 : n;
}

// Starts every model's chains again at their animated pose (a room change, or asked for).
API void ffxo_render_physics_reset() {
    for (Model& m : g_models) m.rig.reset_asked = true;
}

// A line of text: the settings, and per model its chains, their settings and counts.
API const char* ffxo_render_physics_status() {
    static char out[3000];
    const phys::Settings& S = phys::g_settings;
    std::string s;
    char t[400];
    snprintf(t, sizeof t, "physics %s%s, %g steps/s, wind (%g, %g, %g) gust %g, restart past %g units or a camera cut of %g units / %g degrees",
             S.enabled ? "on" : "off", S.debug ? " (debug view)" : "", S.hz, S.wind.x, S.wind.y, S.wind.z, S.gust,
             S.teleport, S.cut_distance, S.cut_degrees);
    s = t;
    for (const Model& m : g_models) {
        snprintf(t, sizeof t, "; model %d: %s", (int)(&m - g_models.data()), m.rig_note.c_str());
        s += t;
        if (!m.rig_read || m.rig_failed) continue;
        const phys::Rig& r = m.rig;
        snprintf(t, sizeof t, "; %llu frames, %llu steps, %llu restarts (last: %s), %llu collider pushes, %llu swing limits, "
                 "stretch %.2f%%; ", r.frames, r.steps, r.resets, r.last_reset.c_str(), r.contacts, r.limited, r.worst_stretch * 100);
        s += t + phys::describe(r);
    }
    snprintf(out, sizeof out, "%s", s.c_str());
    return out;
}

// A6: the game is drawing segment `segment` of the actor model `id` replaces (a draw ffxo.core hides). If it is the
// model's face, the game's eye layers bound for it are copied (read back a frame or two later). Returns 1 if copied.
API int ffxo_render_face_capture(ID3D11DeviceContext* ctx, int id, int segment) {
    if (!ctx || g_failed || id < 0 || id >= (int)g_models.size()) return 0;
    if (!g_dev && !init(ctx)) return 0;
    Model& m = g_models[(size_t)id];
    if (!m.loaded) load_model(m);
    if (m.failed || !m.face.any() || segment != m.face.segment) return 0;
    face_capture(ctx, m);
    return 1;
}

// A6 settings: mirror (1 lay the game's eye frames over our face, 0 not), blink (0 only the game's, 1 ours when the
// game has not blinked for a while, 2 ours always), interval_min and interval_max (seconds between ours), duration
// (seconds). Returns 1, or -1 for an unknown name.
API int ffxo_render_face_set(const char* name, float value) {
    if (!name) return -1;
    face::Settings& S = face::g_settings;
    if (strcmp(name, "mirror") == 0) { S.mirror = value != 0; return 1; }
    if (strcmp(name, "blink") == 0) { S.blink = value < 0.5f ? 0 : value < 1.5f ? 1 : 2; return 1; }
    if (strcmp(name, "interval_min") == 0) { S.interval_min = value < 0.3f ? 0.3f : value; return 1; }
    if (strcmp(name, "interval_max") == 0) { S.interval_max = value < 0.3f ? 0.3f : value; return 1; }
    if (strcmp(name, "duration") == 0) { S.duration = value < 0.05f ? 0.05f : value > 1 ? 1 : value; return 1; }
    return -1;
}

// Forgets the game's eye textures and layers (a room change), and starts our blinks again.
API void ffxo_render_face_reset() {
    for (Model& m : g_models) m.face_reset_asked = true;
}

// A line of text: the settings, and per model with a face what the game's face draw showed and the blinks.
API const char* ffxo_render_face_status() {
    static char out[2000];
    const face::Settings& S = face::g_settings;
    static const char* BLINK[3] = { "the game's only", "ours when the game has not blinked", "ours always" };
    std::string s;
    char t[400];
    snprintf(t, sizeof t, "face: mirror %s, blinks %s, every %g-%g s for %g s", S.mirror ? "on" : "off", BLINK[S.blink],
             S.interval_min, S.interval_max, S.duration);
    s = t;
    for (const Model& m : g_models) {
        if (!m.face.any()) continue;
        snprintf(t, sizeof t, "; model %d: segment %d, %zu frames; %llu face draws (%llu without anim layers), %llu read back; "
                 "the game's face constants: %u bytes (anim layers %s)", (int)(&m - g_models.data()), m.face.segment,
                 m.face.frames.size(), m.face_draws, m.face_no_layout, m.face_reads, m.game_size,
                 m.game_size == 0 ? "?" : face::anim_block(m.game_size) >= 0 ? "there" : "not in this layout");
        s += t;
        std::string layers;
        for (int l = 0; l < face::LAYERS; l++) {
            const face::Layer& L = m.layers[l];
            if (L.weight <= 0) continue;
            char u[160];
            snprintf(u, sizeof u, "%s%d: %s %.2f at (%.4f, %.4f) size (%.4f, %.4f)", layers.empty() ? "" : ", ", l + 1,
                     L.frame >= 0 ? m.face.frames[(size_t)L.frame].name : "not one of ours", L.weight, L.translate[0],
                     L.translate[1], L.scale[0], L.scale[1]);
            layers += u;
        }
        s += "; game layers: " + (layers.empty() ? std::string("none") : layers);
        snprintf(t, sizeof t, "; eyes %s; blinks: the game's %llu, ours %llu; %zu game textures seen", face::KIND_NAMES[
                 face::game_eyes(m.face, m.layers)], m.blink.games, m.blink.ours, m.known.size());
        s += t;
    }
    snprintf(out, sizeof out, "%s", s.c_str());
    return out;
}

// Shading parameters for our models (up to 8 floats, in order): shape (0 = the game's flat light .. 1), specular,
// subsurface, hair highlights, exposure, shape by the game's key light (1) or from above the camera (0), debug view
// (0 shaded, 1 base colour, 2 material map, 3 light only, 4 normals, 5 the game's own formula, 6 facing), fog (1 on).
API void ffxo_render_set_shading(const float* p, int count) {
    for (int i = 0; i < count && i < 8; i++) g_shading[i] = p[i];
}

API int ffxo_render_get_shading(float* out, int count) {
    int n = count < 8 ? count : 8;
    for (int i = 0; i < n; i++) out[i] = g_shading[i];
    return n;
}

// Asks for a copy of the game's character constants at our next draw (read back a draw or two later).
API void ffxo_render_capture_game_constants() {
    std::lock_guard<std::mutex> lock(g_capture_lock);
    g_captured.clear();
    g_capture_wanted = true;
}

// Which of the game's buffers the next capture copies: 0 the one our shader reads (the default), 1 its VS slot 0
// constants, 2 its PS slot 0 constants.
API void ffxo_render_set_capture_stage(int stage) { g_capture_stage = stage >= 0 && stage <= 2 ? stage : 0; }

// The captured constants (floats), once they have arrived: returns how many were copied to `out` (0 = not yet).
API int ffxo_render_read_game_constants(float* out, int max_floats) {
    std::lock_guard<std::mutex> lock(g_capture_lock);
    int n = (int)g_captured.size() < max_floats ? (int)g_captured.size() : max_floats;
    if (n > 0) memcpy(out, g_captured.data(), (size_t)n * 4);
    return n;
}

// Draws `count` debug objects with the game's currently bound render target, depth buffer and viewport.
// clip_from_game: 16 floats, row-vector form (p_clip = p_game * M). Returns the number drawn, or -1 if
// nothing could be (see ffxo_render_status).
API int ffxo_render_draw(ID3D11DeviceContext* ctx, const float* clip_from_game, const DebugObject* objs, int count) {
    if (!ctx || g_failed) return -1;
    if (!g_dev && !init(ctx)) return -1;
    int drawn = draw_boxes(ctx, clip_from_game, objs, count);
    if (drawn > 0) g_draws++;
    return drawn;
}

// A line of text: "ready" or what failed, the bound targets, and counts.
API const char* ffxo_render_status() {
    static char out[2400];
    std::string models;
    for (const Model& m : g_models) {
        models += models.empty() ? "" : "; ";
        models += "model " + std::to_string(&m - g_models.data()) + ": " + m.note;
    }
    snprintf(out, sizeof out, "%s; %u box frames, %u skinned draws, %u skipped (no target or depth buffer bound), "
             "%u without the game's constants; %s%s%s%s%s",
             g_status, g_draws, g_skinned_draws, g_skipped, g_no_game_constants, g_targets[0] ? g_targets : "no draw yet",
             models.empty() ? "" : "; ", models.c_str(), g_capture_note[0] ? "; last capture: " : "", g_capture_note);
    return out;
}
