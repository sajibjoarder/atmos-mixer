# Starts the helper. Keep the window open while you use Atmos mode. Ctrl+C stops it.
Set-Location "$PSScriptRoot\helper"
& .\.venv\Scripts\python.exe main.py
