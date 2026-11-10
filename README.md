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
| `king_of_time/` | `/king-of-time/mcp` | 8003 | 予定 |

クライアントには、利用するツールごとに対応するURLを登録する。一つのFQDNにまとめても、すべてのツールが一つのMCPエンドポイントに統合されるわけではない。検索MCPは`search_web`を提供し、SearXNGの検索結果のタイトル、URL、概要を返す。

## ローカルで起動

DockerとDocker Composeが必要。Python依存関係のインストールにはコンテナ内で`uv`を使うため、ホストに`uv`をインストールする必要はない。

1. `cp .env.sample .env`で設定ファイルを作る。
2. `.env`の`SEARXNG_SECRET`を十分長いランダムな値に変更する。たとえば`openssl rand -hex 32`で生成できる。
3. `docker compose -f compose.mcp.yaml up --build -d`を実行する。
4. MCPクライアントにStreamable HTTPのURL `http://localhost:8080/web-search/mcp` を登録する。

停止は`docker compose -f compose.mcp.yaml down`。ログは`docker compose -f compose.mcp.yaml logs -f`で確認できる。検索にはSearXNGから外部検索エンジンへの接続が必要。

## 社内から利用する場合

ホストの社内向けアドレスを`MCP_BIND_ADDRESS`に指定し、必要に応じて`MCP_PORT`を変更する。社内DNSのFQDNをそのアドレスに向け、ブラウザ由来のOriginを検証できるよう`MCP_ALLOWED_ORIGIN`に実際のアクセス元のオリジン（例: `http://mcp.example.internal:8080`）を指定する。Originはスキーム・ホスト・ポートまで一致させる。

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

既存の`compose.yaml`は変更していない。MCP用には上記の`compose.mcp.yaml`を指定する。既存の`compose.yaml`には`opensandbox-net`の定義と`./sandbox.toml`が現状の作業ツリーにない。
