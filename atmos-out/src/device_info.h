#pragma once
#include <windows.h>
#include <mmdeviceapi.h>
#include <spatialaudioclient.h>
#include <wrl/client.h>

#include <string>

struct SpatialDevice {
    Microsoft::WRL::ComPtr<IMMDevice> device;
    Microsoft::WRL::ComPtr<ISpatialAudioClient> client;
    std::wstring id;
    std::string name;
    std::string spatialFormat;  // "off" when no spatial format is active
    bool atmos = false;
    UINT32 maxObjects = 0;
    AudioObjectType nativeMask = AudioObjectType_None;
};

// Throws std::runtime_error with a message meant for the user.
SpatialDevice openDefaultDevice();
void printInfo(const SpatialDevice& d);
std::string hresultText(HRESULT hr);
extern const char* const kSpatialHelp;
