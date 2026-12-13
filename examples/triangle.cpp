// Generate a private smoke-test capture from scratch with RenderDoc's in-app API.
// Compile against the RenderDoc SDK header. No window, swap chain or external assets.
#include <windows.h>
#include <d3d11.h>
#include <d3dcompiler.h>
#include <cstdio>
#include <cstring>
#include <cstdlib>
#include <renderdoc_app.h>

static void check(HRESULT result) {
    if (FAILED(result)) {
        std::fprintf(stderr, "D3D error 0x%08lx\n", (unsigned long)result);
        std::exit(1);
    }
}

static ID3DBlob *compile(const char *entry, const char *profile) {
    const char *hlsl = R"(
float4 vertex(uint i : SV_VertexID) : SV_Position {
    float2 xy[3] = {float2(-.75,-.75), float2(0,.75), float2(.75,-.75)};
    return float4(xy[i], 0.5, 1);
}
float4 clipped(uint i : SV_VertexID) : SV_Position {
    float4 pos = vertex(i);
    pos.x += 2.0 * pos.w; // Deliberate bug: every vertex passes the right clip plane.
    return pos;
}
float4 pixel() : SV_Target { return float4(.05,.8,.65,1); }
)";
    ID3DBlob *code = nullptr;
    check(D3DCompile(hlsl, std::strlen(hlsl), "triangle.hlsl", nullptr, nullptr,
                     entry, profile, D3DCOMPILE_DEBUG, 0, &code, nullptr));
    return code;
}

int main(int argc, char **argv) {
    if (argc != 2) {
        std::fprintf(stderr, "Usage: triangle.exe ABSOLUTE_PATH_TO_RENDERDOC_DLL\n");
        return 1;
    }
    HMODULE dll = LoadLibraryA(argv[1]);
    if (!dll) return 2;
    auto get = reinterpret_cast<pRENDERDOC_GetAPI>(GetProcAddress(dll, "RENDERDOC_GetAPI"));
    RENDERDOC_API_1_4_1 *rd = nullptr;
    if (!get || !get(eRENDERDOC_API_Version_1_4_1, reinterpret_cast<void **>(&rd))) return 3;
    rd->SetCaptureFilePathTemplate("triangle");

    ID3D11Device *dev = nullptr;
    ID3D11DeviceContext *ctx = nullptr;
    check(D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr, 0, nullptr, 0,
                            D3D11_SDK_VERSION, &dev, nullptr, &ctx));
    D3D11_TEXTURE2D_DESC desc = {};
    desc.Width = desc.Height = 256;
    desc.MipLevels = desc.ArraySize = desc.SampleDesc.Count = 1;
    desc.Format = DXGI_FORMAT_R8G8B8A8_UNORM;
    desc.BindFlags = D3D11_BIND_RENDER_TARGET;
    ID3D11Texture2D *tex = nullptr;
    ID3D11RenderTargetView *view = nullptr;
    check(dev->CreateTexture2D(&desc, nullptr, &tex));
    check(dev->CreateRenderTargetView(tex, nullptr, &view));
    ID3DBlob *vsCode = compile("vertex", "vs_5_0"), *psCode = compile("pixel", "ps_5_0");
    ID3D11VertexShader *vs = nullptr, *offscreen = nullptr;
    ID3DBlob *badCode = compile("clipped", "vs_5_0");
    check(dev->CreateVertexShader(badCode->GetBufferPointer(), badCode->GetBufferSize(), nullptr, &offscreen));
    badCode->Release();
    ID3D11PixelShader *ps = nullptr;
    check(dev->CreateVertexShader(vsCode->GetBufferPointer(), vsCode->GetBufferSize(), nullptr, &vs));
    check(dev->CreatePixelShader(psCode->GetBufferPointer(), psCode->GetBufferSize(), nullptr, &ps));
    vsCode->Release();
    psCode->Release();

    rd->StartFrameCapture(dev, nullptr);
    D3D11_VIEWPORT viewport = {0, 0, 256, 256, 0, 1};
    ctx->RSSetViewports(1, &viewport);
    ctx->OMSetRenderTargets(1, &view, nullptr);
    const float clear[] = {.02f, .04f, .08f, 1.f};
    ctx->ClearRenderTargetView(view, clear);
    ctx->VSSetShader(vs, nullptr, 0);
    ctx->PSSetShader(ps, nullptr, 0);
    ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    ctx->Draw(3, 0);
    ctx->VSSetShader(offscreen, nullptr, 0);
    ctx->Draw(3, 0);
    bool saved = rd->EndFrameCapture(dev, nullptr) != 0;
    ctx->ClearState();
    ps->Release();
    vs->Release();
    offscreen->Release();
    view->Release();
    tex->Release();
    ctx->Release();
    dev->Release();
    return saved ? 0 : 4;
}
