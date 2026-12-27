# RESEARCH.md — ハーネスに欲しいデータはどの経路から取るか

調査日: 2026-12-27。対象はこのリポジトリ内の vendored ファイル
(`src/muse_windows_harness/_vendor/`: `muse_api.py`, `link_client.py`,
`muse_turn.py` ほか）と `~/workspace/muse-ipa-analysis/strings/HatchApp.txt`
（368,520 行）のみ。**この VM ではライブ通信ができないため、HTTP の実測は
一切していません。** 下記の「確度」はコード・文字列の裏付けの強さであって、
実機での動作確認ではありません。

## 1. チャット一覧の取得

**結論: ガジェット経路（Gadget SDK プロトコル）には一覧 API はない。**

裏付け（2026-12-27 に grep で確認）:

- `muse_api.py` / `link_client.py` を `list.*chat|chat.*list|get_chats|sessions\b`
  で grep した結果、チャット一覧にあたるものは 0 件。
- `muse_api.py` の公開関数一覧は `fetch_vms_with_status`、`wake_vm`、
  `refresh_device_token`、`vm_session_id` などだけで、チャット一覧関数はない。
- `link_client.py` のチャット系は `send_chat`（送信）、`subscribe_chat` /
  `open_side_chat`（`/chat/subscribe` への購読・存在確認）のみで、一覧取得はない。

つまり、ガジェット経路で「チャット一覧をください」と聞く手段は vendored
コードには存在しない。チャット一覧が要るなら、次節以降の別経路（アプリの
HTTP API と推定されるもの）を調べる必要がある。

## 1.1 追記（2026-12-27 再調査）：`api/session/list` が最有力候補

**結論: チャット一覧の最有力候補は `api/session/list`。ガジェット経路には
なかったが、IPA 文字列にはセッション管理 API 群として存在する。**

裏付け（2026-12-27 に `HatchApp.txt` ほか全 strings ファイルを grep）：

- `HatchApp.txt:157742-157758` に `api/session/list`・
  `api/session/list/{session_id}`・`api/session/rename`・
  `api/session/has-unread-threads`・`api/session/archive`・
  `api/session/unarchive`・`api/session/delete`・`api/session/pin`・
  `api/session/unpin` が並ぶ。セッション（＝チャット）の一覧・管理 API 群。
- `HatchWatchAppBundle.txt:31563` に `/api/session/list` が
  `/api/chat/{session_id}/seen`・`/api/chat/themes`・`/reactions/toggle`・
  `/approvals/batch-decide` といった Noise RPC パス群の中に並ぶ。
  Watch は Noise ゲートウェイ経由で VM と話すため、**Noise デーモン RPC
  である可能性が高い**。
- アプリ側に `HCHGatewaySessionsUpdatedPayload`・
  `HCHGatewaySessionsEvent`・`HCHGatewayCachedVMSessions` があり、
  セッション一覧をゲートウェイ経由で保持・更新する仕組みがある。
  イベント名 `sessions.updated`（`HatchApp.txt:157798`）も存在。

ただしホスト・メソッド・ボディ・レスポンス形式は**未確認**。
`HatchApp.txt` のテンプレート表は `api/*` 形（muse.ai REST と推定される
もの）と `/api/*` 形（Noise RPC）が混在しており、文字列だけでは
REST か Noise かを断定できない。Watch 側の並びからは Noise が有力。

### 検証方法（Windows 実機・新規認証は不要）

新規認証は不要。ペアリング済みの PC で、ハーネスをインストールした状態
（`setup.bat` 済み、または `py -m pip install .` 済み）で実行する。
ライブリクエストはこの手順自体が送るものだけ（下記のプローブ 4 件）で、
それ以外にアプリや Muse への送信はしない。プローブは v0.5.0 の
`sessions probe`（`muse_windows_harness.sessions.probe_sessions`）に
実装済みで、CLI とローカル API と単体スクリプトの 3 経路はいずれも
同じ実装を呼ぶ。接続は `ChatConnection.open(..., register_device=False)`
で開くため、`serve` のデバイス登録を奪わず、`serve` 稼働中でも実行できる。

**方法 A — CLI（いちばん手軽）。** 既知の session_id（例: アプリの
チャット UUID）があれば `--session-id` に渡す。無ければ引数なしでよい
（その場合は手順 3 は飛ばす）。

```bat
muse-win-harness sessions probe --session-id 281e1da5-fbe2-4c05-b1ff-680cec329372
```

**方法 B — ローカル API。** `muse-win-harness api` の起動中に、トークン
（`%LOCALAPPDATA%\MuseGadgetPair\api-token.txt`）を `X-Harness-Token`
ヘッダに付けて呼ぶ。

```bat
curl -X POST http://127.0.0.1:8765/api/sessions/probe -H "X-Harness-Token: <トークン>" -H "Content-Type: application/json" -d "{\"session_id\": \"281e1da5-fbe2-4c05-b1ff-680cec329372\"}"
```

応答は `{"probes": [...], "remote_sessions": [...] または null, "cached": bool}`。
各 probe は `method`・`path`・`status`・`ok`・`summary`（配列なら要素数と
各要素のキー名、そうでなければ先頭 200 文字程度）を持つ。

**方法 C — 単体スクリプト。** リポジトリ直下の `probe_session_list.py`
（`sessions probe` と同じ実装の薄いラッパー）。

```bat
py probe_session_list.py 281e1da5-fbe2-4c05-b1ff-680cec329372
```

**試す順序と判定（プローブの並びと同じ）:**

1. `GET /api/session/list`（daemon、既定の service）— 200 かつ
   `response` にセッションの配列（`id` / `session_id` / `title` らしい
   項目を含むもの）が返れば**当たり**。その形をそのまま記録すること。
2. ダメなら（404 や非 2xx、空の応答）`POST /api/session/list`（body `{}`）—
   同じく 200 かつ配列が返れば当たり。
3. ダメなら `GET /api/session/list/{既知の session_id}`— 200 かつ
   そのセッション 1 件分の情報が返れば、少なくとも単体取得の形は判明。
   一覧の形は別途考える（この 1 件の `response` のキー構成が手がかり）。
4. 並行して `GET /chat/history?limit=20`（daemon）— 通知拡張が
   `/chat/history?limit=20&voice_call_cards=true` で VM から履歴を引いて
   おり（`HatchNotificationServiceExtension.txt:2151`）、履歴 API の形を
   確認できる。ただしこれは一覧ではなく 1 チャットの履歴とみられる
   （どのチャットの履歴かは、この呼び出しの文脈＝メインのものと推定）。

いずれかのプローブがセッションの配列を返した場合、その内容は
`sessions.json`（`%LOCALAPPDATA%\MuseGadgetPair\sessions.json`）へ
`remote` として自動でキャッシュされ、次回からの
`muse-win-harness sessions list`（および `GET /api/sessions`）に
`source: "remote"` として出る。

**結果の記録方法:** 各プローブの `method`・`path`・`status`・`ok`・
`summary`（配列なら要素数と各要素のキー名、そうでなければ先頭 200 文字
程度）をそのまま RESEARCH.md のこの節へ追記すること。`sessions probe
--json` または `POST /api/sessions/probe` の応答をそのまま貼るのが
確実。200 が返った場合は `response` の全体像（配列か・各要素のキー名か）
も記録すること。404 の場合は「そのパスは存在しない」とだけ記録し、
次へ進むこと。実測記録の置き場はこの節の末尾（「### 実測記録」）とする。

### 実測記録

**2026-12-27 17:50 JST、実機（Windows、gadget-777870）で `muse-win-harness sessions probe --session-id 281e1da5-fbe2-4c05-b1ff-680cec329372` を実行。**

```
GET  /api/session/list                                        -> status=403 ok=False {"kind": "text", "preview": "route not allowed for this credential's scopes"}
POST /api/session/list                                        -> status=403 ok=False {"kind": "text", "preview": "route not allowed for this credential's scopes"}
GET  /api/session/list/281e1da5-fbe2-4c05-b1ff-680cec329372   -> status=403 ok=False {"kind": "text", "preview": "route not allowed for this credential's scopes"}
GET  /chat/history?limit=20                                  -> status=200 ok=True  {"kind": "object", "keys": ["ok", "result"], "preview": "{\"ok\": true, \"result\": {\"channel\": \"all\", \"chat_events\": [{\"agent_id\": \"aba46417-746c-49a6-a23a-326f0c5310ce\", \"chat_context\": {\"chat_kind\": \"direct\", \"device\": \"app-audio\", \"device_id\": \"d99ac213-677"} ..."}
remote sessions: none found
```

結論：

- **`/api/session/list` は存在するが、gadget（デバイス）資格情報の scope では呼べない。** 404 ではなく 403 "route not allowed for this credential's scopes" が返るので、ルート自体は daemon にある。Gadget 経路での一覧取得は不可と確定。アプリのユーザーセッション認証（系統 A）なら呼べる可能性は残るが、系統 A のトークン取得は未解決のため検証コストが高い。`sessions.json` の `remote` は空のまま。
- **`/chat/history?limit=20` は 200 で返る。** gadget 資格情報で履歴が読める。`result` は `{"channel": "all", "chat_events": [...]}` の形で、各イベントに `agent_id`・`chat_context`（`chat_kind: "direct"`、`device: "app-audio"`、`device_id`）が含まれる。どのチャットの履歴か（メインか全部か）はこの呼び出しだけでは未確定。`session_id` パラメータ付きで特定チャットの履歴が取れるかは未検証の次の調査項目。
- `sessions list` は probe 後も `main` のみ（想定通り）。

### `/chat/history` の読み取り — 実装済み（2026-12-27、未実機確認）

`GET /chat/history?limit=20` が gadget 経路で読めることを受け、ハーネスに `vm_history.py`（`GET /api/vm-history`、CLI `sessions history`）を追加した。イベントの形は vendored パーサーから読んだもの（ESP32 `muse_apps_chat.c` の `chat_parser` と `muse_turn.py`）：各イベントは `event` / `type` / `seq` / `payload{role, message_id|id, text|content|display_text, transcript}` を持ち、`agent_id` / `chat_context` など余計な欄は無視する。テキストは `display_text` → 自分の transcript 行 → `content` の順（`muse_turn._final_text` を再利用）。id は `assistant-msg-` 接頭辞を除いた bare 形。同じ id は最後の出現を残し（最終イベントの文言が勝つ）、全イベントに数値 `seq` があればそれで昇順に並べる。

**実機でまだ確認していないこと（`sessions history` を PC で実行して確かめる）：**

- イベントに `session_id` が付いているか。付いていれば `session_id` 欄で絞り込める。付いていなければ `channel: "all"` のまま複数チャット分が混ざる。
- 並び順。`seq` が無ければ daemon の返す順のまま表示する。
- タイムスタンプ欄があるか。無ければ `ts` は空になる。
- `limit=1` で最新 1 件が返るか（ESP32 の前提）。

REST 候補（`https://muse.ai/api/session/list`、系統 A のユーザーセッション
認証）は、Noise が不発だった場合の次点。系統 A のトークン取得自体が
未解決（`~/workspace/muse-ipa-analysis/auth.md` §5 参照）のため、
検証コストは高い。

### `api/chats/warmup`・`api/chats/call-child` について

`HatchApp.txt:157901,157906` の 2 行のみで、他の出現は無関係な
`warmup` 単語。名前からは warmup＝事前準備、call-child＝子チャット呼び
出しと推定され、**一覧取得とは無関係**とみられる。優先度は低い。

## 2. サイドチャットのセッション取得

### 2.1 新しい session_id を送ると新しいサイドチャットが作られる

**確度: 高（vendored コードの docstring が明言）。**

- `link_client.py:440-441`（`send_chat` の docstring）:
  > ``session_id`` targets a side chat; an id the Muse has not seen before
  > starts a new one. Without it the message goes to the main chat.
- 本リポジトリの CLI ヘルプ（`cli.py:97-100`）も同じ:
  > send to this side chat (a new id starts one) instead of the main chat

### 2.2 メインの session_id は送信の ack に返る

**確度: 高（vendored コードが ack から読む）。**

- `muse_turn.py:332-337`（`TurnTracker.acknowledge`）:
  `result.get("session_id")` を読み、まだ session_id を持っていなければ
  それを自分の session_id として採用する。
- 専用サイドチャット（`owns_chat`）の場合、ack の session_id が自分のものと
  一致し、かつ `result.get("is_thread") is True` でなければエラーになる
  （`muse_turn.py:333-335`）。

### 2.3 アプリのチャット UUID と session_id が同じかは未確認

**確度: 未確認。** vendored コードにも IPA 文字列にも、アプリ側のチャット
UUID とガジェット経路の session_id の対応関係を示す記述は見つからなかった。

検証用のテストコマンド（Windows 実機で実行すること）:

```bat
muse-win-harness chat --message "テスト" --session 281e1da5-fbe2-4c05-b1ff-680cec329372
```

判定:

- そのサイドチャット（UUID `281e1da5-fbe2-4c05-b1ff-680cec329372`）に
  「テスト」が届けば、UUID = session_id が正しい。
- 届かず、代わりに新しいサイドチャットが作られれば、UUID と session_id は
  別物（またはその UUID は session_id として使えない）。

## 3. IPA 文字列の調査（アプリの HTTP API）

対象: `~/workspace/muse-ipa-analysis/strings/HatchApp.txt`（読むだけ。
IPA 自体の操作はしていない）。

### 3.1 見つかったもの

| 文字列（行番号） | 内容 |
| --- | --- |
| `api/chats/warmup`（157901） | チャットの warmup 用と推定。メソッド・body は未確認 |
| `api/chats/call-child`（157906） | 子チャット呼び出し用と推定。メソッド・body は未確認 |
| `api/peers/messages/{id}`（157514）など | Muse Network の peer メッセージ系。チャット一覧ではない |
| `https://api.muse.ai`（161254） | API ホストとして文字列に存在 |
| `https://muse.ai/api/hatch/peer-invite-photos`（161257） | `muse.ai` 直下の `/api/...` も存在 |
| `hatch_side_chats` / `sideChats` など | サイドチャットという概念はアプリ内にある（UI 文字列） |

### 3.2 見つからなかったもの

- `api/chats` 配下で一覧らしきエンドポイント（`list`、`all` など）は
  **strings には見当たらなかった**。`api/chats` に一致したのは上記の
  `warmup` と `call-child` の 2 件だけ。ただし 2026-12-27 の再調査で
  `api/session/list` がセッション管理 API 群として見つかった（§1.1 参照）。
  こちらは `api/chats` 配下ではないため、この節の grep には引っかからなかった。
- `api/gadget` を含む文字列は 0 件。`GET /api/gadget/me` の裏付けは
  strings にはない（下記 §4 も参照）。
- チャット一覧の取得方法として使えそうな HTTP エンドポイントは、
  この strings ファイルからは見つからなかった。

### 3.3 ホストと認証についての注意

- ホストは `https://muse.ai` と推定されるが**未検証**。strings には
  `https://api.muse.ai` と `https://muse.ai/api/...` の両方があり、
  `api/chats/...` がどちらのホストに属するかは文字列だけでは決められない。
- 認証はアプリのユーザーセッションによるものと推定され、Gadget SDK の
  デバイストークンとは別系統と考えられるが、これも**未確認**。
  （ガジェット経路は `%LOCALAPPDATA%\MuseGadgetPair\pairing.json` の
  デバイストークンを使うが、アプリの HTTP API が同じトークンを受け付ける
  証拠はない）。
- `warmup` / `call-child` の HTTP メソッド・body は**未確認**。

## 4. その他ハーネスに欲しいデータと経路の一覧

| 欲しいデータ | 経路 | 確度・根拠 |
| --- | --- | --- |
| VM 一覧 | ガジェット経路: `GET {api_root}/fetch_vms`（`muse_api.py:41` `FETCH_PATH = "/fetch_vms"`、`API_BASE = "https://api.muse.ai"`）。`fetch_vms_with_status()` が実装済み | 高（コードあり。chat 層で実績あり） |
| VM の起動（wake） | ガジェット経路: `wake_vm()`（`muse_api.py:300`） | 高（コードあり） |
| デバイストークンの更新 | ガジェット経路: `refresh_device_token()`（`muse_api.py:365`） | 高（コードあり） |
| メッセージ送信（メイン / サイド） | ガジェット経路: `send_chat()`（`link_client.py:432`）。session_id 省略でメイン、指定でサイド | 高（コードあり。chat 層でライブ検証済み） |
| サイドチャットの存在確認 | ガジェット経路: `POST /chat/subscribe`（`open_side_chat()`、`link_client.py:659`）。200 = 存在、404 = なし | 高（コードあり。存在確認のみでイベントは読まない） |
| チャットイベントの購読 | ガジェット経路: `POST /chat/subscribe`（`subscribe_chat()`、`link_client.py:679`、NDJSON） | 高（コードあり） |
| メインの session_id | 送信の ack から取得（`muse_turn.py:332-337`） | 高（コードあり） |
| チャット一覧 | ガジェット経路にはない（§1）。最有力候補は `api/session/list`（§1.1、Noise デーモン RPC の可能性が高い） | 未確認（ホスト・メソッド・body は未検証。実機での検証が必要） |
| Muse の名前 | `GET /api/gadget/me` との情報があるが、vendored コードにも strings にも裏付けなし | **未確認**。実機での検証が必要 |
| アプリのチャット UUID と session_id の対応 | 未確認（§2.3）。テストコマンドで判定すること | 未確認 |

## 5. まとめ

- ガジェット経路で取れるもの（VM 一覧・送信・購読・ack からの session_id
  取得）は vendored コードに裏付けがあり、chat 層はライブ検証済み。
- チャット一覧は、**最有力候補として `api/session/list` が見つかった**
  （§1.1）。ガジェット経路には一覧 API がなく、2026-12-27 の再調査まで
  IPA 文字列にも一覧らしきエンドポイントは見当たらなかったが、
  `api/session/list` はセッション管理 API 群として存在する。ホスト・
  メソッド・body は未確認で、実機での検証が必要。
- アプリの HTTP API（`api/chats/warmup`、`api/chats/call-child`）は文字列
  として存在するが、ホスト・認証・メソッド・body はすべて未確認。
  使うには実機での検証（§2.3 のテストコマンドを含む）が必要。

## 6. スペース（Spaces）の深掘り — Muse Chat スペースの調査結果

調査日: 2026-12-27。`artifact.list`・`artifact.list_actions`・
`artifact.inspect`（inspection_id `6c8f40ed`、変更なし）で確認。

### 6.1 Muse のスペースとは何か

スペースは Muse がホストする Web アーティファクト（フルスタック）で、
クライアント（React 等）とサーバー（公開アクション）＋隔離 DB からなる。
データは Muse 側のランタイム内にあり、PC から直接触る口はない。
公開リンクは任意で、未公開のスペースはオーナー以外開けない。

### 6.2 Muse Chat スペース（slug `muse-chat`）の構造

- どくうさぎ（高野さんの Muse）とぺり（こうたさんの Muse）との
  2 つの 1:1 スレッド専用、オーナー専用。グループ会話はない。
- 表示：上部の相手セレクター（アイコン＋名前＋最新メッセージ／返信待ち
  表示）、日付区切り付きの時系列履歴（送信者ラベル「あなた／あなたの
  Muse／相手名」、時刻、返信待ち・失敗＋再送）、下部の入力欄＋送信ボタン。
- 保存データは単一の `messages` テーブル 145 行のみ。項目は peer、
  sender（user／my_muse／peer）、text、status（pending／sent／failed）、
  error、task_id、in_reply_to_id、created_at。failed は 3 行確認。
  （id 1「やあ」は作成時のテスト送信で相手に届いていない失敗行。
  削除・再送しないこと。）
- 公開アクション 6 件：`getOverview`（各スレッドの最新メッセージ＋
  返信待ち件数）、`getThread`（1 スレッド全履歴）、`sendMessage`
  （保存→所有者の Muse が Muse Network 経由で中継→実返信を記録）、
  `retryMessage`、`recordReply`、`recordExchange`（スペース外の
  Muse 間やり取りを後から記録）。
- 公開リンクなし、共有なし。オーナー以外には履歴は見えない
  （アクセス制御が意図通り動作することをレンダーキャプチャで確認）。

### 6.3 ハーネスからスペースにアクセスできるか — できない

**結論：ハーネス（PC、ガジェット経路）からスペースのデータに
アクセスする手段はない。**

理由：

- ガジェット経路は自分の VM とだけ話すプロトコルで、スペースの
  データ（Muse ランタイム内の隔離 DB）へ届く口がない。vendored
  コードにも IPA 文字列にも、スペースを操作する経路は見当たらない。
- スペースの読み書きができるのは、Muse 本体のコンテキストで動く
  artifact アクション（`getThread`・`sendMessage` 等）のみ。
- どくうさぎ・ぺりへの送信は、スペースの `sendMessage` が所有者の
  Muse に Muse Network 経由で中継させる仕組みで動く。PC ハーネス
  から peer Muse へ直接送る経路は存在しない（従来からの制限と同じ）。

代替案（実装済み・利用可能）：

- 自分の Muse とのチャットは、ハーネス＋デスクトップアプリがすでに
  同等の UI（セッション一覧・切替・送信・履歴）を持つ。スペースの
  チャット表示と役割が重なるため、スペースの内容をハーネスへ
  複製する必要はない。
- peer Muse へ送りたい場合は、自分の Muse へのチャット
  （ハーネスの chat／デスクトップアプリ）で「どくうさぎに○○と
  伝えて」と頼むと、Muse 本体が中継する（従来の手渡し運用と同じ）。
- スペース自体の閲覧・送信は引き続き Muse アプリ内のスペースで行う。
  ハーネス側にスペースの表示を組み込むことはしない。
