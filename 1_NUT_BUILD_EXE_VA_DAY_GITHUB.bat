@echo off
chcp 65001 >nul
title CNT Pick - 1 NUT DUY NHAT: Dong goi EXE va Day GitHub
cd /d "%~dp0"

echo ==================================================================
echo   CNT PICK - 1 NUT DUY NHAT: DONG GOI EXE VA DAY GITHUB RELEASE
echo ==================================================================
echo.

REM 1. Tat ban CNT Pick.exe cu neu dang chay ngam de khong bi khoa file
taskkill /F /IM "CNT Pick.exe" >nul 2>&1

REM 2. Neu giai nen bi long thu muc con (vd: CNT_Pick_v6_5\app.py) -> tu chep de ra goc
for /d %%D in ("CNT_Pick_v*") do (
    if exist "%%~fD\app.py" (
        echo [TU DONG] Dang dong bo file tu thu muc %%~nxD ra thu muc goc...
        xcopy /E /Y /I /Q "%%~fD\*" "." >nul
        rmdir /S /Q "%%~fD" >nul 2>&1
    )
)

REM 3. Don 2 file .bat cu neu con sot lai
if exist "1_CaiDat_Va_Chay.bat" del /F /Q "1_CaiDat_Va_Chay.bat" >nul 2>&1
if exist "2_KiemTra_Va_Day_GitHub.bat" del /F /Q "2_KiemTra_Va_Day_GitHub.bat" >nul 2>&1

REM 4. Kiem tra .venv - dung nhay nhan goto de tuyet doi tranh loi phan tich khoi lenh CMD
set "PY_EXE=.venv\Scripts\python.exe"
if exist "%PY_EXE%" goto :CHECK_LIBS

echo [CAI DAT] Lan dau chay: Dang tim Python va tao moi truong ao .venv...
set "SYS_PY="

python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "SYS_PY=python"
    goto :CREATE_VENV
)

py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "SYS_PY=py -3"
    goto :CREATE_VENV
)

for %%P in (
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
    "C:\Python312\python.exe"
    "C:\Python311\python.exe"
) do (
    if exist %%P (
        set "SYS_PY=%%~P"
        goto :CREATE_VENV
    )
)

echo [LOI] May chua cai Python 3.10+ hoac Python chua duoc them vao PATH!
echo       Hay cai Python 3.12 tai: https://www.python.org/downloads/
echo       Luu y: Tich chon "Add python.exe to PATH" khi cai dat.
echo.
pause
exit /b 1

:CREATE_VENV
echo [CAI DAT] Dang dung: %SYS_PY%
if "%SYS_PY%"=="python" (
    python -m venv .venv
) else if "%SYS_PY%"=="py -3" (
    py -3 -m venv .venv
) else (
    "%SYS_PY%" -m venv .venv
)

if not exist "%PY_EXE%" (
    echo [LOI] Khong tao duoc moi truong ao .venv!
    echo       Hay thu xoa thu muc .venv cu neu co roi chay lai.
    echo.
    pause
    exit /b 1
)

echo [CAI DAT] Dang cai thu vien: PySide6, rawpy, onnxruntime, OpenCV, PyInstaller...
"%PY_EXE%" -m pip install --upgrade pip
"%PY_EXE%" -m pip install -r requirements.txt pyinstaller
if errorlevel 1 (
    echo [LOI] Cai dat thu vien that bai! Kiem tra lai ket noi mang.
    echo.
    pause
    exit /b 1
)
goto :RUN_RELEASE

:CHECK_LIBS
"%PY_EXE%" -c "import PySide6, rawpy, onnxruntime, cv2, PIL, PyInstaller" >nul 2>&1
if not errorlevel 1 goto :RUN_RELEASE
echo [CAI DAT] Dang bo sung thu vien con thieu tu requirements.txt + PyInstaller...
"%PY_EXE%" -m pip install -r requirements.txt pyinstaller
if errorlevel 1 (
    echo [LOI] Bo sung thu vien that bai! Kiem tra lai ket noi mang.
    echo.
    pause
    exit /b 1
)

:RUN_RELEASE
"%PY_EXE%" auto_release_github.py --one-click %*
echo.
pause
