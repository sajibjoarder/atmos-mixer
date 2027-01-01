# Builds atmos-out and runs its tests, using the tools bundled with Visual Studio.
$ErrorActionPreference = 'Stop'
$vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
$vs = & $vswhere -latest -prerelease -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { throw 'Visual Studio with the C++ tools was not found.' }
$tools = "$vs\Common7\IDE\CommonExtensions\Microsoft\CMake"
$cmake = "$tools\CMake\bin\cmake.exe"
$ctest = "$tools\CMake\bin\ctest.exe"
$ninja = "$tools\Ninja\ninja.exe"

# Load the compiler environment into this process only.
cmd /c "`"$vs\VC\Auxiliary\Build\vcvars64.bat`" >nul && set" | ForEach-Object {
    if ($_ -match '^([^=]+)=(.*)$') { Set-Item -Path "env:$($Matches[1])" -Value $Matches[2] }
}
$build = "$PSScriptRoot\build"
& $cmake -S $PSScriptRoot -B $build -G Ninja "-DCMAKE_MAKE_PROGRAM=$ninja" -DCMAKE_BUILD_TYPE=Release
if ($LASTEXITCODE) { exit $LASTEXITCODE }
& $cmake --build $build
if ($LASTEXITCODE) { exit $LASTEXITCODE }
& $ctest --test-dir $build --output-on-failure
exit $LASTEXITCODE
