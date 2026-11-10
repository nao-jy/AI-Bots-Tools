# Sandbox API v1

bot_managerとOpenSandboxの間に置くHTTPサービス。MCPサーバーではない。サーバーのプロバイダー実装を追加して再デプロイしても、互換性のあるv1 APIを維持する限りbot_managerの変更は不要。現在のプロバイダー名は`OpenSandbox`。

APIサーバーはPythonで実装し、OpenSandboxへの接続には公式Python SDKを使用する。依存関係は`pyproject.toml`で管理し、コンテナイメージのビルド時にインストールする。

## 認証・設定

すべてのHTTPリクエストとWebSocket接続に`Authorization: Bearer <SANDBOX_API_TOKEN>`が必要。プロセスには`OPEN_SANDBOX_DOMAIN`と`OPEN_SANDBOX_API_KEY`も設定する。API自体はHTTPなので、信頼できるネットワーク上に配置し、必要な環境ではTLS終端とアクセス制御を追加する。APIトークンを持つクライアントはサンドボックスでコマンドを実行できる。

## HTTP契約

JSONの設定では`provider`は`/v1/providers`から得た文字列、`envs`は文字列のマップ、`allowedDomains`と`initCommands`は文字列の配列。パス中のIDはURLエンコードする。応答エラーはJSONの`error`を返す。

| メソッド・パス | 内容 |
| --- | --- |
| `GET /v1/providers` | 利用可能な`providers`配列。 |
| `POST /v1/instances` | `{provider, envs, allowedDomains, initCommands}`で新規インスタンスを作成・初期化し、`{instanceId}`を返す。 |
| `POST /v1/instances/{instanceId}/configure` | `{provider, envs, allowedDomains}`で既存インスタンスのネットワーク設定を適用する。初期化コマンドは再実行しない。 |
| `POST /v1/instances/{instanceId}/commands` | `{provider, envs, allowedDomains, command}`を実行し、`{stdout, stderr, exitCode}`を返す。 |
| `GET /v1/instances/{instanceId}/file?provider=...&path=...` | ファイルをバイナリストリームで取得する。 |
| `PUT /v1/instances/{instanceId}/file?provider=...&path=...` | `application/octet-stream`でファイルを書き込む。1回の書き込みは最大10 MiB。 |
| `POST /v1/instances/{instanceId}/commands/open-network` | `{provider, envs, allowedDomains, command}`で一時的にネットワークを開いてコマンドを実行し、元の設定に戻す。 |
| `DELETE /v1/instances/{instanceId}` | `{provider}`を受け、インスタンスを削除する。 |

APIセッションはなく、操作ごとにOpenSandboxへ接続する。bot_managerがインスタンスの共有スコープと永続IDを管理する。

## ターミナル

`WS /v1/terminals`への接続後、最初に`{type:"open", provider, instanceId, envs, allowedDomains, size:{cols,rows}}`をJSONで送る。サーバーが`{type:"ready"}`を返した後、`{type:"input",data}`と`{type:"resize",cols,rows}`を送信できる。標準出力はバイナリフレーム、終了は`{type:"exit",exitCode}`で届く。`{type:"close"}`に対してはターミナルの終了とネットワーク設定の復元を待ってから`{type:"closed"}`を返し、接続を閉じる。接続が切れた場合もサーバー側で終了と復元を試みる。

同じインスタンスへの操作はプロセス内で直列化される。ターミナルや一時的なネットワーク開放中は、同一インスタンスへの他の操作は終了を待つ。この排他はプロセス間では共有されないため、同じOpenSandboxインスタンスを複数のAPIプロセスやレプリカから操作しないこと。API再起動時はターミナル接続が切れるが、永続インスタンスへの操作は復帰後に再開できる。
