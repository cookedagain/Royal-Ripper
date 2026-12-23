@echo off
setlocal
cd /d "%~dp0"
rem RoyalRipper-bat-version: 1.4.5
rem ---- finish an update a power cut interrupted --------------------------------
rem An update's file copy runs after the app has closed. If it was cut short (a
rem power cut, a locked file), the staged tree is still there: prepare unpacks
rem the zip to bin\.app-update\new, whose RoyalRipper\ folder is what the update
rem bat copies over this one - re-run that same copy before Python starts, so
rem the app always wakes up to a whole install. The staged tree alone is the
rem sign: an install updated from 1.4.1 leaves no pending marker (that prepare
rem predates it). The app itself then says "finished" and tidies the marker and
rem the staging away.
rem A roll-back (Tools > Install a different version) stages an OLDER tree on
rem purpose. A leftover of it must never overwrite the install on a later
rem start, so the rescue copies only when the staged VERSION is at least this
rem install's (equal: the new root files already landed), or the roll-back
rem marker names the staged version as the chosen target; a strictly older
rem leftover is deleted instead.
rem A rescue copy would replace this very RoyalRipper.bat while cmd is still reading
rem it, so the copy runs in a helper bat in %TEMP%: this launcher starts the helper
rem and exits at once; the helper robocopies the staged tree (RoyalRipper.bat
rem included), starts the freshly copied launcher with the same arguments, and
rem deletes itself. RR_RESCUE_DONE tells that fresh launcher not to rescue again.
if defined RR_RESCUE_DONE goto :launcher
if exist "bin\.app-update\new\RoyalRipper\" goto :finish_staged_update
:launcher
rem Royal Ripper launcher. The first run sets everything up by itself:
rem  - uses this PC's Python if it has one with Tk, otherwise downloads a portable Python
rem    into bin\python (nothing gets installed on the PC, so it travels on a USB stick)
rem  - the app then downloads yt-dlp, ffmpeg and the other tools into bin
rem "RoyalRipper.bat setup" only does the Python part (build_exe.bat uses that).

rem ---- pinned downloads ---------------------------------------------------------
rem When you update one of these, update the version in its URL, the tag and the hash
rem together. They are env vars so the PowerShell below reads them without any quoting.
rem   PYTHON_INSTALLER_SHA256 is the SHA-256 of the exact installer file at
rem   PYTHON_INSTALLER_URL. Check it yourself after downloading that file by hand:
rem   powershell -Command "Get-FileHash python-3.12.10-amd64.exe -Algorithm SHA256"
rem   (the python.org release page for 3.12.10 also links a Sigstore signature and a
rem   GPG signature for the installer).
set "PYTHON_INSTALLER_URL=https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe"
set "PYTHON_INSTALLER_SHA256=67b5635e80ea51072b87941312d00ec8927c4db9ba18938f7ad2d27b328b95fb"
rem   PYBS_TAG pins the python-build-standalone release the portable Python comes from;
rem   its SHA256SUMS file is fetched from the SAME tag, so the checksum can't be swapped
rem   without changing this tag too.
set "PYBS_TAG=20261201"

if /i "%~1"=="setup" goto setup
rem Old Rip Pack scripts expect an "Extractors" folder: point it at bin (no admin needed).
if not exist "Extractors" mklink /J "Extractors" "bin" >nul 2>nul
for %%e in (yt-dlp-iView-beta.exe yt-dlp-modified.exe) do (
  if exist "bin\engines\%%e" if not exist "bin\%%e" mklink /H "bin\%%e" "bin\engines\%%e" >nul 2>nul
)
if not exist "RoyalRipper.exe" goto runpy
if not exist "royalripper.py" goto runexe

rem A RoyalRipper.exe built from an older royalripper.py would keep running the old version after an
rem update, so compare the two and rebuild the exe once when they differ.
set "PYVER="
set "EXEVER="
for /f "tokens=3" %%v in ('findstr /b /c:"VERSION = " "royalripper.py"') do set "PYVER=%%~v"
if exist "bin\.exe-version" set /p EXEVER=<"bin\.exe-version"
if "%PYVER%"=="%EXEVER%" goto runexe
echo.
echo Royal Ripper was updated to v%PYVER% - rebuilding RoyalRipper.exe to match.
echo This happens once and takes a few minutes. Please wait ...
echo.
call :findpython
if not defined PY call :getpython
if not defined PY call :nopython
if errorlevel 1 exit /b 1
%PY% royalripper.py --build
if errorlevel 1 goto rebuild_failed
:runexe
start "" "RoyalRipper.exe"
exit /b 0

:rebuild_failed
echo.
echo Couldn't rebuild RoyalRipper.exe - starting v%PYVER% without it this time.
timeout /t 5 >nul
goto runpy_found

:runpy
call :findpython
if not defined PYW call :getpython
if not defined PYW call :nopython
if errorlevel 1 exit /b 1
:runpy_found
start "" %PYW% "royalripper.py"
exit /b 0

:setup
call :findpython
if not defined PY call :getpython
if not defined PY call :nopython
if errorlevel 1 exit /b 1
exit /b 0

:nopython
echo.
echo Couldn't set up Python automatically. Check your internet connection.
choice /c RIQ /n /m "Press [R] to try the download again, [I] to install Python on this PC, or [Q] to quit: "
if errorlevel 3 exit /b 1
if errorlevel 2 goto installpython
call :getpython
if not defined PY goto nopython
exit /b 0

:installpython
echo.
echo Downloading the Python installer from python.org ...
powershell -NoProfile -Command "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; $o=$env:TEMP+'\python-setup.exe'; Invoke-WebRequest -Uri $env:PYTHON_INSTALLER_URL -OutFile $o -UseBasicParsing"
if errorlevel 1 goto installpython_fail
rem Only install the exact file the pin was made from: a changed installer is deleted.
powershell -NoProfile -Command "$g=(Get-FileHash ($env:TEMP+'\python-setup.exe') -Algorithm SHA256).Hash.ToLower(); if ($g -ne $env:PYTHON_INSTALLER_SHA256) { Write-Host ('  the installer''s SHA-256 (' + $g + ') doesn''t match the pinned one - deleting it.'); exit 1 }"
if errorlevel 1 (
  del "%TEMP%\python-setup.exe" >nul 2>nul
  echo The Python installer downloaded doesn't match the SHA-256 pinned in this script, so it
  echo wasn't run. Get it by hand from https://www.python.org/downloads/ if you trust it.
  goto installpython_fail
)
echo Installing Python for the current user (no admin needed, takes about a minute) ...
start /wait "" "%TEMP%\python-setup.exe" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0
if errorlevel 1 goto installpython_fail
del "%TEMP%\python-setup.exe" >nul 2>nul
set "SYSPY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not exist "%SYSPY%" goto installpython_fail
"%SYSPY%" -c "import tkinter" >nul 2>nul
if errorlevel 1 goto installpython_fail
set "PY=%SYSPY%"
set "PYW=%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
echo Python is installed and ready.
exit /b 0

:installpython_fail
del "%TEMP%\python-setup.exe" >nul 2>nul
echo.
echo Installing Python didn't work. You can install it yourself from
echo https://www.python.org/downloads/ (keep "tcl/tk" ticked), then run this again.
exit /b 1

:findpython
set "PY="
set "PYW="
if exist "bin\python\python.exe" goto usebundled
where py >nul 2>nul
if errorlevel 1 goto trypython
py -3 -c "import tkinter" >nul 2>nul
if errorlevel 1 goto trypython
set "PY=py -3"
set "PYW=pyw -3"
exit /b 0
:trypython
where python >nul 2>nul
if errorlevel 1 exit /b 0
python -c "import tkinter" >nul 2>nul
if errorlevel 1 exit /b 0
set "PY=python"
set "PYW=pythonw"
exit /b 0
:usebundled
set "PY=bin\python\python.exe"
set "PYW=bin\python\pythonw.exe"
if not exist "bin\python\pythonw.exe" set "PYW=bin\python\python.exe"
exit /b 0

:getpython
echo First run: downloading a portable Python into bin\python (about 30 MB) ...
if not exist "bin" mkdir "bin"
powershell -NoProfile -Command "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; $h=@{'User-Agent'='RoyalRipper'}; $r=Invoke-RestMethod -Uri ('https://api.github.com/repos/astral-sh/python-build-standalone/releases/tags/' + $env:PYBS_TAG) -Headers $h; $a=$r.assets | Where-Object { $_.name -match '^cpython-3\.12\.\d+\+\d+-x86_64-pc-windows-msvc-install_only\.tar\.gz$' } | Select-Object -First 1; if (-not $a) { throw 'no Windows build for this pinned release' }; Write-Host ('  ' + $a.name); Invoke-WebRequest -Uri $a.browser_download_url -OutFile 'bin\python.tar.gz' -UseBasicParsing -Headers $h; $sf=Join-Path $env:TEMP 'rr-py-SHA256SUMS'; Invoke-WebRequest -Uri ('https://github.com/astral-sh/python-build-standalone/releases/download/'+$env:PYBS_TAG+'/SHA256SUMS') -OutFile $sf -UseBasicParsing -Headers $h; $l=(Get-Content $sf) | Where-Object { $_ -like ('*'+$a.name) } | Select-Object -First 1; Remove-Item $sf -ErrorAction SilentlyContinue; if ($l) { $w=($l.Trim() -split '\s+')[0].ToLower() } elseif ($a.digest) { $w=($a.digest -split ':')[-1].ToLower() } else { throw 'the Python release lists no checksum for this file' }; $g=(Get-FileHash 'bin\python.tar.gz' -Algorithm SHA256).Hash.ToLower(); if ($g -ne $w) { throw 'the downloaded Python does not match the release checksum' }; Write-Host '  Python download SHA-256 verified.'"
if errorlevel 1 goto getpython_fail
tar -xzf "bin\python.tar.gz" -C "bin"
if errorlevel 1 goto getpython_fail
del "bin\python.tar.gz" >nul 2>nul
"bin\python\python.exe" -c "import tkinter" >nul 2>nul
if errorlevel 1 goto getpython_fail
echo Python is ready.
goto usebundled
:getpython_fail
del "bin\python.tar.gz" >nul 2>nul
echo Downloading Python failed.
exit /b 1

:finish_staged_update
set "CURVER="
set "STAGEDVER="
for /f "tokens=3" %%v in ('findstr /b /c:"VERSION = " "royalripper.py" 2^>nul') do set "CURVER=%%~v"
for /f "tokens=3" %%v in ('findstr /b /c:"VERSION = " "bin\.app-update\new\RoyalRipper\royalripper.py" 2^>nul') do set "STAGEDVER=%%~v"
if not defined STAGEDVER goto :rescue_copy
if not defined CURVER goto :rescue_copy
call :version_at_least "%STAGEDVER%" "%CURVER%"
if not errorlevel 1 goto :rescue_copy
if not exist "bin\.app-update\rollback.json" goto :rescue_stale
findstr /m /c:"\"version\": \"%STAGEDVER%\"" "bin\.app-update\rollback.json" >nul 2>nul
if not errorlevel 1 goto :rescue_copy
:rescue_stale
rd /s /q "bin\.app-update\new\RoyalRipper" >nul 2>nul
if exist "bin\.app-update\rollback.json" del /q "bin\.app-update\rollback.json" >nul 2>nul
goto :launcher
:rescue_copy
set "RR_RESCUE_HELPER=%TEMP%\RoyalRipper-rescue-%RANDOM%%RANDOM%.bat"
> "%RR_RESCUE_HELPER%" echo @echo off
>> "%RR_RESCUE_HELPER%" echo set "RR_RESCUE_DONE=1"
>> "%RR_RESCUE_HELPER%" echo cd /d "%~dp0"
>> "%RR_RESCUE_HELPER%" echo robocopy "bin\.app-update\new\RoyalRipper" "." /E /R:5 /W:2 /NFL /NDL /NJH /NJS /NP ^>nul
>> "%RR_RESCUE_HELPER%" echo if errorlevel 8 echo Couldn't finish the interrupted update copy - the next start tries again.
>> "%RR_RESCUE_HELPER%" echo call "%~dp0RoyalRipper.bat" %*
>> "%RR_RESCUE_HELPER%" echo (goto^) 2^>nul ^& del "%%~f0"
start "" /b cmd /c call "%RR_RESCUE_HELPER%" & exit /b 0

:version_at_least
setlocal
set "A=%~1"
set "B=%~2"
set "A1=0"
set "A2=0"
set "A3=0"
set "B1=0"
set "B2=0"
set "B3=0"
for /f "tokens=1,2,3 delims=." %%a in ("%A%") do (
  if not "%%a"=="" set "A1=%%a"
  if not "%%b"=="" set "A2=%%b"
  if not "%%c"=="" set "A3=%%c"
)
for /f "tokens=1,2,3 delims=." %%a in ("%B%") do (
  if not "%%a"=="" set "B1=%%a"
  if not "%%b"=="" set "B2=%%b"
  if not "%%c"=="" set "B3=%%c"
)
if %A1% GTR %B1% (endlocal & exit /b 0)
if %A1% LSS %B1% (endlocal & exit /b 1)
if %A2% GTR %B2% (endlocal & exit /b 0)
if %A2% LSS %B2% (endlocal & exit /b 1)
if %A3% GTR %B3% (endlocal & exit /b 0)
if %A3% LSS %B3% (endlocal & exit /b 1)
endlocal & exit /b 0
