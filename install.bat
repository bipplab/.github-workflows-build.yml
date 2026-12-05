@echo off
chcp 65001 >nul
echo ScanStudio এর প্রয়োজনীয় প্যাকেজ ইনস্টল হচ্ছে (শুধু একবার ইন্টারনেট লাগবে)...
python -m pip install --upgrade pip
python -m pip install pillow numpy opencv-python-headless pywin32 rembg onnxruntime
echo.
echo শেষ। এবার run.bat চালান।
pause
