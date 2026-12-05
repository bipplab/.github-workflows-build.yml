@echo off
chcp 65001 >nul
echo ===== ScanStudio EXE তৈরি হচ্ছে =====
where python >nul 2>nul
if errorlevel 1 (
  echo Python পাওয়া যায়নি। python.org থেকে Python ইনস্টল করুন ^(Add to PATH টিক দিয়ে^), তারপর আবার চালান।
  pause
  exit /b 1
)
python -m pip install --upgrade pip
python -m pip install pillow numpy opencv-python-headless pywin32 pyinstaller
if errorlevel 1 ( echo ইনস্টল ব্যর্থ। ইন্টারনেট চেক করুন. & pause & exit /b 1 )
python -m PyInstaller --noconsole --onefile --name ScanStudio --hidden-import win32com.client --hidden-import pythoncom --hidden-import pywintypes app.py
if errorlevel 1 ( echo বিল্ড ব্যর্থ। উপরের ত্রুটি দেখুন. & pause & exit /b 1 )
echo.
echo সফল! ফাইল: %cd%\dist\ScanStudio.exe
explorer dist
pause
