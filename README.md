# muse-windows-harness

Windows 常駐ハーネス for Muse。自分の Muse とチャットしたり、Muse から自分の Windows PC を操作させたりするためのツールです。

- `chat`: Muse とチャットする（対話式・1回送信）
- `serve`: 常駐サービスとして起動し、Muse からの PC 操作コマンド（ファイル操作・シェル実行など）を受け付ける

> **実機未検証です。** このリポジトリの chat 層は muse-windows-chat から引き継いだもので、ライブ通信の検証はそちらで済んでいますが、このハーネスとしての動作（特に `serve`）は Windows 実機での初回確認がまだです。PC での初回確認が必要です。

> **開発中のスナップショットです。** 2026-12-27 01:45 JST 時点で `chat` は実装済みですが、`serve` コマンドはまだ実装されていません（並行で実装中）。下記の `serve` の説明は決まっている仕様です。実装が入るまでは `muse-win-harness serve` は使えません。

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

### pip でインストール

```bat
py -m pip install git+https://github.com/nezumi0627/muse-windows-harness.git
```

### exe をビルドして使う（Python 不要で配布できる形）

リポジトリ直下で `build.bat` を実行します。PyInstaller は Linux から Windows 用 .exe をクロスビルドできないため、**必ず Windows PC 上で**実行してください。

```bat
build.bat
```

これで `dist\muse-win-harness.exe` ができます。以降は `muse-win-harness` の代わりに `dist\muse-win-harness.exe` を使います。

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
- `serve` は切断時に終了コード 1 で終了します（自動再接続はありません）。起動し直してください。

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
