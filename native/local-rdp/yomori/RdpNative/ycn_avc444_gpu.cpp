#include "ycn_avc444_gpu.h"
#include "avc444_shader.h"

#include <freerdp/gdi/region.h>
#include <algorithm>
#include <atomic>
#include <cstdio>
#include <cstring>
#include <memory>
#include <mutex>
#include <new>
#include <d3d11_4.h>
#include <d3dcompiler.h>
#include <dxgi1_2.h>
#include <wrl/client.h>

using Microsoft::WRL::ComPtr;

namespace
{
void check(HRESULT result)
{
    if (FAILED(result))
        throw result;
}

bool coversDesktop(const RECTANGLE_16* rects, UINT count, UINT width, UINT height)
{
    REGION16 coverage;
    region16_init(&coverage);
    const RECTANGLE_16 desktop{0, 0, static_cast<UINT16>(width), static_cast<UINT16>(height)};
    bool valid = true;
    for (UINT i = 0; i < count && valid; ++i)
        valid = region16_union_rect(&coverage, &coverage, &rects[i]);
    valid = valid && region16_intersect_rect(&coverage, &coverage, &desktop);
    UINT32 regions = 0;
    const RECTANGLE_16* bounds = region16_rects(&coverage, &regions);
    const bool full = valid && regions == 1 && bounds && bounds->left == 0 && bounds->top == 0 &&
        bounds->right == width && bounds->bottom == height;
    region16_uninit(&coverage);
    return full;
}

ComPtr<ID3DBlob> compile(const char* entry, const char* target)
{
    ComPtr<ID3DBlob> code;
    check(D3DCompile(Avc444Shader, sizeof(Avc444Shader) - 1, "avc444.hlsl", nullptr, nullptr,
                     entry, target, D3DCOMPILE_ENABLE_STRICTNESS, 0, &code, nullptr));
    return code;
}

struct Target
{
    ComPtr<ID3D11Texture2D> texture;
    ComPtr<ID3D11RenderTargetView> view;
};

struct Constants
{
    int width, version, pass, padding;
    int left, top, rectWidth, rectHeight;
};

class Avc444Surface
{
public:
    Avc444Surface(ID3D11Device* device, UINT width, UINT height, UINT codec)
        : device_(device), width_(width), height_(height), codec_(codec)
    {
        device_->GetImmediateContext(&context_);
        ComPtr<ID3D11Multithread> multithread;
        check(context_.As(&multithread));
        multithread->SetMultithreadProtected(TRUE);

        const auto vs = compile("VSMain", "vs_5_0");
        const auto ps = compile("PSMain", "ps_5_0");
        check(device_->CreateVertexShader(vs->GetBufferPointer(), vs->GetBufferSize(), nullptr, &vs_));
        check(device_->CreatePixelShader(ps->GetBufferPointer(), ps->GetBufferSize(), nullptr, &ps_));

        D3D11_BUFFER_DESC constants{};
        constants.ByteWidth = sizeof(Constants);
        constants.Usage = D3D11_USAGE_DEFAULT;
        constants.BindFlags = D3D11_BIND_CONSTANT_BUFFER;
        check(device_->CreateBuffer(&constants, nullptr, &constants_));

        D3D11_RASTERIZER_DESC raster{};
        raster.FillMode = D3D11_FILL_SOLID;
        raster.CullMode = D3D11_CULL_NONE;
        raster.DepthClipEnable = TRUE;
        raster.ScissorEnable = TRUE;
        check(device_->CreateRasterizerState(&raster, &raster_));

        yuv_ = createTarget(DXGI_FORMAT_R8G8B8A8_UNORM, D3D11_BIND_SHADER_RESOURCE);
        check(device_->CreateShaderResourceView(yuv_.texture.Get(), nullptr, &yuvView_));
        scratch_ = createTarget(DXGI_FORMAT_R8G8B8A8_UNORM, 0);
        output_ = createTarget(DXGI_FORMAT_B8G8R8A8_UNORM, 0);
        published_ = createTexture(DXGI_FORMAT_B8G8R8A8_UNORM, 0);
    }

    bool matches(ID3D11Device* device, UINT width, UINT height, UINT codec) const
    {
        return device == device_.Get() && width == width_ && height == height_ && codec == codec_;
    }

    void update(ID3D11Texture2D* decoder, UINT slice, UINT frameWidth, UINT frameHeight,
                BOOL chroma, const RECTANGLE_16* rects, UINT count, char* error, size_t errorSize)
    {
        D3D11_TEXTURE2D_DESC desc{};
        decoder->GetDesc(&desc);
        const UINT packedWidth = (width_ + 31) & ~31u;
        const UINT surfaceWidth = (width_ + 15) & ~15u;
        const UINT surfaceHeight = (height_ + 15) & ~15u;
        if (desc.Format != DXGI_FORMAT_NV12 || desc.MipLevels != 1 || slice >= desc.ArraySize ||
            frameWidth < width_ || frameHeight < height_ || desc.Width < frameWidth ||
            desc.Height < frameHeight || (chroma && codec_ == 15 && frameWidth < packedWidth))
        {
            std::snprintf(error, errorSize, "texture format=%u slice=%u frame=%ux%u size=%ux%u",
                          static_cast<unsigned>(desc.Format), slice, frameWidth, frameHeight,
                          desc.Width, desc.Height);
            throw E_INVALIDARG;
        }

        for (UINT i = 0; i < count; ++i)
        {
            const auto& rect = rects[i];
            const UINT alignment = chroma && codec_ == 15 ? 4 : 2;
            if (rect.left >= rect.right || rect.top >= rect.bottom || rect.right > surfaceWidth ||
                rect.bottom > surfaceHeight || rect.right > frameWidth || rect.bottom > frameHeight ||
                rect.left % alignment || (rect.right < width_ && rect.right % alignment) ||
                rect.top % 2 || (rect.bottom < height_ && rect.bottom % 2))
            {
                std::snprintf(error, errorSize, "rectangle=%u,%u,%u,%u chroma=%d",
                              unsigned(rect.left), unsigned(rect.top), unsigned(rect.right),
                              unsigned(rect.bottom), chroma);
                throw E_INVALIDARG;
            }
        }

        // Decoder array textures cannot generally be bound as plane SRVs. Copy the
        // slice once per bitstream into a reusable NV12 texture on the same device.
        if (!source_ || desc.Width != sourceWidth_ || desc.Height != sourceHeight_)
        {
            source_.Reset();
            sourceY_.Reset();
            sourceUv_.Reset();
            sourceWidth_ = desc.Width;
            sourceHeight_ = desc.Height;
            desc.ArraySize = 1;
            desc.Usage = D3D11_USAGE_DEFAULT;
            desc.BindFlags = D3D11_BIND_SHADER_RESOURCE;
            desc.CPUAccessFlags = 0;
            desc.MiscFlags = 0;
            check(device_->CreateTexture2D(&desc, nullptr, &source_));
            D3D11_SHADER_RESOURCE_VIEW_DESC view{};
            view.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
            view.Texture2D.MipLevels = 1;
            view.Format = DXGI_FORMAT_R8_UNORM;
            check(device_->CreateShaderResourceView(source_.Get(), &view, &sourceY_));
            view.Format = DXGI_FORMAT_R8G8_UNORM;
            check(device_->CreateShaderResourceView(source_.Get(), &view, &sourceUv_));
        }
        context_->CopySubresourceRegion(source_.Get(), 0, 0, 0, 0, decoder, slice, nullptr);

        for (UINT i = 0; i < count; ++i)
        {
            const auto& region = rects[i];
            if (region.left >= width_ || region.top >= height_)
                continue;
            const D3D11_RECT rect{region.left, region.top, region.right, region.bottom};
            if (!chroma)
                draw(rect, packedWidth, 0, yuv_.view.Get(), nullptr);
            else
            {
                draw(rect, packedWidth, 1, scratch_.view.Get(), yuvView_.Get());
                const D3D11_BOX box{region.left, region.top, 0,
                                    (std::min<UINT>)(region.right, width_),
                                    (std::min<UINT>)(region.bottom, height_), 1};
                context_->CopySubresourceRegion(yuv_.texture.Get(), 0, box.left, box.top, 0,
                                                scratch_.texture.Get(), 0, &box);
            }
            draw(rect, packedWidth, 2, output_.view.Get(), yuvView_.Get());
        }
        check(device_->GetDeviceRemovedReason());
    }

    void publish()
    {
        context_->CopyResource(published_.Get(), output_.texture.Get());
        check(device_->GetDeviceRemovedReason());
    }

    void copy(BYTE* pixels, UINT stride)
    {
        D3D11_TEXTURE2D_DESC desc{};
        published_->GetDesc(&desc);
        desc.Usage = D3D11_USAGE_STAGING;
        desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        ComPtr<ID3D11Texture2D> staging;
        check(device_->CreateTexture2D(&desc, nullptr, &staging));
        context_->CopyResource(staging.Get(), published_.Get());
        D3D11_MAPPED_SUBRESOURCE map{};
        check(context_->Map(staging.Get(), 0, D3D11_MAP_READ, 0, &map));
        for (UINT row = 0; row < height_; ++row)
            memcpy(pixels + size_t(row) * stride, static_cast<const BYTE*>(map.pData) +
                   size_t(row) * map.RowPitch, size_t(width_) * 4);
        context_->Unmap(staging.Get(), 0);
    }

    ID3D11Device* device() const { return device_.Get(); }
    ID3D11DeviceContext* context() const { return context_.Get(); }
    ID3D11Texture2D* published() const { return published_.Get(); }
    UINT width() const { return width_; }
    UINT height() const { return height_; }

private:
    ComPtr<ID3D11Texture2D> createTexture(DXGI_FORMAT format, UINT bind) const
    {
        D3D11_TEXTURE2D_DESC desc{};
        desc.Width = width_;
        desc.Height = height_;
        desc.MipLevels = 1;
        desc.ArraySize = 1;
        desc.Format = format;
        desc.SampleDesc.Count = 1;
        desc.BindFlags = bind;
        ComPtr<ID3D11Texture2D> texture;
        check(device_->CreateTexture2D(&desc, nullptr, &texture));
        return texture;
    }

    Target createTarget(DXGI_FORMAT format, UINT bind) const
    {
        Target target;
        target.texture = createTexture(format, D3D11_BIND_RENDER_TARGET | bind);
        check(device_->CreateRenderTargetView(target.texture.Get(), nullptr, &target.view));
        return target;
    }

    void draw(const D3D11_RECT& rect, UINT packedWidth, int pass, ID3D11RenderTargetView* target,
              ID3D11ShaderResourceView* state)
    {
        const Constants data{static_cast<int>(packedWidth), codec_ == 15 ? 2 : 1, pass, 0,
                             rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top};
        const D3D11_VIEWPORT viewport{0, 0, float(width_), float(height_), 0, 1};
        ID3D11ShaderResourceView* views[]{sourceY_.Get(), sourceUv_.Get(), state};
        context_->UpdateSubresource(constants_.Get(), 0, nullptr, &data, 0, 0);
        context_->RSSetState(raster_.Get());
        context_->RSSetViewports(1, &viewport);
        context_->RSSetScissorRects(1, &rect);
        context_->OMSetRenderTargets(1, &target, nullptr);
        context_->VSSetShader(vs_.Get(), nullptr, 0);
        context_->PSSetShader(ps_.Get(), nullptr, 0);
        context_->PSSetConstantBuffers(0, 1, constants_.GetAddressOf());
        context_->PSSetShaderResources(0, 3, views);
        context_->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        context_->Draw(3, 0);
        context_->OMSetRenderTargets(0, nullptr, nullptr);
        ID3D11ShaderResourceView* empty[3]{};
        context_->PSSetShaderResources(0, 3, empty);
    }

    ComPtr<ID3D11Device> device_;
    ComPtr<ID3D11DeviceContext> context_;
    UINT width_, height_, codec_;
    UINT sourceWidth_ = 0, sourceHeight_ = 0;
    ComPtr<ID3D11VertexShader> vs_;
    ComPtr<ID3D11PixelShader> ps_;
    ComPtr<ID3D11Buffer> constants_;
    ComPtr<ID3D11RasterizerState> raster_;
    ComPtr<ID3D11Texture2D> source_, published_;
    ComPtr<ID3D11ShaderResourceView> sourceY_, sourceUv_, yuvView_;
    Target yuv_, scratch_, output_;
};

struct Presenter
{
    explicit Presenter(const Avc444Surface& surface)
        : device(surface.device()), width(surface.width()), height(surface.height())
    {
        ComPtr<IDXGIDevice> dxgi;
        check(device.As(&dxgi));
        ComPtr<IDXGIAdapter> adapter;
        check(dxgi->GetAdapter(&adapter));
        ComPtr<IDXGIFactory2> factory;
        check(adapter->GetParent(IID_PPV_ARGS(&factory)));
        DXGI_SWAP_CHAIN_DESC1 desc{};
        desc.Width = width;
        desc.Height = height;
        desc.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
        desc.SampleDesc.Count = 1;
        desc.BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT;
        desc.BufferCount = 2;
        desc.Scaling = DXGI_SCALING_STRETCH;
        desc.SwapEffect = DXGI_SWAP_EFFECT_FLIP_SEQUENTIAL;
        desc.AlphaMode = DXGI_ALPHA_MODE_IGNORE;
        check(factory->CreateSwapChainForComposition(device.Get(), &desc, nullptr, &chain));
    }

    ComPtr<ID3D11Device> device;
    ComPtr<IDXGISwapChain1> chain;
    UINT width, height;
};
}

struct YcnAvc444Gpu
{
    std::atomic<unsigned> refs{1};
    std::mutex mutex;
    std::unique_ptr<Avc444Surface> surface;
    bool enabled = true;
    bool published = false;
    bool refreshRequested = false;
    char updateError[96]{};
};

YcnAvc444Gpu* ycn_avc444_gpu_new()
{
    return new (std::nothrow) YcnAvc444Gpu;
}

void ycn_avc444_gpu_retain(YcnAvc444Gpu* gpu)
{
    if (gpu)
        ++gpu->refs;
}

void ycn_avc444_gpu_release(YcnAvc444Gpu* gpu)
{
    if (gpu && --gpu->refs == 0)
        delete gpu;
}

void ycn_avc444_gpu_reset(YcnAvc444Gpu* gpu)
{
    if (!gpu)
        return;
    const std::lock_guard lock(gpu->mutex);
    gpu->surface.reset();
    gpu->published = false;
    gpu->enabled = true;
    gpu->refreshRequested = false;
}

void ycn_avc444_gpu_disable(YcnAvc444Gpu* gpu)
{
    const std::lock_guard lock(gpu->mutex);
    gpu->enabled = false;
}

void ycn_avc444_gpu_finish_fallback(YcnAvc444Gpu* gpu)
{
    const std::lock_guard lock(gpu->mutex);
    gpu->published = false;
    gpu->surface.reset();
}

BOOL ycn_avc444_gpu_active(YcnAvc444Gpu* gpu)
{
    if (!gpu)
        return FALSE;
    const std::lock_guard lock(gpu->mutex);
    return gpu->published;
}

BOOL ycn_avc444_gpu_enabled(YcnAvc444Gpu* gpu)
{
    if (!gpu)
        return FALSE;
    const std::lock_guard lock(gpu->mutex);
    return gpu->enabled;
}

BOOL ycn_avc444_gpu_take_refresh(YcnAvc444Gpu* gpu)
{
    if (!gpu)
        return FALSE;
    const std::lock_guard lock(gpu->mutex);
    if (gpu->enabled || !gpu->published || gpu->refreshRequested)
        return FALSE;
    gpu->refreshRequested = true;
    return TRUE;
}

BOOL ycn_avc444_gpu_update(YcnAvc444Gpu* gpu, void* texture, UINT32 slice,
                          UINT32 frameWidth, UINT32 frameHeight, UINT32 width, UINT32 height,
                          UINT32 codec, BOOL chroma, const RECTANGLE_16* rects, UINT32 count)
{
    const std::lock_guard lock(gpu->mutex);
    gpu->updateError[0] = 0;
    if (!gpu->enabled || !texture || !rects || !count)
    {
        std::snprintf(gpu->updateError, sizeof(gpu->updateError), "update unavailable rects=%u", count);
        return FALSE;
    }

    try
    {
        auto* decoder = static_cast<ID3D11Texture2D*>(texture);
        ComPtr<ID3D11Device> device;
        decoder->GetDevice(&device);
        if (!gpu->surface)
        {
            if (chroma || !coversDesktop(rects, count, width, height))
            {
                std::snprintf(gpu->updateError, sizeof(gpu->updateError), "waiting for full luma update");
                return FALSE;
            }
            gpu->surface = std::make_unique<Avc444Surface>(device.Get(), width, height, codec);
        }
        if (!gpu->surface->matches(device.Get(), width, height, codec))
        {
            std::snprintf(gpu->updateError, sizeof(gpu->updateError), "device, dimensions or codec changed");
            return FALSE;
        }
        gpu->surface->update(decoder, slice, frameWidth, frameHeight, chroma, rects, count,
                             gpu->updateError, sizeof(gpu->updateError));
        return TRUE;
    }
    catch (HRESULT result)
    {
        if (!gpu->updateError[0])
            std::snprintf(gpu->updateError, sizeof(gpu->updateError), "D3D11 error=0x%08lX",
                          static_cast<unsigned long>(result));
        gpu->enabled = false;
        return FALSE;
    }
    catch (...)
    {
        gpu->enabled = false;
        return FALSE;
    }
}

void ycn_avc444_gpu_update_error(YcnAvc444Gpu* gpu, char* error, size_t size)
{
    const std::lock_guard lock(gpu->mutex);
    strncpy_s(error, size, gpu->updateError, _TRUNCATE);
}

BOOL ycn_avc444_gpu_publish(YcnAvc444Gpu* gpu)
{
    const std::lock_guard lock(gpu->mutex);
    if (!gpu->enabled || !gpu->surface)
        return FALSE;
    try
    {
        gpu->surface->publish();
        gpu->published = true;
        return TRUE;
    }
    catch (...)
    {
        gpu->enabled = false;
        return FALSE;
    }
}

BOOL ycn_avc444_gpu_copy(YcnAvc444Gpu* gpu, BYTE* pixels, UINT32 stride, UINT32 width, UINT32 height)
{
    const std::lock_guard lock(gpu->mutex);
    if (!gpu->published || !gpu->surface || !pixels || gpu->surface->width() != width ||
        gpu->surface->height() != height || stride / 4 < width)
        return FALSE;
    try
    {
        gpu->surface->copy(pixels, stride);
        return TRUE;
    }
    catch (...)
    {
        return FALSE;
    }
}

int ycn_avc444_gpu_present(YcnAvc444Gpu* gpu, void** presenter, void** swapChain,
                           UINT32* width, UINT32* height)
{
    const std::unique_lock lock(gpu->mutex, std::try_to_lock);
    if (!lock.owns_lock())
        return 2;
    if (!gpu->published)
        return 0;
    if (!gpu->enabled)
        return 2;

    try
    {
        const auto& surface = *gpu->surface;
        auto* current = static_cast<Presenter*>(*presenter);
        if (!current || current->device.Get() != surface.device() ||
            current->width != surface.width() || current->height != surface.height())
        {
            auto replacement = std::make_unique<Presenter>(surface);
            delete current;
            current = replacement.release();
            *presenter = current;
        }
        ComPtr<ID3D11Texture2D> backBuffer;
        check(current->chain->GetBuffer(0, IID_PPV_ARGS(&backBuffer)));
        surface.context()->CopyResource(backBuffer.Get(), surface.published());
        const HRESULT result = current->chain->Present(0, DXGI_PRESENT_DO_NOT_WAIT);
        if (result == DXGI_ERROR_WAS_STILL_DRAWING)
            return 2;
        check(result);
        *swapChain = current->chain.Get();
        *width = surface.width();
        *height = surface.height();
        return 1;
    }
    catch (...)
    {
        gpu->enabled = false;
        return -1;
    }
}

void ycn_avc444_gpu_free_presenter(void* presenter)
{
    delete static_cast<Presenter*>(presenter);
}
