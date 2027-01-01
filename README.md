# atmos-mixer

Turns the music playing on YouTube or YouTube Music into a live 3D mix. An AI model on your graphics card separates the sound into instruments, and each one is placed around you: vocals in front, other instruments at the sides, behind and above. The result plays through Windows spatial sound, for example on a soundbar or receiver with height channels.

Nothing is downloaded from the video sites, and no sound leaves your computer. This is an early personal project, tested on one PC.

## How it works

```
YouTube tab -> Chrome plugin -> helper (Python, AI on the GPU) -> atmos-out (C++) -> Windows spatial sound
```

- `extension/`: Chrome plugin (TypeScript, Manifest V3). Captures the tab's sound, delays the picture to match, and shows a live map of the instruments.
- `helper/`: separates the sound with [Demucs](https://pypi.org/project/demucs/) and mixes it in 3D.
- `atmos-out/`: plays a 7.1.4 bed and up to 20 moving objects with `ISpatialAudioClient`.

Waiting for the AI delays the sound by about 2.3 seconds. The plugin delays the picture by the same time.

| Version | What you hear | Delay |
|---|---|---|
| 3D mix | instruments around you | about 2.3 s |
| 3D mix Plus | the same mix, with more sound for the AI to work with | about 4.8 s |
| Simple surround | the stereo sound on more speakers, without AI | as the 3D mix used last |
| Original stereo | front speakers only | as the 3D mix used last |

## Requirements

- Windows 11 and Chrome 116 or newer
- An NVIDIA graphics card (developed on an RTX 5070)
- A sound output with a spatial format turned on in Windows, such as Dolby Atmos for Home Theater
- To build: Visual Studio with C++, and Node.js
- 12 GB of free disk space during setup

## Build and install

In PowerShell, from this folder:

```powershell
powershell -ExecutionPolicy Bypass -File atmos-out\build.ps1
cd extension
npm install
npm run build
```

1. Open `chrome://extensions`, turn on **Developer mode**, click **Load unpacked** and choose `extension\dist`.
2. Click the plugin, then **Install**, and follow the page. It downloads a small setup file that you run once. Setup fetches Python, PyTorch and the AI model (up to 3.5 GB) into `%LOCALAPPDATA%\atmos-mixer`. No administrator rights are needed.
3. Play a song, click the plugin and turn on 3D sound.

**Uninstall the helper** in the plugin removes everything that setup added.

To change the mix, edit `helper/mix.toml`, build the plugin again, reload it, and click **Update** in the plugin.

## Tests

```powershell
cd extension; npm test
cd ..\helper
uv venv .venv --python 3.12
uv pip install --index-strategy unsafe-best-match -r requirements.txt
.venv\Scripts\python.exe -m pytest -q
```

`atmos-out\build.ps1` runs the C++ tests.

## Known limits

- Captions and the progress bar are not delayed, so they run ahead of the picture.
- Full screen, theatre mode, ads and YouTube Music are not fully tested.
- Copy-protected video cannot be delayed.

## Licences

Demucs is MIT licensed. The licence of its pretrained model weights is disputed, so check it before any commercial use. The weights are not part of this repository.

This project is not affiliated with YouTube, Google or Dolby. Their names are trademarks of their owners.
