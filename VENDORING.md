# VENDORING.md — Muse Gadget SDK の取り込み記録

## 原本

- リポジトリ: `facebookincubator/muse-gadget-sdk`
- コミット: `1c26f96`
- 取り込み範囲: `linux/src/musegadget/` 全体
- 取り込み先: `src/muse_windows_harness/_vendor/`
- 取り込み日: 2026-12-27
- ライセンス: Apache-2.0（原本のライセンスヘッダは各ファイルに残してある）

## 再ベンダー方法

`vendor.py` が正本。リポジトリ直下で実行する:

```sh
python vendor.py            # gh api 経由で commit 1c26f96 から再取得＋書き換え＋検証
python vendor.py --stage DIR  # ローカルのステージングディレクトリからコピー（各ファイルは git blob SHA で検証）
```

`vendor.py` は取得した各 blob の git blob SHA
（SHA-1 of `"blob <len>\0" + 内容`）を `vendor.py` 内の `BLOBS` 表と照合してから
書き込む。原本 SHA-256 の確認は下表の「原本 SHA-256」と照合すること:

```sh
sha256sum src/muse_windows_harness/_vendor/<ファイル>
# 取り込み直後のファイルは「取り込み後 SHA-256」と一致するはず。
# 原本と照合するには vendor.py --stage で取得した原本を使うか、
# gh api repos/facebookincubator/muse-gadget-sdk/git/blobs/<git blob SHA>
# の内容を base64 デコードして sha256sum を取る。
```

git blob SHA（`vendor.py` の `BLOBS` / `REFERENCE_BLOBS` / `EXCLUDED` に記載）は
`gh api repos/facebookincubator/muse-gadget-sdk/git/trees/1c26f96?recursive=1`
で取得したもので、取得時に全件検証済み。

## 書き換え規則（全ファイル共通）

import 文だけを書き換えた。文字列リテラル・ログ名・D-Bus パス
（`/org/musegadget/app0` など）・サービス名・コメント中の `musegadget` は
Linux 専用の名前のまま変更していない。

1. `from musegadget.X import ...` → `from muse_windows_harness._vendor.X import ...`
2. `from musegadget import X` → `from muse_windows_harness._vendor import X`
3. 例外：`__version__` と `tls` はパッケージ直下に存在するため
   `from muse_windows_harness import __version__, tls` とした。
   これは既存の Windows 適用済みファイル（`muse_api.py` / `link_client.py`）と
   同じ前例である。対象は `cli.py`・`doctor.py`・`pair.py` の3ファイル。
   `config` はこの例外に含めない（下記「取り込まなかったファイル」参照）。

## 今回取り込んだファイル（34件）

| ファイル | 原本 SHA-256 | 取り込み後 SHA-256 | 変更点 |
|---|---|---|---|
| `__main__.py` | `0a12bb0246cb2e6ca329307f29cfbba60662faf774d764437e28738358fb561b` | `7ee0cf065aec4a50c328dcda53b81f9bf17f89639f18b9e5c5437a79d76e63fe` | import書き換え |
| `ble_framing.py` | `b788a4f1f5362a9dae2d2718f976f27d52508924015cb0c46e09be5efc780222` | `b788a4f1f5362a9dae2d2718f976f27d52508924015cb0c46e09be5efc780222` | 未変更（バイト同一） |
| `ble_server.py` | `9f46db58a8da94386950d78ab34be06cb8cfbf3529185037e49f64cae8d48bb3` | `aeb5126b6ca22b29e490a74fac8143505cc50eaf3b21a381b620725eb97b1a31` | import書き換え |
| `ble_setup.py` | `e4079725735831f543d3a05c0ee815da1f7a032f6706404808ad262285d01b27` | `3be3348fe70d931f62a7665a5ddc8ec1fcdc237e1c8be1adf7bfe49802f2f9ea` | import書き換え |
| `cli.py` | `c4c19469aa3089f7a7be8a6753b5b65635cc6d3f74e93ece64842e0dc77aad4e` | `39cfe70b7c7a0f0f1e524af29e03508bd29a7fd4ed3ebfb8d6a1450b4adad903` | import書き換え |
| `data/guide.md` | `b5fadbf0ad57d8060b999a871bbe1380175cf72c5566fb430bf6a1c3196709f6` | `b5fadbf0ad57d8060b999a871bbe1380175cf72c5566fb430bf6a1c3196709f6` | 未変更（バイト同一） |
| `data/musegadget.dinit` | `11a298ab5b4f9127a57785053651acd66a579688ceecb4d3a66ceee1e5cab289` | `11a298ab5b4f9127a57785053651acd66a579688ceecb4d3a66ceee1e5cab289` | 未変更（バイト同一） |
| `data/musegadget.openrc` | `3b37a267009c8fd5a129e1af80662c253bd7bd6095c797d2f53870e203464484` | `3b37a267009c8fd5a129e1af80662c253bd7bd6095c797d2f53870e203464484` | 未変更（バイト同一） |
| `data/musegadget.service` | `0c9f823d2f1e2785d1bf1a3c619f231a3a3e16bee17affb35d559a1d1e611fa6` | `0c9f823d2f1e2785d1bf1a3c619f231a3a3e16bee17affb35d559a1d1e611fa6` | 未変更（バイト同一） |
| `data/requirements.lock` | `78495adc6d756f83e21c2acdee7e52359a5a2ebeded203154d65411045303206` | `78495adc6d756f83e21c2acdee7e52359a5a2ebeded203154d65411045303206` | 未変更（バイト同一） |
| `doctor.py` | `cb4ddc1add77cebf711f32648a0403cca873a76ca0314768dfb273ed8d777366` | `91b5fcfb89466611a488644111563d27919d5f5b81b1bb6bb8a1d5ff6a1f0e86` | import書き換え |
| `error_report.py` | `f8a59a007333799d75c01824d00c8425ce9992e36423c80033d6729a10a3790a` | `a3cc563e5c4fb8f5483320ca79a4bd7eb1a416ddb6d6dcdb3e68765c342ba9e3` | import書き換え |
| `identity.py` | `f8eeee016f3fe2562b5d1c3f758a5dbc694f33ade89cd0ee2d15d2a44cb25a54` | `e4cb109beaced6467562117073b673d75bd7de9511fe8f1d5eb3c653bdd4d083` | import書き換え |
| `network.py` | `92f6a8041542004d79621f52aae339f0157c0bc52a71b98aeb68d02c78069e69` | `0e9c165c2ef0a08c3312fc29c3676b4461fc88f0b63351ed2553a99dd444abd4` | import書き換え |
| `pair.py` | `6a88bb0e265c0717aec1d670c52745da702397bacad443a8cf35602d5cf59a54` | `7f175200d6dead07056703a0b98b9195a5b808f6a50b4059eea1682b5bfdc8ee` | import書き換え |
| `pairing.py` | `529309cb3c72c3f1c7ba6791243019511129d620c7020f19b6b5fb254c6b14f5` | `529309cb3c72c3f1c7ba6791243019511129d620c7020f19b6b5fb254c6b14f5` | 未変更（バイト同一） |
| `reaper.py` | `649cbe2b7fb3838e9a4d85121a7c9fa27416b49b5fad27543bcca6a58216a95d` | `649cbe2b7fb3838e9a4d85121a7c9fa27416b49b5fad27543bcca6a58216a95d` | 未変更（バイト同一） |
| `terminal_chat.py` | `099efbadd6fee0eea136f23160913914576a64b90d35319a58a9395ed42d230d` | `0ae97e7292954f4ff4c0596a89eb81049717a3f2235aa1842b6e284d9fcc9c83` | import書き換え |
| `terminal_chat_ui.py` | `8d480087f705e04cc14e04503a72b19e52f0410581060e174fea16d9654386c7` | `8d480087f705e04cc14e04503a72b19e52f0410581060e174fea16d9654386c7` | 未変更（バイト同一） |
| `video_call.py` | `c96c8ad6fc267d7a6b5e33d97d99d5fba16a9a661acfaaf594e0a03f212d81e1` | `47e6bf2453bc6f8dcff035772e868481407851158b8bc71985a6f66c5c68891a` | import書き換え |
| `voice_audio.py` | `b4dbf84e6c39c1e0a8a576dd49e7201fa6f5002d2e3666383f23ec4b6f4599ca` | `a893d62202407ab36f15a9a11a987bf9897dbf8ec330c462ee2bb0b9a26a7978` | import書き換え |
| `voice_call.py` | `5c899f0676e884096a6ceef1d806b81bc4c2d1bbb2d895c78424a803f8236c48` | `2cc6240c20ae636b58332143ca7645129bf16fd1e4325937fd15828fb235ebcc` | import書き換え |
| `voice_gate.py` | `886860a765ab2e9f0962760ad1ce25de2def64010b16fa99006f899d794d1390` | `886860a765ab2e9f0962760ad1ce25de2def64010b16fa99006f899d794d1390` | 未変更（バイト同一） |
| `voice_video.py` | `3506efa29fbed79d5003d4cf03aff9111658ddc0512999cc22b2ba3a7f10bbb6` | `1d063290816055d338d05ddd2278dd6a25fb638d2756c0076c25b64285db915b` | import書き換え |
| `wakeword.py` | `7d8b967abde4887ddfc8bc2f4f77a109cde5e4dfe8600039bd7e3ff1645e57e0` | `7d8b967abde4887ddfc8bc2f4f77a109cde5e4dfe8600039bd7e3ff1645e57e0` | 未変更（バイト同一） |
| `wakeword_check.py` | `15f80513c9ce981aef0840b364c9b70fb421d49df8fb93cbb365d02a0eec52a8` | `565ff353b4945a2d8121c67e4ebb52b771b19ee7ee3d01bc6d365074a8584e58` | import書き換え |
| `wakeword_input.py` | `d901d69516186cd9f0d88b4b26592c23254334158b77fdbaccaab8bccec2e114` | `6d70b5379c8669bfab8b713b1963c2ee8eecbe7c1b903c3a2648cc58a382e589` | import書き換え |
| `rtc/__init__.py` | `27f8b00c071ea7dd0aa1c34960d35a94cee20afb7572624f58692b124176419b` | `27f8b00c071ea7dd0aa1c34960d35a94cee20afb7572624f58692b124176419b` | 未変更（バイト同一） |
| `rtc/join.py` | `d14ca55aca3590617c7d31b5a7bb644cd81fd4a535edb8a2de0fefef85c054f8` | `d14ca55aca3590617c7d31b5a7bb644cd81fd4a535edb8a2de0fefef85c054f8` | 未変更（バイト同一） |
| `rtc/media.py` | `6a7a16bd4af1bd980aad3282e2bf28ef68ccf81b4f355ee40f6495678f2318e2` | `6a7a16bd4af1bd980aad3282e2bf28ef68ccf81b4f355ee40f6495678f2318e2` | 未変更（バイト同一） |
| `rtc/opus.py` | `a51456a6e0b97a2020ae2a7b0c1eeab02d782e4816fcebe787825691d086d961` | `a51456a6e0b97a2020ae2a7b0c1eeab02d782e4816fcebe787825691d086d961` | 未変更（バイト同一） |
| `rtc/rtp.py` | `de4924d090bdeb822929e23bd193357bf19f838b4b3e8d76263f4cd1edff57f3` | `de4924d090bdeb822929e23bd193357bf19f838b4b3e8d76263f4cd1edff57f3` | 未変更（バイト同一） |
| `rtc/srtp.py` | `8a19e99609693431be9a6f3114607d49c478c15acc460ee73a8b4af92da0f010` | `8a19e99609693431be9a6f3114607d49c478c15acc460ee73a8b4af92da0f010` | 未変更（バイト同一） |
| `rtc/stun.py` | `d6bf7465a9308f17285db8c47112d9e3b8bc90c4109107467aae81f970823b8e` | `d6bf7465a9308f17285db8c47112d9e3b8bc90c4109107467aae81f970823b8e` | 未変更（バイト同一） |

## 取り込まなかったファイルと理由

| ファイル | 原本 git blob SHA | 理由 |
|---|---|---|
| `executor.py` | `06984b85b37c3ee63415b91d38b8234532837a32` | 取り込み済み。Windows適用版を `_vendor/executor.py` に配置（735行から。pwd/setuid/run_as・ドロップインコマンド・チャンクアップロード世代管理を削除し現ユーザー権限で実行。シェルは `cmd.exe /c`、タイムアウト時は `taskkill /F /T`＋`proc.kill()` でツリーごと終了。制御はYOLOゲートに集約）。 |
| `fileops.py` | `fece7d01dc844ddcfc2605a21e39f6dadf716e4c` | 取り込み済み。Windows適用版を `_vendor/fileops.py` に配置（905行から。POSIX専用の私的ディレクトリ／ACL／setgid判定を削除。絶対パス必須・シンボリックリンク拒否・tempファイルは対象ディレクトリ内にランダム名で作成、の安全確認は維持。チャンク順序・SHA-256検証・原子公開（temp＋`os.replace`）を維持）。 |
| `service.py` | `1675cdb8f5d61d28e8aae52e2355f2f505568bdb` | 取り込んでいない。ハーネス側で新規実装（`muse_windows_harness/service.py`：SDKの service.py の構造を参考にし、Linux専用部分＝run-asアカウント・ローカルUnixソケット・wakeスケジューラは入れていない）。 |
| `commands.py` | `5c86bc4a7956b5e926c156bc699efec60ee4ef73` | 取り込んでいない。ハーネス側で新規実装（`muse_windows_harness/commands.py`：file.read/write/edit/delete, file.search, dir.list, shell.run の登録簿とYOLOゲート）。 |
| `tls.py` | `5dc1c6652c1622ed525917d3edc4589fa06faa3b` | パッケージ直下の `muse_windows_harness/tls.py`（Windows版、実機検証済み）が既にあるため取り込まない。`_vendor/` 内のファイルが `tls` を import する場合は `from muse_windows_harness import tls` に書き換えた。ただし Windows 版 `tls.py` は `client_context()` しか提供せず、SDK の `TrustStoreError` / `trust_store_problem()` / `trust_store_warning()` / `FIX` / `RETIRED_FIX` は無い。`doctor.py` / `pair.py` / `cli.py` がこれらを使う箇所は、Windows 適用時に別途対応が必要。 |
| `config.py` | `c94e569de01c251027b1d28e4f7f87624c2885e7` | `muse_windows_harness/state.py` が置き換え済みのため取り込まない。`state.py` は pairing/state/token 周りの API（`pairing_state` / `state_dir` / `load_json` / `save_json` / `sdk_token` 等）を持つが、`config.py` と完全同一の API ではない（例：`commands_dir` / `socket_path` / `pairing_owner` / `forget_owner` / `owner_lock` / `ERROR_REPORT_FILE` / `IDENTITY_FILE` / `PairedMeanwhile` / 状態定数 `VALID` / `INVALID` / `REJECTED` / `UNCLEAR` / `GONE` は `state.py` に無い）。そのため `config` を import するファイルは機械的な import 書き換えでは import 可能にならず、Windows 適用は別途の対応が必要（下記「既知の制限」参照）。 |
| `__init__.py`（SDK のもの） | `dd6386bdfa67e5d5b338b5befb74be5f0f650dc8` | SDK の `__init__.py` は `__version__ = "0.1.0"` を定義するだけのファイルで、ハーネス側は既にパッケージ `__init__.py` に同じ `__version__` を持つ。`_vendor/__init__.py` は既存のもの（"Vendored Muse Gadget SDK modules (Apache-2.0); see VENDORING.md."）を残した。 |

## 既存の _vendor/ ファイル（Windows 適用済み・今回は上書きしていない）

`chat.py` が依存する以下のファイルは、現在の Windows 適用済み版を優先し、
SDK 原本では上書きしていない。`vendor.py` はこれらを書き込まず、原本との
差分状態だけを報告する。

| ファイル | 原本との関係 | Windows 適用の内容 |
|---|---|---|
| `link_client.py` | 原本と差分あり | import を `muse_windows_harness` / `_vendor` 向けに書き換え。`DEFAULT_MODEL_ID = "muse-gadget-windows"`、`DEFAULT_MODEL_NAME = "Windows gadget"`、`"platform": "windows"` に変更。 |
| `muse_api.py` | 原本と差分あり | import を書き換え。User-Agent を `muse-windows-harness/{__version__}` に変更（2026-12-27、コーディネーターによる統合時の是正）。 |
| `server_hosts.py` | 原本と差分あり | `from musegadget import config` をやめ、`custom_server_hosts()` をこのファイル内に定義（`MUSEGADGET_CUSTOM_SERVER_HOSTS=1` で有効化）。 |
| `muse_turn.py` | 原本とバイト同一 | 変更なし |
| `streaming.py` | 原本とバイト同一 | 変更なし |
| `device_guide.py` | 原本とバイト同一 | 変更なし |
| `noise/__init__.py`・`_proto.py`・`envelope.py`・`framing.py`・`noise_xx.py`・`transport.py` | 原本とバイト同一 | 変更なし |

## Linux 専用部分の扱い

以下のファイルは import 書き換えのみでそのまま取り込んだ。Windows では
import されない前提。`python -m py_compile` は全ファイルで通ることを確認済み。

- BLE 関連: `ble_framing.py`・`ble_server.py`・`ble_setup.py`・`pair.py`・`pairing.py`
  （`ble_server.py` は `dbus`・BlueZ 前提）
- 音声入出力: `voice_audio.py`・`voice_call.py`・`voice_gate.py`・`voice_video.py`
  （ALSA / PortAudio 依存。`voice_audio.py` の live 音声は `musegadget[voice]` 必須）
- wakeword: `wakeword.py`・`wakeword_check.py`・`wakeword_input.py`
  （`wakeword.py` は `libmuse_wakeword.so` を `sys.prefix/lib/musegadget/` から探す）
- curses 前提: `terminal_chat_ui.py`（`terminal_chat.py` と合わせて取り込み）
- RTC: `rtc/`（`join.py`・`media.py`・`opus.py`・`rtp.py`・`srtp.py`・`stun.py`）
- その他 Linux サービス周り: `doctor.py`・`reaper.py`・`error_report.py`・`identity.py`・`network.py`
- `data/`（`guide.md`・`musegadget.dinit`・`musegadget.openrc`・`musegadget.service`・`requirements.lock`）は
  Linux 用サービス定義・ドキュメントのためバイト単位でそのままコピーし、書き換えていない。

## 既知の制限（Windows 適用の残課題）

1. **`config` を import するファイルは現状 import できない。**
   対象：`cli.py`・`doctor.py`・`error_report.py`・`identity.py`・`pair.py`・
   `terminal_chat.py`（およびこれらに依存する `ble_setup.py`・`ble_server.py`）。
   いずれも `from muse_windows_harness._vendor import config` になるが
   `_vendor/config.py` は存在しない（`state.py` が置き換え）。これらは
   `chat.py` / `cli.py`（ハーネス側）からは import されないため、現状の
   テスト・動作には影響しない。Windows で使うには `state.py` への
   対応付け（または `_vendor/config.py` 互換層の新設）が必要。
   `ble_server.py` はさらに `dbus` モジュールが無い環境では import できない
   （Linux 専用）。
2. **`_vendor/cli.py` は SDK の Linux 用 CLI であり、ハーネスの `cli.py`
   （`muse-win-harness`）とは別物。** さらに `_vendor/cli.py` は関数内 import で
   `commands`・`executor`・`service` も参照する。`executor.py` は `_vendor/` に
   Windows適用版があるが、`commands.py`・`service.py`（SDK版）は取り込んでおらず、
   上記 `config` の問題も残るため、現状は import できない。ハーネスの CLI から
   呼ぶ予定がある場合は別途設計が必要。
3. **Windows 版 `tls.py` の API 不足**（上記「取り込まなかったファイル」参照）。
   `doctor.py`・`pair.py`・`cli.py` が使う `TrustStoreError` 等が無い。
4. ~~**`muse_api.py` の User-Agent が `muse-windows-chat/...` のまま**~~ → 2026-12-27 に `muse-windows-harness/{__version__}` へ是正済み（上記表参照）。
5. **`rtc/opus.py`・`wakeword.py` 等は実行時に外部ライブラリ／共有ライブラリを
   要求する。** import 自体は通るが、Windows での実行は未検証。

## 検証結果（2026-12-27）

- `python vendor.py --stage <原本ステージング>`：34ファイルの取り込み＋
  既存12ファイルの原本照合＋`py_compile`（44ファイル）すべて成功。
- import 確認：`ble_framing`・`pairing`・`reaper`・`voice_gate`・`network`・
  `voice_call`・`voice_audio`・`video_call`・`terminal_chat_ui`・`wakeword`・
  `wakeword_check`・`wakeword_input`・`rtc`＋`rtc.*` 6モジュールの計19モジュールが
  import 可能。`config` 依存の7モジュールは上記の通り import 不可（想定内）。
- `.venv/bin/python -m pytest tests -q`：**84 passed**。
  取り込み直後の1回目のみ `tests/test_service.py` の4件が失敗したが、
  再実行では84件すべてパスし、単独実行でも6件パスした。他担当が
  `executor.py` / `fileops.py` を並行編集中のタイミングと重なった
  一時的なものと判断（失敗内容は当該テスト対象の `ValueError` で、
  本担当の変更範囲＝新規 _vendor/ ファイル＋`vendor.py`＋`VENDORING.md` とは
  無関係。`chat.py`・`state.py`・`tls.py`・`cli.py` は一切変更していない）。
