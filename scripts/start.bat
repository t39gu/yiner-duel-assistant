@echo off
chcp 65001 >nul
cd /d "%~dp0.."

if not exist ".venv\Scripts\python.exe" (
  echo [Init] Creating Python venv and installing dependencies...
  python -m venv .venv
  .venv\Scripts\pip.exe install -i https://pypi.tuna.tsinghua.edu.cn/simple fastapi "uvicorn[standard]" pydantic pydantic-settings sqlalchemy aiosqlite numpy scipy scikit-learn lightgbm joblib opencv-python-headless pillow httpx websockets python-multipart rapidocr-onnxruntime pypinyin
)

if not exist "frontend\dist\index.html" (
  echo [Build] Building React frontend...
  pushd frontend
  call npm install
  call npm run build
  popd
)

echo ==========================================
echo   银耳斗技小助手 (yiner-duel-assistant)
echo   URL: http://127.0.0.1:8765
echo ==========================================
start "" "http://127.0.0.1:8765"
.venv\Scripts\python.exe -m backend.main
