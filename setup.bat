@echo off
REM ============================================================================
REM setup.bat — muse-windows-harness + muse-windows-harness-desktop の
REM セットアップをできるだけ 1 コマンドで行うスクリプト（Windows 専用）。
REM
REM このリポジトリのルート（muse-windows-harness）で実行してください。
REM
REM やること:
REM   [1] Python 3.11+（py ランチャー）の確認
REM   [2] ハーネスの pip インストール（muse-win-harness コマンドが使える状態に）
REM   [3] ペアリング済みかの確認（未ペアリングなら警告だけ出して続行）
REM   [4] デスクトップアプリのリポジトリを隣に clone して cargo build --release
REM       （Rust が無い場合はスキップして警告。後から手動でビルドできます）
REM   [5] muse-win-harness api を起動し、health が返るまで確認
REM
REM 使い方:
REM   setup.bat
REM
REM 終了後の使い方:
REM   - API は別ウィンドウで起動したままになります（止めるにはそのウィンドウを閉じる）。
REM   - デスクトップアプリ: ..\muse-windows-harness-desktop\target\release\muse-windows-harness-desktop.exe
REM   - まず通信確認: muse-win-harness chat --message "テスト"
REM
REM 注意:
REM   - API を起動したままにしない場合は、API のウィンドウを閉じてください。
REM     デスクトップアプリは API が落ちていても 30 秒ごとに自動起動を試みます。
REM   - スタンドアロンの .exe が要る場合は build.bat を別途実行してください。
REM ============================================================================
setlocal EnableDelayedExpansion

set "STEP=0"
set "DESKTOP_SKIPPED="
set "API_STARTED=0"

echo.
echo === muse-windows-harness setup ===
echo.

REM --- [1] py ランチャーの確認 -------------------------------------------
set /a STEP+=1
echo [%STEP%] Python (py ランチャー) を確認しています...
where py >nul 2>nul
if errorlevel 1 (
  echo [ERROR] py ランチャーが見つかりません。
  echo         Python 3.11 以上を https://www.python.org/downloads/ から
  echo         インストールしてください（インストール時に「Add Python to PATH」に
  echo         チェックを入れてください）。
  exit /b 1
)
py -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python 3.11 以上が必要です。今の Python は 3.11 未満です。
  echo         https://www.python.org/downloads/ から新しい Python を入れてください。
  exit /b 1
)
echo     OK: Python を確認しました。
echo.

REM --- リポジトリのルートか確認 -------------------------------------------
if not exist pyproject.toml (
  echo [ERROR] このスクリプトは muse-windows-harness リポジトリのルートで
  echo         実行してください。pyproject.toml が見つかりません。
  echo         （git clone https://github.com/nezumi0627/muse-windows-harness.git
  echo          してから、そのフォルダで setup.bat を実行してください。）
  exit /b 1
)

REM --- [2] ハーネスのインストール -----------------------------------------
set /a STEP+=1
echo [%STEP%] ハーネスをインストールしています (py -m pip install .) ...
py -m pip install --upgrade pip >nul 2>nul
py -m pip install .
if errorlevel 1 (
  echo [ERROR] ハーネスのインストールに失敗しました。
  echo         上の pip のエラーを確認してください。
  exit /b 1
)
muse-win-harness --version >nul 2>nul
if errorlevel 1 (
  echo [ERROR] インストールは終わりましたが muse-win-harness コマンドが
  echo         見つかりません。Python の Scripts フォルダが PATH に無い
  echo         可能性があります。Python を入れ直すときは「Add Python to PATH」
  echo         にチェックを入れてください。
  exit /b 1
)
for /f "tokens=*" %%v in ('muse-win-harness --version') do echo     OK: %%v
echo.

REM --- [3] ペアリングの確認（警告のみ） ------------------------------------
set /a STEP+=1
echo [%STEP%] ペアリングを確認しています...
if not exist "%LOCALAPPDATA%\MuseGadgetPair\pairing.json" (
  echo [WARN] ペアリング情報が見つかりません。
  echo       %LOCALAPPDATA%\MuseGadgetPair\pairing.json がありません。
  echo       先に muse-windows-pairing でペアリングしてください:
  echo         https://github.com/nezumi0627/muse-windows-pairing
  echo       ペアリングが済むまで chat / serve / call は使えませんが、
  echo       セットアップ自体は続けます。
) else (
  echo     OK: ペアリング情報を確認しました。
)
echo.

REM --- [4] デスクトップアプリの clone + ビルド ------------------------------
set /a STEP+=1
echo [%STEP%] デスクトップアプリを用意しています...
call :build_desktop
if errorlevel 1 exit /b 1
echo.
if defined DESKTOP_SKIPPED (
  echo     デスクトップアプリはスキップされました。
  echo.
)

REM --- [5] API の起動と health 確認 ----------------------------------------
set /a STEP+=1
echo [%STEP%] API を起動して health を確認しています...
set "TOKEN_FILE=%LOCALAPPDATA%\MuseGadgetPair\api-token.txt"
set "HEALTH_OK=0"

REM すでに API が動いているか確認（トークンファイルが読めれば試す）
if exist "%TOKEN_FILE%" (
  set /p API_TOKEN=<"%TOKEN_FILE%"
  where curl >nul 2>nul
  if not errorlevel 1 (
    curl -s -H "X-Harness-Token: !API_TOKEN!" http://127.0.0.1:8765/api/health | findstr /C:"\"ok\": true" >nul
    if not errorlevel 1 set "HEALTH_OK=1"
  )
)
if "!HEALTH_OK!"=="1" (
  echo     OK: API はすでに起動していて health が返っています。
) else (
  call :start_api
  if errorlevel 1 exit /b 1
)
echo.

REM --- まとめ ---------------------------------------------------------------
echo === セットアップ完了 ===
echo.
echo   ハーネス: muse-win-harness コマンドが使えます。
if defined DESKTOP_SKIPPED (
  echo   デスクトップアプリ: スキップされました（上の警告を参照）。
) else (
  echo   デスクトップアプリ: %DESKTOP_DIR%\target\release\muse-windows-harness-desktop.exe
)
if "!API_STARTED!"=="1" (
  echo   API: 別ウィンドウで起動中です（止めるにはそのウィンドウを閉じる）。
) else (
  echo   API: 起動済みでした（そのまま使えます）。
)
echo.
echo   次の確認:
echo     muse-win-harness chat --message "テスト"
echo.
exit /b 0

REM ============================================================================
REM :build_desktop — デスクトップアプリの clone + cargo build --release。
REM 戻り値: 0 = ビルド済み or 警告つきスキップ（DESKTOP_SKIPPED が立つ）、
REM         1 = clone / ビルドの失敗（setup.bat 全体を止める）。
REM ============================================================================
:build_desktop
where cargo >nul 2>nul
if errorlevel 1 (
  echo [WARN] Rust（cargo）が見つかりません。デスクトップアプリのビルドを
  echo       スキップします。後から https://rustup.rs/ で Rust を入れて、
  echo       このスクリプトをもう一度実行するか、手動でビルドしてください:
  echo         git clone https://github.com/nezumi0627/muse-windows-harness-desktop.git
  echo         cd muse-windows-harness-desktop
  echo         cargo build --release
  set "DESKTOP_SKIPPED=1"
  exit /b 0
)
where git >nul 2>nul
if errorlevel 1 (
  echo [WARN] git が見つかりません。デスクトップアプリの clone ができないため
  echo       ビルドをスキップします。https://git-scm.com/ から git を入れて
  echo       このスクリプトをもう一度実行してください。
  set "DESKTOP_SKIPPED=1"
  exit /b 0
)
set "DESKTOP_DIR=%~dp0..\muse-windows-harness-desktop"
if not exist "%DESKTOP_DIR%\Cargo.toml" (
  echo     デスクトップアプリを clone しています...
  git clone https://github.com/nezumi0627/muse-windows-harness-desktop.git "%DESKTOP_DIR%"
  if errorlevel 1 (
    echo [ERROR] デスクトップアプリの clone に失敗しました。
    echo         上の git のエラーを確認してください。
    exit /b 1
  )
) else (
  echo     既存のチェックアウトを使います: %DESKTOP_DIR%
)
echo     ビルドしています (cargo build --release) ...
pushd "%DESKTOP_DIR%"
cargo build --release
if errorlevel 1 (
  popd
  echo [ERROR] デスクトップアプリのビルドに失敗しました。
  echo         上の cargo のエラーを確認してください。
  exit /b 1
)
popd
echo     OK: デスクトップアプリをビルドしました。
echo       %DESKTOP_DIR%\target\release\muse-windows-harness-desktop.exe
exit /b 0

REM ============================================================================
REM :start_api — muse-win-harness api を別ウィンドウで起動し、health が
REM 返るまで待つ。戻り値: 0 = health 確認済み、1 = 起動・確認の失敗。
REM ============================================================================
:start_api
echo     muse-win-harness api を別ウィンドウで起動します...
start "Muse Harness API" /min muse-win-harness api
set "API_STARTED=1"

REM トークンファイルができるまで待つ（最大 10 秒）
set "TOKEN_WAIT=0"
:wait_token
if exist "%TOKEN_FILE%" goto :token_ready
set /a TOKEN_WAIT+=1
if !TOKEN_WAIT! GEQ 10 (
  echo [ERROR] API のトークンファイルができませんでした。
  echo         %TOKEN_FILE%
  echo         API のウィンドウにエラーが出ていないか確認してください。
  exit /b 1
)
%SystemRoot%\System32\timeout.exe /t 1 /nobreak >nul
goto :wait_token
:token_ready
set /p API_TOKEN=<"%TOKEN_FILE%"

where curl >nul 2>nul
if errorlevel 1 (
  echo [WARN] curl が見つかりません。health の自動確認ができません。
  echo       ブラウザで http://127.0.0.1:8765/api/health を開いて確認してください
  echo       （X-Harness-Token ヘッダが必要なため、ブラウザだけでは 401 になります。
  echo        その場合はデスクトップアプリの起動で代わりに確認してください）。
  exit /b 0
)

REM health が返るまで最大 30 秒待つ
set "HEALTH_WAIT=0"
:wait_health
curl -s -H "X-Harness-Token: !API_TOKEN!" http://127.0.0.1:8765/api/health | findstr /C:"\"ok\": true" >nul
if not errorlevel 1 (
  echo     OK: API の health を確認しました。http://127.0.0.1:8765/api/health
  exit /b 0
)
set /a HEALTH_WAIT+=1
if !HEALTH_WAIT! GEQ 30 (
  echo [ERROR] API が 30 秒待っても health を返しませんでした。
  echo         「Muse Harness API」ウィンドウにエラーが出ていないか確認してください。
  echo         ペアリングがまだの場合は、API 自体は起動しますが status の
  echo         paired が false になります。ペアリングしてから API を再起動してください。
  exit /b 1
)
%SystemRoot%\System32\timeout.exe /t 1 /nobreak >nul
goto :wait_health
