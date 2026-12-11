@echo off
setlocal
cd /d "%~dp0"
title Royal Ripper - antivirus fix
rem RoyalRipper-bat-version: 1.3.2

rem ============================================================================
rem  Royal Ripper - antivirus false-positive fix
rem  Adds a narrow Windows Defender exception for RoyalRipper.exe ONLY (the
rem  file, not the whole folder). It never turns the antivirus off.
rem  Safe to run more than once. Undo it with:  RoyalRipper-AV-fix.bat remove
rem  If your antivirus still flags Royal Ripper, you can report the false
rem  positive to Microsoft at https://www.microsoft.com/wdsi/filesubmission
rem ============================================================================

set "EXE=%~dp0RoyalRipper.exe"
if not exist "%EXE%" (
  echo.
  echo  RoyalRipper.exe was not found next to this script.
  echo  Put this script in the SAME FOLDER as RoyalRipper.exe and run it again.
  echo.
  pause
  exit /b 1
)

rem The paths travel to PowerShell as environment variables, so a folder name
rem with an apostrophe (or any other quote) can't break the command.
set "RR_EXE=%EXE%"
set "RR_DIR=%~dp0"

if /i "%~1"=="remove" goto remove

echo.
echo  Royal Ripper - antivirus fix
echo  ============================
echo.
echo  This tells your antivirus to trust ONLY this file:
echo    %EXE%
echo  Nothing else changes. Your antivirus stays fully on.
echo.

rem ---- show the file's fingerprint, so it can be checked against the original
echo  Fingerprint (SHA-256) of this copy of RoyalRipper.exe:
echo.
certutil -hashfile "%EXE%" SHA256 | findstr /v /c:"SHA256" /c:"certutil" /c:"^$"
echo.
echo  If you were given a fingerprint for Royal Ripper, compare it with the one
echo  above. If they differ, this copy is not the one it should be - do not
echo  exclude it; get a fresh copy instead.
echo.

rem ---- need administrator rights to talk to Windows Defender
net session >nul 2>nul
if errorlevel 1 (
  echo  Asking for administrator permission once, to add the exception ...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b 0
)

rem ---- Windows Defender present and running?
sc query WinDefend | find /i "RUNNING" >nul 2>nul
if errorlevel 1 goto otherav

echo  Adding the Windows Defender exception ...
powershell -NoProfile -Command "try { Add-MpPreference -ExclusionPath $env:RR_EXE -ErrorAction Stop; Add-MpPreference -ExclusionProcess $env:RR_EXE -ErrorAction Stop; Write-Host '  done - Defender will no longer flag RoyalRipper.exe.' } catch { Write-Host ('  could not add it automatically: ' + $_.Exception.Message); exit 1 }"
if errorlevel 1 goto done

echo.
echo  Was RoyalRipper.exe quarantined (deleted) by Defender?
echo    - If yes: restore it from Windows Security ^> Protection history,
echo      or copy RoyalRipper.exe here again from your original zip FIRST,
echo      now that the exception is in place.
echo.
echo  If your antivirus still flags Royal Ripper, report the false positive
echo  to Microsoft here: https://www.microsoft.com/wdsi/filesubmission
echo.
goto done

:remove
echo.
echo  Royal Ripper - antivirus fix (remove)
echo  =====================================
echo.
echo  Removing the RoyalRipper.exe exception - and any folder-wide exception
echo  that an older version left behind.
echo.
net session >nul 2>nul
if errorlevel 1 (
  echo  Asking for administrator permission once, to remove the exception ...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -ArgumentList 'remove' -Verb RunAs"
  exit /b 0
)
sc query WinDefend | find /i "RUNNING" >nul 2>nul
if errorlevel 1 goto otherav_remove
powershell -NoProfile -Command "try { Remove-MpPreference -ExclusionPath $env:RR_EXE -ErrorAction SilentlyContinue; Remove-MpPreference -ExclusionProcess $env:RR_EXE -ErrorAction SilentlyContinue; Remove-MpPreference -ExclusionPath $env:RR_DIR -ErrorAction SilentlyContinue; Write-Host '  done - the exceptions are gone.' } catch { Write-Host ('  could not remove them: ' + $_.Exception.Message); exit 1 }"
echo.
echo  All done. Defender scans Royal Ripper normally again.
echo.
pause
exit /b 0

:otherav
echo  Windows Defender is not the active antivirus on this PC.
echo.
echo  To stop the warning, add RoyalRipper.exe (this file:)
echo    %EXE%
echo  to the exceptions/allowlist of your antivirus (Avast, AVG, Norton,
echo  Kaspersky, Bitdefender, Malwarebytes...). Every antivirus has this under
echo  Settings - Exclusions (or "Exceptions", "Allow list", "Trusted items").
echo.
echo  If your antivirus still flags Royal Ripper, report the false positive
echo  to Microsoft here: https://www.microsoft.com/wdsi/filesubmission
echo.
goto done

:otherav_remove
echo  Windows Defender is not the active antivirus on this PC - nothing to remove.
echo.
goto done

:done
echo  All done. You can run Royal Ripper as usual now.
echo.
pause
exit /b 0
