# muse-windows-harness

Windows 常駐ハーネス for Muse。自分の Muse とチャットしたり、Muse から自分の Windows PC を操作させたりするためのツールです。バージョン 0.5.0。

- `chat`: Muse とチャットする（対話式・1回送信）
- `call`: Muse と音声通話・ビデオ通話をする
- `wakeword`: 「Hey Muse」を聞き取り、検出したら音声通話を開始する
- `serve`: 常駐サービスとして起動し、Muse からの PC 操作コマンド（ファイル操作・シェル実行など）を受け付ける

> **実機未検証です。** このリポジトリの chat 層は muse-windows-chat から引き継いだもので、ライブ通信の検証はそちらで済んでいますが、このハーネスとしての動作（特に `serve`・`api`・`call`・`wakeword`）は Windows 実機での初回確認がまだです。PC での初回確認が必要です。

## 関連リポジトリ・記事

- 本リポジトリ: https://github.com/nezumi0627/muse-windows-harness （public, MIT）
- ペアリング: https://github.com/nezumi0627/muse-windows-pairing
- チャット（chat 層の元）: https://github.com/nezumi0627/muse-windows-chat
- note 記事: https://note.com/nezumi0627/n/n0d711f19f953

## 前提

- Windows 11、Python 3.11 以上
- `muse-windows-pairing` でペアリング済みであること。再ペアリングは不要です。
  - 認証情報は `%LOCALAPPDATA%\MuseGadgetPair\pairing.json` から読みます。
  - 別の場所にある場合は `--credentials-dir` で指定できます（環境変数 `MUSEGADGET_STATE_DIR` でも指定可）。

## インストール

### setup.bat でまとめてセットアップする（推奨）

リポジトリを clone して、ルートで `setup.bat` を実行します。ハーネスのインストール、デスクトップアプリの clone＋ビルド、API の起動と health 確認までを 1 コマンドで行います。

```bat
git clone https://github.com/nezumi0627/muse-windows-harness.git
cd muse-windows-harness
setup.bat
```

- Python 3.11 以上（`py` ランチャー）が無い場合は、どこで止まったか分かるエラーを出して終了します。
- Rust（cargo）が無い場合はデスクトップアプリのビルドだけスキップして警告を出し、API の確認まで続けます。後から Rust を入れて `setup.bat` をもう一度実行してください。
- ペアリングがまだの場合は警告だけ出して続行します（chat / serve / call を使うには先に `muse-windows-pairing` でペアリングが必要です）。
- API は別ウィンドウで起動したままになります。デスクトップアプリは `..\muse-windows-harness-desktop\target\release\muse-windows-harness-desktop.exe` です。
- 失敗したときは `[ERROR]` / `[WARN]` の行に、どこで止まったかと次に何をすればいいかが書いてあります。

### pip でインストール（手動・代替手順）

```bat
py -m pip install git+https://github.com/nezumi0627/muse-windows-harness.git
```

### exe をビルドして使う（Python 不要で配布できる形）

リポジトリ直下で `build.bat` を実行します。PyInstaller は Linux から Windows 用 .exe をクロスビルドできないため、**必ず Windows PC 上で**実行してください。

```bat
build.bat
```

これで `dist\muse-win-harness.exe` ができます。以降は `muse-win-harness` の代わりに `dist\muse-win-harness.exe` を使います。

exe には `api` コマンドも含まれています（エントリポイントは `__main__.py` → `cli.main()` で、`api` は同じ CLI のサブコマンドです。spec の読み取りで確認済み）。そのため exe から `dist\muse-win-harness.exe api` でローカル API を起動でき、デスクトップアプリも exe を `muse-win-harness` の代わりに使えます。ただしデスクトップアプリが API を自動起動するときは `muse-win-harness` を PATH から探すため、exe を使う場合は API を手動で起動しておくか、exe のあるフォルダを PATH に入れてください。

## 使い方

### chat: Muse とチャットする

対話式でチャットします。終了は `/quit`・`/exit`・Ctrl-C です。

```bat
muse-win-harness chat
```

1回だけ送って返信を待つ:

```bat
muse-win-harness chat --message "こんにちは"
```

返信を待たずに送るだけ（ack の message_id を表示）:

```bat
muse-win-harness chat --message "こんにちは" --send-only
```

サイドチャットに送る（`--session` に session_id を指定。新しい ID を送ると新しいサイドチャットが作られます）:

```bat
muse-win-harness chat --message "テスト" --session 281e1da5-fbe2-4c05-b1ff-680cec329372
```

### sessions: チャット（セッション）の一覧・管理

```bat
muse-win-harness sessions list
muse-win-harness sessions new --title "買い物メモ"
muse-win-harness sessions rename <session_id> "新しいタイトル"
muse-win-harness sessions check <session_id>
muse-win-harness sessions probe [--session-id <session_id>]
muse-win-harness sessions history [--limit 20] [--json]
```

- `list`: セッションの一覧を表示します。メインが先頭、残りは最終発言の新しい順です。各行は `id  タイトル (出所, メッセージ数, 最終時刻)` の形で、出所は `main`（メイン）／`local`（このハーネスで送受信した履歴・登録したもの）／`remote`（プローブで取得してキャッシュしたもの）です。タイトルは最初のユーザー発言の先頭40文字から作ります。`--json` で JSON 出力もできます。
- `new`: 新しいローカルセッション ID（UUID）を発行して登録します。SDK の意味でのチャット作成は初回送信時に起きるため、ここでは登録のみです。
- `rename`: ローカルタイトルのみを変更します（VM 側のリネームは未確認のため触りません）。
- `check`: Muse がそのサイドチャットを持っているか確認します（`POST /chat/subscribe`、200=存在、404=なし）。存在すれば終了コード 0、なければ 3 です。デバイス登録をしない接続を使うため、`serve` 稼働中でも実行できます。
- `probe`: `api/session/list` のプローブ（RESEARCH.md §1.1）を実行します。読み取りのみで、チャットメッセージは一切送りません。デバイス登録をしない接続を使うため、`serve` 稼働中でも実行できます。いずれかのプローブがセッションの配列を返したら、その内容を `sessions.json` へキャッシュし、次回からの `list` に `remote` として出ます。既知の session_id がある場合は `--session-id` で渡すと `GET /api/session/list/<id>` も試します。単体スクリプトとして `probe_session_list.py`（リポジトリ直下）も同じ処理を実行します。
- `history`: VM 自身が持つチャット履歴を `GET /chat/history` で取って表示します。デスクトップが開いたときに表示する「本物の履歴」はこれです。`--limit` で件数（既定 20、最大 100）、`--json` で JSON 出力。読み取りのみで、デバイス登録をしない接続を使うため `serve` 稼働中でも実行できます。どのチャットの履歴か・並び順は RESEARCH.md §1.1 の記録を参照（`channel: "all"` のため複数チャット分が混ざる可能性があり、イベントに `session_id` が付いている場合だけ絞り込めます）。

ローカルのタイトルと remote キャッシュは `%LOCALAPPDATA%\MuseGadgetPair\sessions.json` に保存されます。ファイルが無くても壊れていても一覧は空として動作し、保存に失敗しても動作を妨げません。

### call: Muse と通話する

音声通話（マイクとスピーカーを使います）:

```bat
muse-win-harness call --voice
```

ビデオ通話（`--video-player` がない場合、映像は受信するだけで表示しません）:

```bat
muse-win-harness call --video --video-player auto
```

通話の終了は Ctrl-C・`/quit`・`/exit`・標準入力の EOF です。WAV モードでは入力 WAV の終わり（その後 2 秒の猶予を置いて終了）でも終わります。終了時は `/voice/end-call` を送り、VM の承認（`end_call_acknowledged`）を確認してから終了します。

`call` はデバイス登録をしない専用セッションで通話するため、`serve` の稼働中に実行しても `serve` の登録を奪いません。通話と PC 操作を並行して使えます。

マイクとスピーカーの代わりに WAV ファイルで通話する（テスト用。PCM16LE モノラル 24 kHz）:

```bat
muse-win-harness call --voice --in-wav in.wav --out-wav out.wav
```

映像をファイルに保存する・プレイヤーを指定する（`--video` と併用）:

```bat
muse-win-harness call --video --video-out call.h264
muse-win-harness call --video --video-player mpv
```

オプション:

| オプション | 説明 |
| --- | --- |
| `--voice` / `--video` | 音声通話／ビデオ通話（既定は音声。どちらも付けなければ音声） |
| `--live` | マイクとスピーカーを使う（既定。`--in-wav`/`--out-wav` と排他） |
| `--in-wav` / `--out-wav` | 入力・出力 WAV（両方指定。`--live` の代わり） |
| `--full-duplex` | スピーカーのマイクゲートを切る（ヘッドホン使用時） |
| `--mic-threshold 0-32767` | RMS マイクゲート（0 で無効。既定 0） |
| `--mic-stats` | 通話後にマイクのミュート量を表示（音声のみ） |
| `--idle-timeout 秒` | 無音が続いたら切る（既定 45） |
| `--overall-timeout 秒` | 通話の最大秒数（既定 300） |
| `--session SESSION_ID` | 通話するサイドチャット（新しい ID で新規作成） |
| `--video-out FILE` | 映像を H.264 で保存（`-` で標準出力） |
| `--video-player [PLAYER]` | 映像を表示する（auto / mpv / ffplay / 任意のコマンド） |
| `--vm` / `--no-wake` / `--credentials-dir` | `chat` と同じ |

備考:

- ビデオ通話には libopus が必要です（`VideoCall` が起動時に確認します）。
- 音声通話では Muse の発言が文字起こし（transcript）としてそのまま表示されます。
- **実機未検証です。** 通話の発信・音声・映像・終了はすべて Windows 実機での初回確認がまだです。

### wakeword: 「Hey Muse」で声をかけて通話する

マイクを聞き続け、「Hey Muse」を検出したら音声通話を開始します。

```bat
muse-win-harness wakeword
```

検出時の挙動:

- 検出すると音声通話を開始します（`call --voice` と同じ、デバイス登録をしない専用セッションで、`serve` の登録を奪いません）。
- 検出直前の 1 秒分（ウェイクワード自体を含む）が通話に渡されるので、そのまま続けて話しかけられます。
- 誤検出で通話が始まっても、ウェイクワードの後に 5 秒間なにも話さなければ通話は切れます（誤検出ガード）。
- ライブモードでは通話が終わるとまた聴取に戻ります（`--once` で最初の通話の後に終了）。
- 終了は Ctrl-C です。`/quit`・`/exit` は通話中の入力に対するものです。

WAV モード（テスト用。PCM16LE モノラル 24 kHz。検出がなければ通話せず終了します）:

```bat
muse-win-harness wakeword --in-wav in.wav --out-wav out.wav
```

検出器だけを確認する（マイクを開きません）:

```bat
muse-win-harness wakeword --check
```

オプション:

| オプション | 説明 |
| --- | --- |
| `--check` | ネイティブ検出器が読み込めるかだけ確認する（マイク不使用） |
| `--live` | マイクを使う（既定。`--in-wav`/`--out-wav` と排他） |
| `--in-wav` / `--out-wav` | 入力・出力 WAV（両方指定。`--live` の代わり） |
| `--model FILE` | ウェイクワードのモデルファイル（既定: 検出器の内蔵モデル） |
| `--sensitivity low\|default\|high` | 検出感度（既定 default） |
| `--timeout 秒` | この秒数だけ検出がなければ聴取をやめる（既定: 無制限） |
| `--once` | ライブモードで、最初の通話の後に終了する |
| `--idle-timeout 秒` | 開始した通話の無音切断までの秒数（既定 45） |
| `--overall-timeout 秒` | 開始した通話の最大秒数（既定 300） |
| `--session SESSION_ID` | 通話するサイドチャット（新しい ID で新規作成） |
| `--vm` / `--no-wake` / `--credentials-dir` | `chat` と同じ |

制限（重要）:

- **Windows では今は動きません。** 検出器はネイティブライブラリ `libmuse_wakeword.so` が必要で、SDK のビルドスクリプト（`linux/wakeword/setup.sh`）は Linux 専用です。Windows 向けのビルドは同梱されておらず、検出器自体が ESP32 の TFLite Micro スタックでできているため、Windows 対応は再コンパイルではなく移植が必要です。`wakeword`・`wakeword --check` は今は「ライブラリがありません」という趣旨のエラーで即終了します。互換ライブラリが用意できたら環境変数 `MUSE_WAKEWORD_LIBRARY` にそのパスを指定し、`--check` で確認してください。
- モデルは合成音声でのみ学習・測定された実験的なもので、実マイクでの精度は未測定です。SDK の測定では感度 low で誤検出が約 0.3 回/時、high で約 1.4 回/時とされています（実声では未測定）。
- **実機未検証です。** 配線とテストはフェイクの検出器・音声で行っており、実マイクでの検出・通話開始は Windows 実機での初回確認がまだです。

### serve: 常駐サービスとして起動する

```bat
muse-win-harness serve
```

既定は**確認モード**です。読み取り系のコマンドだけが許可され、書き込み・実行系は拒否されます。Muse から PC を操作させたい場合は、明示的に `--yolo` を付けて起動してください（下記の警告を参照）。

```bat
muse-win-harness serve --yolo
```

オプション:

| オプション | 説明 |
| --- | --- |
| `--yolo` | 全コマンドを許可する（明示的な opt-in。既定は確認モード） |
| `--session SESSION_ID` | 専用のサイドチャットで待機する |
| `--credentials-dir DIR` | 認証情報ディレクトリの指定（既定: `%LOCALAPPDATA%\MuseGadgetPair`） |
| `--reconnect-attempts N` | 切断後の再接続回数の上限（既定 0 = 無制限） |
| `--reconnect-delay 秒` | 最初の再接続までの待ち時間（既定 1。回ごとに倍増） |
| `--reconnect-max-delay 秒` | 再接続の待ち時間の上限（既定 60） |

切断時は自動で再接続します（既定では無制限に試みます）。待ち時間は 1 秒から始まり、回ごとに倍増して 60 秒で頭打ちになります（1, 2, 4, 8, 16, 32, 60, 60… 秒）。無制限を既定にした理由：常駐サービスが一時的なネットワーク切断や VM のスリープで終了してしまっては意味がないためです。止めるときは Ctrl-C か `POST /api/serve/stop` を使います。再接続しないのは、ペアリングが切れた場合（未ペアリング・認証拒否・Muse 側からのペア解除）だけです。その場合はエラーを表示して終了コード 1 で終了します。

## Muse から使えるコマンド一覧（serve 時）

`link.register` で Muse に公開されるコマンドです。

| コマンド | 説明 | 確認モード |
| --- | --- | --- |
| `file.read` | ファイルを読む | 許可 |
| `file.write` | ファイルを書く | **拒否** |
| `file.edit` | ファイルを編集する | **拒否** |
| `file.delete` | ファイルを削除する | **拒否** |
| `file.search` | ファイルを検索する | 許可 |
| `dir.list` | ディレクトリ一覧を見る | 許可 |
| `shell.run` | シェルコマンドを実行する | **拒否** |

`--yolo` 起動時のみ、上のすべてが許可されます。

### api: デスクトップアプリ向けローカル API

デスクトップアプリ（GPUI 版）からこのハーネスを操作するための、小さな HTTP API です。標準ライブラリのみで実装しています（新規依存なし）。

```bat
muse-win-harness api
```

- `http://127.0.0.1:8765` のみに listen します（外部からは届きません）。ポートは `--port` で変えられます。
- 全リクエストに `X-Harness-Token: <トークン>` ヘッダが必須です（欠如・不一致は 401）。
- トークンは初回起動時に自動生成され、`%LOCALAPPDATA%\MuseGadgetPair\api-token.txt` に保存されます（0600 相当）。確認するには起動時に `--show-token` を付けるか、そのファイルを開いてください。**トークンを他人に渡さないでください。** トークンを変えたい場合は `api` を止めて `api-token.txt` を削除し、起動し直してください（新しいトークンが生成されます）。

エンドポイント一覧:

| メソッド | パス | 説明 |
| --- | --- | --- |
| GET | `/api/health` | `{"ok": true}` |
| GET | `/api/status` | `{"paired", "vm_connected", "serve_running", "yolo", "version"}` |
| POST | `/api/chat` | `{"message": "...", "session": "<任意>"}` → `{"message_id", "session_id"}`。送信のみで、返信は `GET /api/messages` で取得します |
| GET | `/api/messages?session=<id>&since=<ISO時刻\|message_id>` | `{"messages": [{"id", "role": "user\|muse", "text", "ts"}]}`。この API が送受信した分だけ（本物の履歴は `/api/vm-history`） |
| GET | `/api/vm-history?limit=<n>` | `{"messages": [{"id", "role", "text", "ts", "session_id"}], "channel", "status"}`。VM 自身のチャット履歴（`GET /chat/history`）。既定 20 件、最大 100 件 |
| POST | `/api/serve/start` | `{"yolo": bool}`（任意）→ `{"serve_running": true, "yolo"}`。serve をスレッドで開始します |
| POST | `/api/serve/stop` | → `{"serve_running": false}` |
| POST | `/api/yolo` | `{"enabled": bool}` → `{"yolo"}`。serve 稼働中でも切替でき、次に invoke されるコマンドから反映されます |
| GET | `/api/activity` | `{"entries": [{"ts", "command", "result", "ok"}]}`。Muse が invoke したコマンドと結果の一覧（メモリ内リングバッファ＋ `activity.jsonl` に永続化） |
| GET | `/api/sessions` | `{"sessions": [{"id", "title", "source", "message_count", "last_ts"}]}`。`source` は `main`／`local`／`remote` |
| POST | `/api/sessions` | `{"title": "..."}`（任意）→ `{"id", "title", "source": "local"}`。新しい UUID を発行してローカルに登録します |
| POST | `/api/sessions/{id}/rename` | `{"title": "..."}` → `{"id", "title"}`。ローカルタイトルのみ変更します |
| GET | `/api/sessions/{id}/exists` | → `{"id", "exists": bool}`。Muse がそのサイドチャットを持っているか（デバイス登録をしない接続で確認） |
| POST | `/api/sessions/probe` | `{"session_id": "..."}`（任意）→ `{"probes": [...], "remote_sessions": [...] または null, "cached": bool}`。`api/session/list` の読み取り専用プローブを実行します |

備考:

- `serve` は `api` とは別プロセスではなく、`api` プロセス内のスレッドで動きます。`api` を止めると `serve` も止まります。
- チャット履歴は `api` が送受信したものだけが残ります（`chat-history.jsonl` に永続化）。Muse アプリや `muse-win-harness chat` から送ったメッセージはここには出ません。また返信は `api` 起動中に届いたものだけが記録されます。
- `vm_connected` は「接続が開いているか」だけを示し、VM が今応答するかの保証ではありません。

## YOLO 警告（必ず読んでください）

- **`--yolo` は自己責任です。** Muse があなたの PC 上でファイルの書き込み・削除・任意のコマンド実行をできるようになります。Muse の誤解やプロンプトインジェクション（チャットやファイルに紛れ込んだ第三者の指示）によって、大切なファイルが消えたり、意図しないコマンドが走ったりする可能性があります。
- **既定は確認モードです。** `--yolo` を付けなければ、書き込み・削除・実行系はすべて拒否されます。普段は確認モードで使い、必要なときだけ `--yolo` で起動してください。
- `--yolo` は明示的な opt-in です。このツールは `--yolo` を勝手に付けたり、確認モードを迂回したりしません。

## トラブルシューティング

### `pairing.json が見つからない` / 認証情報のエラーが出る

- `muse-windows-pairing` でペアリングが済んでいるか確認してください。
- `%LOCALAPPDATA%\MuseGadgetPair\pairing.json` が存在するか確認してください。
- 別の場所に認証情報がある場合は `--credentials-dir` で指定してください。

### Muse につながらない / 返信が来ない

- ペアリング時の VM がスリープしていないか、ネットワークが生きているか確認してください。
- chat 層の通信自体は muse-windows-chat でライブ検証済みです。ハーネス側の問題か切り分けるには、まず `muse-win-harness chat --message "テスト"` を試してください。
- それでも直らない場合は、ペアリングし直す前に `muse-windows-pairing` のトラブルシューティングを確認してください。

### `serve` がすぐ終了する／つながらない

- `muse-win-harness chat --message "テスト"` でまず通信自体を確認してください。chat が通れば認証情報と VM は生きています。
- `serve` は切断時に自動で再接続します（既定では無制限）。再接続せずに終了するのは、ペアリングが切れた場合だけです。その場合はペアリングし直してください。

### exe ビルドが失敗する

- `build.bat` は Windows 上で実行してください。Linux VM では PyInstaller は Windows 用 .exe を作れません。
- Python 3.11 以上と `py` ランチャーが必要です。

## 開発

```bat
py -m pip install -e .[build]
py -m pytest
```

## ライセンス

MIT
