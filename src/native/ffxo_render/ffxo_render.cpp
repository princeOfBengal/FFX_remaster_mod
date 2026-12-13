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

#include <d3d11.h>
#include <d3dcompiler.h>
#include <cstdio>
#include <cstring>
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

// Our skinned models: the vertex is the .fxm one (56 bytes). bones[j] = inverse bind x world, row-vector form.
const char* SKINNED_SHADER = R"(
cbuffer C : register(b0) {
    row_major float4x4 clip_from_game;
    row_major float4x4 model;   // unused
    float4 colour;
};
cbuffer B : register(b1) {
    row_major float4x4 bones[256];
};
struct VI { float3 p : POSITION; float3 n : NORMAL; float2 uv : TEXCOORD0; uint4 j : BLENDINDICES; float4 w : BLENDWEIGHT; };
struct VO { float4 p : SV_Position; float3 n : NORMAL; };
VO vs(VI i) {
    float4x4 m = bones[i.j.x] * i.w.x + bones[i.j.y] * i.w.y + bones[i.j.z] * i.w.z + bones[i.j.w] * i.w.w;
    VO o;
    float4 g = mul(float4(i.p, 1), m);
    o.p = mul(g, clip_from_game);
    o.n = mul(float4(i.n, 0), m).xyz;
    return o;
}
float4 ps(VO i, bool front : SV_IsFrontFace) : SV_Target {
    float3 n = normalize(i.n);
    float l = 0.35 + 0.65 * abs(dot(n, normalize(float3(0.4, -0.8, 0.45))));   // two-sided (hair cards)
    return float4(colour.rgb * l, 1);
}
)";

struct Constants {
    float clip_from_game[16];
    float model[16];
    float colour[4];
};

const int MAX_BONES = 256;

struct Vertex { float p[3], n[3]; };

// ---- .fxm models (layout: tools/render/fxm.py)
struct Submesh { UINT first, count, segment; float colour[4]; };
struct Model {
    std::wstring path;
    bool loaded = false, failed = false;
    std::string note = "not loaded yet";
    UINT joints = 0, vertices = 0, indices = 0;
    std::vector<Submesh> subs;
    ID3D11Buffer* vb = nullptr;
    ID3D11Buffer* ib = nullptr;
};
std::vector<Model> g_models;
ID3D11VertexShader* g_skin_vs;
ID3D11PixelShader*  g_skin_ps;
ID3D11InputLayout*  g_skin_layout;
ID3D11Buffer*       g_bones_cb;
unsigned            g_skinned_draws;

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
        { "TEXCOORD",     0, DXGI_FORMAT_R32G32_FLOAT,       0, 24, D3D11_INPUT_PER_VERTEX_DATA, 0 },
        { "BLENDINDICES", 0, DXGI_FORMAT_R16G16B16A16_UINT,  0, 32, D3D11_INPUT_PER_VERTEX_DATA, 0 },
        { "BLENDWEIGHT",  0, DXGI_FORMAT_R32G32B32A32_FLOAT, 0, 40, D3D11_INPUT_PER_VERTEX_DATA, 0 },
    };
    if (SUCCEEDED(hr)) hr = g_dev->CreateInputLayout(sel, 5, vsb->GetBufferPointer(), vsb->GetBufferSize(), &g_skin_layout);
    release(vsb); release(psb);
    D3D11_BUFFER_DESC cbd = {};
    cbd.Usage = D3D11_USAGE_DYNAMIC; cbd.CPUAccessFlags = D3D11_CPU_ACCESS_WRITE;
    cbd.ByteWidth = MAX_BONES * 64; cbd.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
    if (SUCCEEDED(hr)) hr = g_dev->CreateBuffer(&cbd, nullptr, &g_bones_cb);
    if (FAILED(hr)) return fail("skinned shader objects", hr);
    snprintf(g_status, sizeof g_status, "ready");
    return true;
}

// Reads an .fxm file and creates its GPU buffers (CPU copies are dropped right after).
bool load_model(Model& m) {
    m.loaded = true;
    FILE* f = nullptr;
    if (_wfopen_s(&f, m.path.c_str(), L"rb") != 0 || !f) { m.failed = true; m.note = "file not found"; return false; }
    std::vector<unsigned char> d;
    fseek(f, 0, SEEK_END); long n = ftell(f); fseek(f, 0, SEEK_SET);
    if (n > 0) { d.resize((size_t)n); if (fread(d.data(), 1, (size_t)n, f) != (size_t)n) d.clear(); }
    fclose(f);
    struct Header { char magic[4]; UINT version, joints, vertices, indices, submeshes, r0, r1; };
    const size_t JOINT = 32 + 4 + 64, SUB = 28, VERT = 56;
    if (d.size() < sizeof(Header)) { m.failed = true; m.note = "file too short"; return false; }
    Header h; memcpy(&h, d.data(), sizeof h);
    if (memcmp(h.magic, "FXM1", 4) != 0 || h.version != 1) { m.failed = true; m.note = "not an FXM1 file"; return false; }
    size_t sub_at = sizeof h + h.joints * JOINT, vert_at = sub_at + h.submeshes * SUB, idx_at = vert_at + (size_t)h.vertices * VERT;
    if (idx_at + (size_t)h.indices * 4 != d.size()) { m.failed = true; m.note = "size does not match its header"; return false; }
    if (h.joints > MAX_BONES) { m.failed = true; m.note = "more than 256 joints"; return false; }
    m.joints = h.joints; m.vertices = h.vertices; m.indices = h.indices;
    for (UINT i = 0; i < h.submeshes; i++) {
        Submesh s; memcpy(&s, d.data() + sub_at + i * SUB, SUB);
        m.subs.push_back(s);
    }
    D3D11_BUFFER_DESC bd = {};
    D3D11_SUBRESOURCE_DATA sd = {};
    bd.Usage = D3D11_USAGE_IMMUTABLE;
    bd.ByteWidth = h.vertices * (UINT)VERT; bd.BindFlags = D3D11_BIND_VERTEX_BUFFER; sd.pSysMem = d.data() + vert_at;
    HRESULT hr = g_dev->CreateBuffer(&bd, &sd, &m.vb);
    bd.ByteWidth = h.indices * 4; bd.BindFlags = D3D11_BIND_INDEX_BUFFER; sd.pSysMem = d.data() + idx_at;
    if (SUCCEEDED(hr)) hr = g_dev->CreateBuffer(&bd, &sd, &m.ib);
    if (FAILED(hr)) { m.failed = true; m.note = "buffers could not be made"; return false; }
    char t[160];
    snprintf(t, sizeof t, "%u joints, %u vertices, %u triangles, %u submeshes", h.joints, h.vertices, h.indices / 3, h.submeshes);
    m.note = t;
    return true;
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
    ID3D11Buffer* vs_cb[2]; ID3D11Buffer* ps_cb;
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
    c->PSGetConstantBuffers(0, 1, &s.ps_cb);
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
    c->PSSetConstantBuffers(0, 1, &s.ps_cb); release(s.ps_cb);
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
    set_common(ctx, dss);
    ctx->VSSetShader(g_skin_vs, nullptr, 0);
    ctx->PSSetShader(g_skin_ps, nullptr, 0);
    ctx->IASetInputLayout(g_skin_layout);
    UINT stride = 56, offset = 0;
    ctx->IASetVertexBuffers(0, 1, &m.vb, &stride, &offset);
    ctx->IASetIndexBuffer(m.ib, DXGI_FORMAT_R32_UINT, 0);
    D3D11_MAPPED_SUBRESOURCE mb;
    int drawn = 0;
    if (SUCCEEDED(ctx->Map(g_bones_cb, 0, D3D11_MAP_WRITE_DISCARD, 0, &mb))) {
        memcpy(mb.pData, bones, (size_t)m.joints * 64);
        ctx->Unmap(g_bones_cb, 0);
        ID3D11Buffer* cbs[2] = { g_cb, g_bones_cb };
        ctx->VSSetConstantBuffers(0, 2, cbs);
        ctx->PSSetConstantBuffers(0, 1, &g_cb);
        for (const Submesh& sm : m.subs) {
            D3D11_MAPPED_SUBRESOURCE mc;
            if (FAILED(ctx->Map(g_cb, 0, D3D11_MAP_WRITE_DISCARD, 0, &mc))) break;
            Constants* k = (Constants*)mc.pData;
            memcpy(k->clip_from_game, clip_from_game, sizeof k->clip_from_game);
            memset(k->model, 0, sizeof k->model);
            memcpy(k->colour, sm.colour, sizeof k->colour);
            ctx->Unmap(g_cb, 0);
            ctx->DrawIndexed(sm.count, sm.first, 0);
            drawn++;
        }
    }
    restore(ctx, s);
    g_skinned_draws++;
    return drawn;
}

// Draws `count` debug objects with the game's currently bound render target, depth buffer and viewport.
// clip_from_game: 16 floats, row-vector form (p_clip = p_game * M). Returns the number drawn, or -1 if
// nothing could be (see ffxo_render_status).
API int ffxo_render_draw(ID3D11DeviceContext* ctx, const float* clip_from_game, const DebugObject* objs, int count) {
    if (!ctx || g_failed) return -1;
    if (!g_dev && !init(ctx)) return -1;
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
    g_draws++;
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
    snprintf(out, sizeof out, "%s; %u box frames, %u skinned draws, %u skipped (no target or depth buffer bound); %s%s%s",
             g_status, g_draws, g_skinned_draws, g_skipped, g_targets[0] ? g_targets : "no draw yet",
             models.empty() ? "" : "; ", models.c_str());
    return out;
}
