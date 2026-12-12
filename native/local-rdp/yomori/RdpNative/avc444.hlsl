// AVC444 B1–B9 layout from MS-RDPEGFX, with FreeRDP 3.32.0's RGB conversion.
Texture2D<float> SourceY : register(t0);
Texture2D<float2> SourceUV : register(t1);
Texture2D<float4> SurfaceYuv : register(t2);

cbuffer Update : register(b0)
{
    int FrameWidth;
    int CodecVersion;
    int Stage;
    int Padding;
    int2 RectOrigin;
    int2 RectSize;
};

float4 VSMain(uint vertex : SV_VertexID) : SV_Position
{
    float2 corner = float2((vertex << 1) & 2, vertex & 2);
    return float4(corner * float2(2, -2) + float2(-1, 1), 0, 1);
}

float2 auxiliaryChroma(int2 p, float2 previous)
{
    int2 local = p - RectOrigin;
    if (CodecVersion == 1)
    {
        if (!(local.y & 1))
            return SourceUV.Load(int3(p / 2, 0));

        int row = (local.y / 16) * 16 + (local.y % 16) / 2;
        float u = row < RectSize.y ? SourceY.Load(int3(p.x, RectOrigin.y + row, 0)) : previous.x;
        float v = row + 8 < RectSize.y ? SourceY.Load(int3(p.x, RectOrigin.y + row + 8, 0)) : previous.y;
        return float2(u, v);
    }

    if (local.x & 1)
    {
        float u = SourceY.Load(int3(p.x / 2, p.y, 0));
        float v = SourceY.Load(int3(p.x / 2 + FrameWidth / 2, p.y, 0));
        return float2(u, v);
    }

    float2 left = SourceUV.Load(int3(p.x / 4, p.y / 2, 0));
    float2 right = SourceUV.Load(int3(p.x / 4 + FrameWidth / 4, p.y / 2, 0));
    return local.x & 2 ? float2(left.y, right.y) : float2(left.x, right.x);
}

float4 PSMain(float4 position : SV_Position) : SV_Target
{
    int2 p = int2(position.xy);
    if (Stage == 0)
        return float4(SourceY.Load(int3(p, 0)), SourceUV.Load(int3(p / 2, 0)), 1);

    float3 yuv = SurfaceYuv.Load(int3(p, 0)).xyz;
    int2 local = p - RectOrigin;
    if (Stage == 1)
    {
        if ((local.x & 1) || (local.y & 1))
            yuv.yz = auxiliaryChroma(p, yuv.yz);
        return float4(yuv, 1);
    }

    int2 uv = int2(round(yuv.yz * 255));
    if (!(local.x & 1) && !(local.y & 1))
    {
        float2 other = SurfaceYuv.Load(int3(p + int2(1, 0), 0)).yz +
                       SurfaceYuv.Load(int3(p + int2(0, 1), 0)).yz +
                       SurfaceYuv.Load(int3(p + int2(1, 1), 0)).yz;
        int2 restored = clamp(4 * uv - int2(round(other * 255)), 0, 255);
        uv.x = abs(restored.x - uv.x) < 30 ? uv.x : restored.x;
        uv.y = abs(restored.y - uv.y) < 30 ? uv.y : restored.y;
    }

    int y = int(round(yuv.x * 255));
    int2 chroma = uv - 128;
    int3 rgb = (256 * y + int3(403 * chroma.y, -48 * chroma.x - 120 * chroma.y,
                              475 * chroma.x)) >> 8;
    return float4(clamp(rgb, 0, 255) / 255.0, 1.0);
}
