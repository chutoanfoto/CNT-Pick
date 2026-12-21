@echo off
chcp 65001 >nul
title CNT Pick — Day Ban Update Nhanh Len GitHub
cd /d "%~dp0"
set /p VER="Nhap phien ban moi (vd: 6.2.0): "
if "%VER%"=="" (
    echo [LOI] Chua nhap phien ban!
    pause
    exit /b 1
)
set "TAG=v%VER%"
echo Dang gan tag %TAG% va day len GitHub...
git add .
git commit -m "Release %TAG%"
git push
git tag -f %TAG%
git push -f origin %TAG%
echo.
echo [XONG] GitHub Actions dang tu dong build EXE va tao Release %TAG%.
echo Vao tab Actions tren GitHub de theo doi (~2-4 phut).
pause
