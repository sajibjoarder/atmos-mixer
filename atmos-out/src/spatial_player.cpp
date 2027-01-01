#include "spatial_player.h"

#include <avrt.h>
#include <wrl/implements.h>

#include <algorithm>
#include <cstring>
#include <format>
#include <stdexcept>
#include <thread>

#include "bed_pan.h"

using Microsoft::WRL::ComPtr;

namespace {

struct Event {
    HANDLE h = CreateEventW(nullptr, FALSE, FALSE, nullptr);
    Event() {
        if (!h) throw std::runtime_error("Could not create an audio event.");
    }
    ~Event() { CloseHandle(h); }
    Event(const Event&) = delete;
    Event& operator=(const Event&) = delete;
};

// Sets a flag when the default output changes.
class DefaultDeviceWatcher
    : public Microsoft::WRL::RuntimeClass<Microsoft::WRL::RuntimeClassFlags<Microsoft::WRL::ClassicCom>, IMMNotificationClient> {
public:
    std::atomic<bool> changed{false};
    STDMETHODIMP OnDefaultDeviceChanged(EDataFlow flow, ERole role, LPCWSTR) override {
        if (flow == eRender && role == eConsole) changed = true;
        return S_OK;
    }
    STDMETHODIMP OnDeviceStateChanged(LPCWSTR, DWORD) override { return S_OK; }
    STDMETHODIMP OnDeviceAdded(LPCWSTR) override { return S_OK; }
    STDMETHODIMP OnDeviceRemoved(LPCWSTR) override { return S_OK; }
    STDMETHODIMP OnPropertyValueChanged(LPCWSTR, const PROPERTYKEY) override { return S_OK; }
};

struct WatcherRegistration {
    ComPtr<IMMDeviceEnumerator> devices;
    ComPtr<DefaultDeviceWatcher> watcher = Microsoft::WRL::Make<DefaultDeviceWatcher>();
    bool registered = false;
    WatcherRegistration() {
        if (watcher && SUCCEEDED(CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL, IID_PPV_ARGS(&devices))))
            registered = SUCCEEDED(devices->RegisterEndpointNotificationCallback(watcher.Get()));
        if (!registered) throw std::runtime_error("Could not watch for output device changes.");
    }
    ~WatcherRegistration() { devices->UnregisterEndpointNotificationCallback(watcher.Get()); }
};

bool deviceLost(HRESULT hr) {
    return hr == AUDCLNT_E_DEVICE_INVALIDATED || hr == AUDCLNT_E_RESOURCES_INVALIDATED ||
           hr == AUDCLNT_E_SERVICE_NOT_RUNNING || hr == SPTLAUDCLNT_E_RESOURCES_INVALIDATED || hr == SPTLAUDCLNT_E_DESTROYED;
}

struct Shared {
    std::atomic<bool> quit{false};
    std::atomic<bool> done{false};
    std::atomic<HRESULT> error{S_OK};
};

void renderLoop(ISpatialAudioObjectRenderStream* stream, HANDLE event, ComPtr<ISpatialAudioObject>* bed,
                ComPtr<ISpatialAudioObject>* objects, int objectCount, AudioSource& source, Shared& shared, PlayStats& stats) {
    DWORD task = 0;
    const HANDLE priority = AvSetMmThreadCharacteristicsW(L"Pro Audio", &task);
    LARGE_INTEGER frequency, begin, end;
    QueryPerformanceFrequency(&frequency);
    HRESULT hr = S_OK;
    int waits = 0;
    static float scratch[kMaxObjects][kMaxPassFrames];  // one player at a time
    float onDevice[kMaxObjects]{};
    for (int i = 0; i < objectCount; ++i) onDevice[i] = objects[i] ? 1.0f : 0.0f;

    while (!shared.quit) {
        if (WaitForSingleObject(event, 100) != WAIT_OBJECT_0) {
            ++stats.timeouts;
            if (++waits >= 20) { hr = AUDCLNT_E_DEVICE_INVALIDATED; break; }  // silent for 2 s: reopen
            continue;
        }
        waits = 0;
        QueryPerformanceCounter(&begin);

        UINT32 available = 0, frames = 0;
        if (FAILED(hr = stream->BeginUpdatingAudioObjects(&available, &frames))) break;

        frames = std::min<UINT32>(frames, kMaxPassFrames);
        RenderBlock block;
        block.frames = static_cast<int>(frames);
        auto fetch = [&](ISpatialAudioObject* object) -> float* {
            BYTE* data = nullptr;
            UINT32 bytes = 0;
            if (!object || FAILED(object->GetBuffer(&data, &bytes)) || bytes < frames * sizeof(float)) return nullptr;
            std::memset(data, 0, bytes);
            return reinterpret_cast<float*>(data);
        };
        bool complete = true;
        for (int i = 0; i < kBedChannels; ++i) complete &= (block.bed[i] = fetch(bed[i].Get())) != nullptr;
        float* device[kMaxObjects]{};
        for (int i = 0; i < objectCount; ++i) {
            if (!objects[i] && available > 0 && stats.passes % 64 == 0 &&
                SUCCEEDED(stream->ActivateSpatialAudioObject(AudioObjectType_Dynamic, &objects[i])))
                --available;
            BOOL active = FALSE;
            if (objects[i] && (FAILED(objects[i]->IsActive(&active)) || !active)) objects[i].Reset();
            device[i] = fetch(objects[i].Get());
            if (!device[i]) { objects[i].Reset(); onDevice[i] = 0; }
            std::memset(scratch[i], 0, frames * sizeof(float));
            block.object[i] = scratch[i];
        }

        if (complete) {
            source.render(block);
            for (int i = 0; i < objectCount; ++i) {
                // Move between device object and bed over one pass, so the change is not heard as a click.
                const float start = onDevice[i], target = device[i] ? 1.0f : 0.0f;
                if (device[i])
                    for (UINT32 f = 0; f < frames; ++f)
                        device[i][f] = scratch[i][f] * (start + (target - start) * static_cast<float>(f + 1) / static_cast<float>(frames));
                if (start < 1.0f || !device[i]) {
                    addToBed(scratch[i], block.position[i], 1.0f - start, 1.0f - target, block);
                    ++stats.objectsInBed;
                }
                onDevice[i] = target;
                if (!device[i]) continue;
                objects[i]->SetPosition(block.position[i].x, block.position[i].y, block.position[i].z);
                objects[i]->SetVolume(1.0f);
            }
        }
        if (FAILED(hr = stream->EndUpdatingAudioObjects())) break;
        if (!complete) { hr = SPTLAUDCLNT_E_RESOURCES_INVALIDATED; break; }

        QueryPerformanceCounter(&end);
        stats.longestPassMs = std::max(stats.longestPassMs, 1000.0 * static_cast<double>(end.QuadPart - begin.QuadPart) /
                                                                static_cast<double>(frequency.QuadPart));
        ++stats.passes;
        stats.frames += frames;
        if (source.finished()) break;
    }
    shared.error = hr;
    if (priority) AvRevertMmThreadCharacteristics(priority);
    shared.done = true;
}

}  // namespace

PlayResult play(SpatialDevice& device, AudioSource& source, const std::atomic<bool>& stop, PlayStats& stats,
                void (*onTick)(void*), void* context) {
    WAVEFORMATEX format{};
    format.wFormatTag = WAVE_FORMAT_IEEE_FLOAT;
    format.nChannels = 1;
    format.nSamplesPerSec = kSampleRate;
    format.wBitsPerSample = 32;
    format.nBlockAlign = 4;
    format.nAvgBytesPerSec = kSampleRate * 4;

    const int wanted = std::min(source.objectCount(), kMaxObjects);
    const UINT32 usable = std::min<UINT32>(static_cast<UINT32>(wanted), device.maxObjects);

    Event event;
    SpatialAudioObjectRenderStreamActivationParams params{};
    params.ObjectFormat = &format;
    params.StaticObjectTypeMask = bedMask();
    params.MinDynamicObjectCount = 0;
    params.MaxDynamicObjectCount = usable;
    params.Category = AudioCategory_Media;
    params.EventHandle = event.h;
    PROPVARIANT blob;
    PropVariantInit(&blob);
    blob.vt = VT_BLOB;
    blob.blob.cbSize = sizeof(params);
    blob.blob.pBlobData = reinterpret_cast<BYTE*>(&params);

    ComPtr<ISpatialAudioObjectRenderStream> stream;
    HRESULT hr = device.client->ActivateSpatialAudioStream(&blob, IID_PPV_ARGS(&stream));
    if (deviceLost(hr)) return PlayResult::DeviceChanged;
    if (FAILED(hr))
        throw std::runtime_error(std::format("Windows could not start the spatial stream ({}).\n{}", hresultText(hr), kSpatialHelp));

    ComPtr<ISpatialAudioObject> bed[kBedChannels], objects[kMaxObjects];
    for (int i = 0; i < kBedChannels; ++i)
        if (FAILED(hr = stream->ActivateSpatialAudioObject(kBed[i].type, &bed[i])))
            throw std::runtime_error(std::format("Could not open bed channel '{}' ({}).", kBed[i].name, hresultText(hr)));
    for (UINT32 i = 0; i < usable; ++i)
        if (FAILED(stream->ActivateSpatialAudioObject(AudioObjectType_Dynamic, &objects[i]))) break;  // the rest use the bed

    WatcherRegistration watch;

    if (FAILED(hr = stream->Start())) throw std::runtime_error("Could not start playback (" + hresultText(hr) + ").");
    Shared shared;
    std::thread audio(renderLoop, stream.Get(), event.h, bed, objects, wanted, std::ref(source), std::ref(shared), std::ref(stats));
    while (!shared.done && !stop && !watch.watcher->changed) {
        onTick(context);
        Sleep(20);
    }
    shared.quit = true;
    audio.join();
    onTick(context);
    stream->Stop();
    stream->Reset();

    if (stop) return PlayResult::Stopped;
    if (watch.watcher->changed || deviceLost(shared.error)) return PlayResult::DeviceChanged;
    if (FAILED(shared.error)) throw std::runtime_error("Playback stopped with an error (" + hresultText(shared.error) + ").");
    return PlayResult::Finished;
}
