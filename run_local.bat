@echo off
setlocal
REM Quick-start Geospatial Dashboard di Laptop/PC (SQLite mode, tanpa Docker/PostgreSQL)

if not exist ".env" (
  echo [INFO] File .env belum ada. Membuat .env sementara untuk mode lokal...
  copy ".env.example" ".env" >nul
)

set DB_ENGINE=sqlite
set SQLITE_PATH=%~dp0data-local\geospatial_local.db
if "%SEED_SAMPLE_DATA%"=="" set SEED_SAMPLE_DATA=true
if "%PORT%"=="" set PORT=8105

echo.
echo ================================================================
echo  Geospatial Dashboard - Local SQLite Mode
echo  URL: http://localhost:%PORT%
echo  Login Admin lokal: username = admin (password di file .env)
echo ================================================================
echo.

if exist ".venv\Scripts\python.exe" (
  .venv\Scripts\python.exe -c "import os, pathlib; [os.environ.setdefault(k.strip(), v.strip()) for line in pathlib.Path('.env').read_text(encoding='utf-8').splitlines() if '=' in line and not line.strip().startswith('#') for k, v in [line.split('=', 1)]]; import app; app.app.run(host='0.0.0.0', port=int(os.environ.get('PORT','8105')), debug=False)"
) else (
  python -c "import os, pathlib; [os.environ.setdefault(k.strip(), v.strip()) for line in pathlib.Path('.env').read_text(encoding='utf-8').splitlines() if '=' in line and not line.strip().startswith('#') for k, v in [line.split('=', 1)]]; import app; app.app.run(host='0.0.0.0', port=int(os.environ.get('PORT','8105')), debug=False)"
)
