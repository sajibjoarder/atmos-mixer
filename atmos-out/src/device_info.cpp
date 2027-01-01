#include "device_info.h"

#include <endpointvolume.h>
#include <functiondiscoverykeys_devpkey.h>
#include <winrt/Windows.Foundation.h>
#include <winrt/Windows.Media.Audio.h>

#include <cstdio>
#include <format>
#include <stdexcept>

#include "layout.h"

using Microsoft::WRL::ComPtr;

const char* const kSpatialHelp =
    "How to turn on Dolby Atmos:\n"
    "  1. Open Windows Settings > System > Sound.\n"
    "  2. Select your output device.\n"
    "  3. Under 'Spatial sound', choose a Dolby Atmos option\n"
    "     (home theater for HDMI, or headphones).\n"
    "  4. Run this program again.\n";

std::string hresultText(HRESULT hr) { return std::format("0x{:08X}", static_cast<unsigned>(hr)); }

static void check(HRESULT hr, const char* what) {
    if (FAILED(hr)) throw std::runtime_error(std::format("{} failed ({})", what, hresultText(hr)));
}

static std::string toUtf8(const wchar_t* s) {
    const int n = WideCharToMultiByte(CP_UTF8, 0, s, -1, nullptr, 0, nullptr, nullptr);
    if (n <= 1) return {};
    std::string out(static_cast<size_t>(n), '\0');
    WideCharToMultiByte(CP_UTF8, 0, s, -1, out.data(), n, nullptr, nullptr);
    out.pop_back();
    return out;
}

static void readSpatialFormat(SpatialDevice& d) {
    using namespace winrt::Windows::Media::Audio;
    try {
        const std::wstring path = L"\\\\?\\SWD#MMDEVAPI#" + d.id + L"#{e6327cad-dcec-4949-ae8a-991e976a79d2}";
        const auto active = SpatialAudioDeviceConfiguration::GetForDeviceId(path).ActiveSpatialAudioFormat();
        using F = SpatialAudioFormatSubtype;
        d.atmos = true;
        if (active == F::DolbyAtmosForHomeTheater()) d.spatialFormat = "Dolby Atmos for Home Theater";
        else if (active == F::DolbyAtmosForHeadphones()) d.spatialFormat = "Dolby Atmos for Headphones";
        else if (active == F::DolbyAtmosForSpeakers()) d.spatialFormat = "Dolby Atmos for Speakers";
        else {
            d.atmos = false;
            const bool off = active.empty() || active == L"{00000000-0000-0000-0000-000000000000}";
            d.spatialFormat = off ? "off"
                            : active == F::WindowsSonic() ? "Windows Sonic"
                                                          : "other: " + winrt::to_string(active);
        }
    } catch (const winrt::hresult_error& e) {
        d.atmos = false;
        d.spatialFormat = "unknown (" + hresultText(e.code()) + ")";
    }
}

SpatialDevice openDefaultDevice() {
    SpatialDevice d;
    ComPtr<IMMDeviceEnumerator> devices;
    check(CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL, IID_PPV_ARGS(&devices)),
          "Opening the Windows audio system");
    HRESULT hr = devices->GetDefaultAudioEndpoint(eRender, eConsole, &d.device);
    if (FAILED(hr)) throw std::runtime_error("No default output device was found.");

    LPWSTR id = nullptr;
    check(d.device->GetId(&id), "Reading the device ID");
    d.id = id;
    CoTaskMemFree(id);

    ComPtr<IPropertyStore> props;
    check(d.device->OpenPropertyStore(STGM_READ, &props), "Reading device properties");
    PROPVARIANT name;
    PropVariantInit(&name);
    if (SUCCEEDED(props->GetValue(PKEY_Device_FriendlyName, &name)) && name.vt == VT_LPWSTR) d.name = toUtf8(name.pwszVal);
    PropVariantClear(&name);

    check(d.device->Activate(__uuidof(ISpatialAudioClient), CLSCTX_INPROC_SERVER, nullptr,
                             reinterpret_cast<void**>(d.client.GetAddressOf())),
          "Opening spatial audio");
    check(d.client->GetNativeStaticObjectTypeMask(&d.nativeMask), "Reading the channel mask");
    check(d.client->GetMaxDynamicObjectCount(&d.maxObjects), "Reading the object limit");
    readSpatialFormat(d);
    return d;
}

void printInfo(const SpatialDevice& d) {
    std::printf("Output device:    %s\n", d.name.c_str());
    std::printf("Spatial format:   %s\n", d.spatialFormat.c_str());
    std::printf("Dynamic objects:  %u\n", d.maxObjects);
    std::printf("Channel mask:     0x%X\n", static_cast<unsigned>(d.nativeMask));

    ComPtr<IAudioEndpointVolume> volume;
    if (SUCCEEDED(d.device->Activate(__uuidof(IAudioEndpointVolume), CLSCTX_ALL, nullptr,
                                     reinterpret_cast<void**>(volume.GetAddressOf())))) {
        float level = 0;
        BOOL muted = FALSE;
        if (SUCCEEDED(volume->GetMasterVolumeLevelScalar(&level)) && SUCCEEDED(volume->GetMute(&muted)))
            std::printf("Windows volume:   %.0f%%%s\n", level * 100, muted ? " (MUTED)" : "");
    }

    ComPtr<IAudioFormatEnumerator> formats;
    UINT32 count = 0;
    if (SUCCEEDED(d.client->GetSupportedAudioObjectFormatEnumerator(&formats))) formats->GetCount(&count);
    for (UINT32 i = 0; i < count; ++i) {
        WAVEFORMATEX* f = nullptr;
        UINT32 frames = 0;
        if (FAILED(formats->GetFormat(i, &f)) || !f) continue;
        d.client->GetMaxFrameCount(f, &frames);
        std::printf("Object format:    %lu Hz, %u-bit%s, %u channel, up to %u frames per pass\n", f->nSamplesPerSec,
                    f->wBitsPerSample, f->wFormatTag == WAVE_FORMAT_IEEE_FLOAT ? " float" : "", f->nChannels, frames);
    }

    std::printf("\n #  Bed channel       Native      x      y      z  (+x right, +y up, -z front)\n");
    for (int i = 0; i < kBedChannels; ++i) {
        float x = 0, y = 0, z = 0;
        const bool native = (d.nativeMask & kBed[i].type) != 0;
        const HRESULT hr = d.client->GetStaticObjectPosition(kBed[i].type, &x, &y, &z);
        std::printf("%2d  %-17s %-6s", i, kBed[i].name, native ? "yes" : "no");
        if (SUCCEEDED(hr)) std::printf(" %6.2f %6.2f %6.2f\n", x, y, z);
        else std::printf("  position not available (%s)\n", hresultText(hr).c_str());
    }
    std::printf("\nNote: this describes the spatial format, not your real speakers.\n");
    if (!d.atmos) std::printf("\nDolby Atmos is not active on this device.\n%s", kSpatialHelp);
}
