@echo off
REM muse-win-harness: one-command .exe build (run on Windows, in the repo root).
REM Requires Python 3.11+ with the `py` launcher.
REM NOTE: PyInstaller cannot cross-build a Windows .exe from Linux,
REM so this must run on the Windows PC, not in the Linux VM.

py -m pip install --upgrade pip
py -m pip install .[build]
py -m PyInstaller muse-windows-harness.spec

echo.
echo Built: dist\muse-win-harness.exe
