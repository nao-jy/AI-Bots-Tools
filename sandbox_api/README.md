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
| `POST /v1/sessions` | `{provider, instanceId: string|null, envs, allowedDomains, initCommands}`を受け、`{sessionId, createdInstanceId}`を返す。既存インスタンスを開いた場合の`createdInstanceId`はnull。初期化コマンドは新規作成時のみ実行する。 |
| `DELETE /v1/sessions/{sessionId}` | APIセッションだけを解放する。インスタンスは削除しない。 |
| `POST /v1/sessions/{sessionId}/commands` | `{command}`を実行し、`{stdout, stderr, exitCode}`を返す。 |
| `GET /v1/sessions/{sessionId}/file?path=...` | ファイルをバイナリストリームで取得する。 |
| `PUT /v1/sessions/{sessionId}/file?path=...` | `application/octet-stream`でファイルを書き込む。1回の書き込みは最大10 MiB。 |
| `POST /v1/instances/{instanceId}/commands/open-network` | `{provider, envs, allowedDomains, command}`で一時的にネットワークを開いてコマンドを実行し、元の設定に戻す。 |
| `DELETE /v1/instances/{instanceId}` | `{provider}`を受け、インスタンスを削除する。 |

APIセッションはサービスのメモリ内にあり、1時間使用されないと次のアクセス時に期限切れになる。サービス再起動後は新しいセッションが必要だが、永続インスタンス自体は削除しない。bot_managerは処理終了時にAPIセッションを解放する。インスタンスの共有スコープと永続IDは引き続きbot_managerが管理する。

## ターミナル

`WS /v1/terminals`への接続後、最初に`{type:"open", provider, instanceId, envs, allowedDomains, size:{cols,rows}}`をJSONで送る。サーバーが`{type:"ready"}`を返した後、`{type:"input",data}`と`{type:"resize",cols,rows}`を送信できる。標準出力はバイナリフレーム、終了は`{type:"exit",exitCode}`で届く。`{type:"close"}`に対してはターミナルの終了とネットワーク設定の復元を待ってから`{type:"closed"}`を返し、接続を閉じる。接続が切れた場合もサーバー側で終了と復元を試みる。

サービスが複数プロセス・レプリカで動く場合、同じAPIセッションやWebSocketの要求は発行元プロセスへ送る必要がある。更新中の接続や実行中のAPIセッションは引き継がれない。クライアントはサーバーの復帰後に永続インスタンスへ再接続できる。
