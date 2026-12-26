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
それ以外にアプリや Muse への送信はしない。

**手順 1 — プローブスクリプトを保存する。** 下記を `probe_session_list.py`
として保存する（場所はどこでもよい。ハーネスのリポジトリ直下でよい）。
`ChatConnection.open(..., register_device=False)` で開くため、`serve` の
デバイス登録を奪わず、`serve` 稼働中でも実行できる。

```python
"""Chat-list probe (RESEARCH.md §1.1). Read-only: sends no chat messages.

Usage:
    py probe_session_list.py [<known session_id>]

Prints one line per probe plus the reply body (first 2000 chars).
A 404 / non-2xx status is a normal result, not a crash: it just means
that path is not the list endpoint.
"""

import asyncio
import json
import sys

from muse_windows_harness import chat
from muse_windows_harness._vendor.noise import Header


async def main() -> int:
    known = sys.argv[1] if len(sys.argv) > 1 else None
    pairing = chat.load_pairing()  # reads %LOCALAPPDATA%\MuseGadgetPair\pairing.json
    probes = [
        # (method, path, body)
        ("GET", "/api/session/list", b""),
        ("POST", "/api/session/list", b"{}"),
        ("GET", "/chat/history?limit=20", b""),
    ]
    if known:
        probes.insert(
            2, ("GET", f"/api/session/list/{known}", b"")
        )
    async with await chat.ChatConnection.open(
        pairing, register_device=False
    ) as conn:
        for method, path, body in probes:
            # Same headers _post_chat / _read_muse_name use (x-request-id,
            # x-app-id, plus Content-Type for a JSON body).
            headers = conn.session._http_headers(
                [Header("Content-Type", "application/json")] if body else []
            )
            try:
                reply = await conn.session.request(
                    method, path, body, headers=headers
                )
            except Exception as exc:  # noqa: BLE001 — probe: report and continue
                print(f"{method} {path} -> ERROR {type(exc).__name__}: {exc}")
                continue
            print(f"{method} {path} -> status={reply.get('status')} ok={reply.get('ok')}")
            print(json.dumps(reply.get("response"), ensure_ascii=False, indent=2)[:2000])
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
```

**手順 2 — 実行する。** 既知の session_id（例: アプリのチャット UUID）が
あれば第 1 引数に渡す。無ければ引数なしでよい（その場合は手順 3 は飛ばす）。

```bat
py probe_session_list.py 281e1da5-fbe2-4c05-b1ff-680cec329372
```

**試す順序と判定（スクリプト内の probes の並びと同じ）:**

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

**結果の記録方法:** 各プローブの `status`・`ok`・`response` の先頭
（キー名だけでもよい）をそのまま RESEARCH.md のこの節へ追記すること。
200 が返った場合は `response` の全体像（配列か・各要素のキー名か）も
記録すること。404 の場合は「そのパスは存在しない」とだけ記録し、
次へ進むこと。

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
