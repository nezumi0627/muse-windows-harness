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
  `warmup` と `call-child` の 2 件だけ。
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
| チャット一覧 | ガジェット経路にはない（§1）。アプリ HTTP API にも strings からは見つからず | 未確認（§3.2 参照） |
| Muse の名前 | `GET /api/gadget/me` との情報があるが、vendored コードにも strings にも裏付けなし | **未確認**。実機での検証が必要 |
| アプリのチャット UUID と session_id の対応 | 未確認（§2.3）。テストコマンドで判定すること | 未確認 |

## 5. まとめ

- ガジェット経路で取れるもの（VM 一覧・送信・購読・ack からの session_id
  取得）は vendored コードに裏付けがあり、chat 層はライブ検証済み。
- チャット一覧と Muse の名前は、**どの経路から取るか自体が未確認**。
  ガジェット経路には一覧 API がなく、IPA 文字列にも一覧らしき
  エンドポイントは見当たらなかった。
- アプリの HTTP API（`api/chats/warmup`、`api/chats/call-child`）は文字列
  として存在するが、ホスト・認証・メソッド・body はすべて未確認。
  使うには実機での検証（§2.3 のテストコマンドを含む）が必要。
