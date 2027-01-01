@echo off
chcp 65001 >nul
rem 룬 알리미를 Python 없이 쓸 수 있는 exe 로 묶는다 (결과: dist\룬 알리미\룬 알리미.exe)
rem 필요: pip install -r requirements.txt pyinstaller
cd /d "%~dp0"
python -m PyInstaller --noconfirm --windowed --name "룬 알리미" --icon logo.ico ^
  --add-data "assets;assets" --add-data "web;web" --add-data "sounds;sounds" --add-data "voices;voices" ^
  --add-data "exp_font.npz;." --add-data "logo.ico;." --add-data "rune_template.png;." ^
  --collect-data customtkinter --collect-all winrt --collect-all windows_capture ^
  --exclude-module matplotlib --exclude-module scipy --exclude-module pandas ^
  rune_alert.py
