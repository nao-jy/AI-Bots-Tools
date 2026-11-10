# MCPツール

各ツールを独立したMCPサーバーとして実装し、リバースプロキシを通じて一つのFQDNから利用する。MCPの通信方式にはStreamable HTTPを使う。

```text
MCPクライアント
  └─ https://<FQDN>/web-search/mcp   ─┐
  └─ https://<FQDN>/remote-files/mcp ├─ リバースプロキシ ─ 各MCPサーバー
  └─ https://<FQDN>/king-of-time/mcp ─┘
```

| フォルダ | 公開パス | 内部ポート | 状態 |
| --- | --- | --- | --- |
| `web_search/` | `/web-search/mcp` | 8001 | 実装済み |
| `remote_files/` | `/remote-files/mcp` | 8002 | 予定 |
| `king_of_time/` | `/king-of-time/mcp` | 8003 | 実装済み |

クライアントには、利用するツールごとに対応するURLを登録する。一つのFQDNにまとめても、すべてのツールが一つのMCPエンドポイントに統合されるわけではない。検索MCPは`search_web`を提供する。引数は`query`と、任意の`maxResults`（1〜10、既定5）で、結果の各要素には`title`、`url`、`snippet`が含まれる。検索に失敗した場合は`error`を返す。

## ローカルで起動

DockerとDocker Composeが必要。Python依存関係のインストールにはコンテナ内で`uv`を使うため、ホストに`uv`をインストールする必要はない。

1. `cp .env.sample .env`で設定ファイルを作る。
2. `.env`の`SEARXNG_SECRET`を十分長いランダムな値に変更する。たとえば`openssl rand -hex 32`で生成できる。
3. `docker compose up --build -d`を実行する。
4. ホスト上のMCPクライアントにStreamable HTTPのURL `http://localhost:8081/web-search/mcp` を登録する。

停止は`docker compose down`。ログは`docker compose logs -f`で確認できる。検索にはSearXNGから外部検索エンジンへの接続が必要。ポート8081は既存サービスとの競合を避けるための設定。

## bot_managerから利用する

ホスト上でbot_managerを起動している場合は、MCPサーバーの登録画面に`http://localhost:8081/web-search/mcp`を登録し、対象のボットに関連付ける。

同じDockerホスト上でbot_managerの本番Composeを使う場合は、両プロジェクトを共通ネットワークに接続する。以下は各リポジトリのルートで実行する。

1. 一度だけ`docker network create bot-tools-mcp`を実行する。
2. bot_toolsで`docker compose -f compose.yaml -f compose.bot-manager.yaml up --build -d`を実行する。
3. bot_managerで`docker compose --env-file .env.prd -f infra/compose.production.yaml -f infra/compose.bot-tools.yaml up -d`を実行する。既存の設定に合わせて環境ファイルを指定する。
4. bot_managerのMCPサーバー登録画面に`http://bot-tools-mcp/web-search/mcp`を登録し、対象のボットに関連付ける。

このURLは共通ネットワークに参加したコンテナから使う。コンテナ内の`localhost`はホストではなくそのコンテナ自身を指す。共通ネットワークは明示的に作成・管理するため、Composeを停止しても残る。不要になったら両プロジェクトを切り離してから`docker network rm bot-tools-mcp`で削除できる。別ホスト間で使う場合は、到達可能なアドレスとTLS・認証を別途設定する。

bot_managerの組み込みWeb検索は削除済み。引き続き検索を使うボットには、このMCPサーバーを登録して関連付ける。

## King of Time

MCPサーバーのURLは、ホスト上からは`http://localhost:8081/king-of-time/mcp`、上記の共通ネットワーク内からは`http://bot-tools-mcp/king-of-time/mcp`。bot_managerのMCPサーバー登録画面の「ツールのコンテキスト（JSON）」に`{"apiKey":"<King of Time APIキー>"}`を設定する。bot_managerはコンテキストを暗号化して保存し、各ツール呼び出しの`params._meta["bot_manager/context"]`で送る。異なるAPIキーを使う場合は、それぞれ別のMCPサーバーとして登録する。

各サーバーの`/context-schema`は、コンテキスト用のJSON Schemaを返す（例: `http://localhost:8081/king-of-time/context-schema`）。bot_managerはコンテキストが設定されたサーバーを保存するときにこのスキーマを取得し、入力を検証する。Web検索のスキーマは空のオブジェクトを定義する。これらのエンドポイントと`bot_manager/context`は、このプロジェクト独自のMCP拡張。

従業員検索、日別勤怠、日別打刻、月別勤怠、日別スケジュール、休暇区分の6ツールを提供する。従業員検索で`employeeKey`を確認してから対象月の情報を取得する。bot_managerの組み込みKing of Timeツールは削除済み。既存の設定は自動移行されないため、MCPサーバーを登録し、APIキーと各ボットへの関連付けを設定する。不要になった旧ToolSet設定はボットの編集画面から削除できる。

この構成ではMCPエンドポイント自体の利用者認証は行わず、受け取ったAPIキーをKing of Timeへ渡す。共通ネットワークに参加できる相手を信頼できる範囲に限定すること。通信経路にAPIキーと勤怠情報が流れるため、別ホスト間や信頼できないネットワークではTLSとアクセス制御を設定する。

## 社内から利用する場合

ホストの社内向けアドレスを`MCP_BIND_ADDRESS`に指定し、必要に応じて`MCP_PORT`を変更する。社内DNSのFQDNをそのアドレスに向け、ブラウザから利用する場合は`MCP_ALLOWED_ORIGIN`にクライアントのページのオリジンを指定する。Originはスキーム・ホスト・ポートまで一致させる。

現在のNginx設定はHTTPで、MCPの認証はない。社内公開する前に、ネットワークのアクセス制限と、環境に合ったTLS・認証を別途設定する。SearXNGとMCPサーバーのポートはホストへ公開していない。

## 実装方針

- 各フォルダにMCPサーバーと、そのツール固有の処理を置く。Pythonを使う場合は`uv`で依存関係を管理する。
- リバースプロキシは外部パスを各サーバーのMCPエンドポイントに転送する。MCPのPOST、GET、DELETEやストリーミング通信に対応させる。
- コンテナ間の内部ネットワークで各サーバーに接続し、各サーバーのポートを外部公開しない。ポートをホストにも公開する場合は、必要に応じてループバックに限定する。
- 公開するFQDNに合わせてHostおよびOriginの検証を設定する。HTTPSと認証・アクセス制御は公開範囲と利用するクライアントに合わせて決める。
- 認証情報は環境変数などで渡し、リポジトリに保存しない。

## 実装前に決めること

- 各ツールで提供する具体的な操作と、その接続先・認証方法。
- 利用範囲、FQDN、TLS終端、認証方式と、利用するMCPクライアント。
- 使用するリバースプロキシとデプロイ環境。
