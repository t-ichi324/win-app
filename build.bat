@echo off
rem Build a standalone exe (no Python needed on the target PC) and zip it.
rem Work files stay on the local disk: installing on a network drive is very slow.
setlocal
set "SRC=%~dp0"
set "WORK=%LOCALAPPDATA%\PhotoImporterBuild"
cd /d "%SRC%"
rem Keep the edited settings file: PyInstaller recreates the output folder.
set "APPDIR=%WORK%\dist\PhotoImporter"
if not exist "%WORK%\ini-backup" mkdir "%WORK%\ini-backup"
if exist "%APPDIR%\*.ini" copy /y "%APPDIR%\*.ini" "%WORK%\ini-backup\" >nul || goto :error
if not exist "%WORK%\venv\Scripts\python.exe" python -m venv "%WORK%\venv" || goto :error
"%WORK%\venv\Scripts\python" -m pip install --quiet PySide6-Essentials pywin32 pyinstaller || goto :error
"%WORK%\venv\Scripts\python" -B -m PyInstaller --noconfirm --clean --windowed --name PhotoImporter ^
  --icon "%SRC%photo_importer\icon.ico" --add-data "%SRC%photo_importer\icon.ico;photo_importer" ^
  --workpath "%WORK%\build" --distpath "%WORK%\dist" --specpath "%WORK%" "%SRC%launcher.py" || goto :error
copy /y README.md "%WORK%\dist\PhotoImporter\" >nul || goto :error
copy /y diagnose.bat "%WORK%\dist\PhotoImporter\" >nul || goto :error
if not exist dist mkdir dist
powershell -NoProfile -Command "Compress-Archive -Force -Path (Join-Path $env:WORK 'dist\PhotoImporter') -DestinationPath 'dist\PhotoImporter.zip'" || goto :error
if exist "%WORK%\ini-backup\*.ini" copy /y "%WORK%\ini-backup\*.ini" "%APPDIR%\" >nul || goto :error
rmdir /s /q "%WORK%\ini-backup"
echo Exe: %WORK%\dist\PhotoImporter\PhotoImporter.exe
echo Zip: %SRC%dist\PhotoImporter.zip
exit /b 0
:error
echo Build failed.
exit /b 1
