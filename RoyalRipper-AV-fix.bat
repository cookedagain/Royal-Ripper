@echo off
setlocal
cd /d "%~dp0"
title Royal Ripper - antivirus fix

rem ============================================================================
rem  Royal Ripper - antivirus false-positive fix
rem  Adds ONE narrow exception for the Royal Ripper folder (this folder) so the
rem  antivirus stops flagging the app. It never turns the antivirus off.
rem  Safe to run more than once.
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

echo.
echo  Royal Ripper - antivirus fix
echo  ============================
echo.
echo  This tells your antivirus to trust ONLY this folder:
echo    %~dp0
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
if errorlevel 1 goto :otherav

echo  Adding the Windows Defender exception ...
powershell -NoProfile -Command "try { Add-MpPreference -ExclusionPath '%~dp0' -ErrorAction Stop; Write-Host '  done - Defender will no longer flag anything in this folder.' } catch { Write-Host ('  could not add it automatically: ' + $_.Exception.Message); exit /b 1 }"
if errorlevel 1 goto :done

echo.
echo  Was RoyalRipper.exe quarantined (deleted) by Defender?
echo    - If yes: restore it from Windows Security ^> Protection history,
echo      or copy RoyalRipper.exe here again from your original zip FIRST,
echo      now that the exception is in place.
echo.
goto :done

:otherav
echo  Windows Defender is not the active antivirus on this PC.
echo.
echo  To stop the warning, add THIS folder to the exceptions/allowlist of your
echo  antivirus (Avast, AVG, Norton, Kaspersky, Bitdefender, Malwarebytes...):
echo    %~dp0
echo  Every antivirus has this under Settings - Exclusions (or "Exceptions",
echo  "Allow list", "Trusted items"). One folder, that is all.
echo.

:done
echo  All done. You can run Royal Ripper as usual now.
echo.
pause
exit /b 0
