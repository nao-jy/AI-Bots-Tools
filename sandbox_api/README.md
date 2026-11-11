# Sandbox API v1 契約

この文書は、プロバイダーごとに独立したエンドポイントを持つ Sandbox API の契約を定義する。Sandbox API サーバーと bot_manager はこの契約に対応している。

Sandbox API は bot_manager とサンドボックス実行基盤の間に置く HTTP サービスであり、MCP サーバーではない。各エンドポイントは単一のプロバイダーに対応し、以下の共通 API を実装する。OpenSandbox はそのプロバイダーの一つである。

## プロバイダーの登録と接続

- 管理者が bot_manager にプロバイダーの表示名、Sandbox API のベース URL、認証情報を登録し、bot_manager が DB に保持する。認証情報は暗号化して保存する。
- ベース URL はプロバイダーの Sandbox API を指す。下記の `/v1/...` はそのベース URL に対するパスである。ベース URL がパスを含む場合、そのパスの末尾に各 API パスを結合する。
- bot_manager は登録されたプロバイダーを選択肢として扱う。`GET /v1/providers` による一覧取得は行わない。管理者による登録と DB の具体的なスキーマ・管理画面は、この Sandbox API の HTTP 契約の対象外とする。
- サンドボックスの設定と作成済みインスタンスは、作成に使用した登録済みプロバイダーに関連付ける。インスタンス ID はそのプロバイダー内でのみ有効であり、別のプロバイダーのエンドポイントには送らない。
- プロバイダーを指定する `provider` フィールドやクエリパラメーターは、HTTP と WebSocket のいずれにも含めない。

## 認証

すべての HTTP リクエストと WebSocket 接続に、該当するプロバイダーに登録された認証情報を `Authorization: Bearer <token>` として送る。API 自体は HTTP または HTTPS を使用する。信頼できないネットワークでは TLS とアクセス制御を設定する。API トークンを持つクライアントはサンドボックス内でコマンドを実行できる。

## HTTP 契約

`envs` は文字列のマップ、`allowedDomains` と `initCommands` は文字列の配列。パス中の ID は URL エンコードする。エラー応答は JSON の `error` を返す。

| メソッド・パス | 内容 |
| --- | --- |
| `POST /v1/instances` | `{envs, allowedDomains, initCommands}` で新規インスタンスを作成・初期化し、`{instanceId}` を返す。 |
| `POST /v1/instances/{instanceId}/configure` | `{envs, allowedDomains}` で既存インスタンスのネットワーク設定を適用する。初期化コマンドは再実行しない。 |
| `POST /v1/instances/{instanceId}/commands` | `{envs, allowedDomains, command}` を実行し、`{stdout, stderr, exitCode}` を返す。 |
| `GET /v1/instances/{instanceId}/file?path=...` | ファイルをバイナリストリームで取得する。 |
| `PUT /v1/instances/{instanceId}/file?path=...` | `application/octet-stream` でファイルを書き込む。1回の書き込みは最大10 MiB。 |
| `POST /v1/instances/{instanceId}/commands/open-network` | `{envs, allowedDomains, command}` で一時的にネットワークを開いてコマンドを実行し、元の設定に戻す。 |
| `DELETE /v1/instances/{instanceId}` | インスタンスを削除する。リクエストボディは不要。 |

API セッションはなく、bot_manager がインスタンスの共有スコープと永続 ID を管理する。

## ターミナル

`WS /v1/terminals` への接続後、最初に `{type:"open", instanceId, envs, allowedDomains, size:{cols,rows}}` を JSON で送る。サーバーが `{type:"ready"}` を返した後、`{type:"input",data}` と `{type:"resize",cols,rows}` を送信できる。標準出力はバイナリフレーム、終了は `{type:"exit",exitCode}` で届く。`{type:"close"}` に対してはターミナルの終了とネットワーク設定の復元を待ってから `{type:"closed"}` を返し、接続を閉じる。接続が切れた場合もサーバー側で終了と復元を試みる。

同じインスタンスへの操作は API プロセス内で直列化される。ターミナルや一時的なネットワーク開放中は、同一インスタンスへの他の操作は終了を待つ。この排他はプロセス間では共有されないため、同じインスタンスを複数の API プロセスやレプリカから操作しないこと。API 再起動時はターミナル接続が切れるが、永続インスタンスへの操作は復帰後に再開できる。
