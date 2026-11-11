# MCPツール

各ツールを独立したMCPサーバーとして実装し、リバースプロキシを通じて一つのFQDNから利用する。MCPの通信方式にはStreamable HTTPを使う。

```text
MCPクライアント
  └─ https://<FQDN>/web-search/mcp   ─┐
  └─ https://<FQDN>/remote-files/mcp ├─ リバースプロキシ ─ 各MCPサーバー
  └─ https://<FQDN>/king-of-time/mcp │
  └─ https://<FQDN>/gdrive/mcp       ─┘
```

| フォルダ | 公開パス | 内部ポート | 状態 |
| --- | --- | --- | --- |
| `web_search/` | `/web-search/mcp` | 8001 | 実装済み |
| `remote_files/` | `/remote-files/mcp` | 8002 | 実装済み |
| `king_of_time/` | `/king-of-time/mcp` | 8003 | 実装済み |
| `gdrive/` | `/gdrive/mcp` | 8004 | 実装済み |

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

MCPサーバーのURLは、ホスト上からは`http://localhost:8081/king-of-time/mcp`、上記の共通ネットワーク内からは`http://bot-tools-mcp/king-of-time/mcp`。MCPサーバー登録画面のコンテキストスキーマURLには、対応する`http://localhost:8081/king-of-time/context-schema`または`http://bot-tools-mcp/king-of-time/context-schema`を設定する。ボットの編集画面でMCPサーバーを追加し、表示されたフォームにKing of TimeのAPIキーを入力する。APIキーはボットとMCPの接続ごとに暗号化して保存され、各ツール呼び出しの`params._meta["bot_manager/context"]`で送られる。

各サーバーの`/context-schema`は、コンテキスト用のJSON Schemaを返す。bot_managerはボットの設定画面でスキーマを取得し、接続を保存するときに入力を検証する。Web検索のスキーマは空のオブジェクトを定義する。これらのエンドポイントと`bot_manager/context`は、このプロジェクト独自のMCP拡張。

従業員検索、日別勤怠、日別打刻、月別勤怠、日別スケジュール、休暇区分の6ツールを提供する。従業員検索で`employeeKey`を確認してから対象月の情報を取得する。

この構成ではMCPエンドポイント自体の利用者認証は行わず、受け取ったAPIキーをKing of Timeへ渡す。共通ネットワークに参加できる相手を信頼できる範囲に限定すること。通信経路にAPIキーと勤怠情報が流れるため、別ホスト間や信頼できないネットワークではTLSとアクセス制御を設定する。

## Sandbox API

`sandbox_api/`はMCPではない独立したHTTPサービスで、現在はOpenSandboxを提供する。Sandboxの作成・コマンド・バイナリファイル・ターミナルの共通契約は[Sandbox API v1](./sandbox_api/README.md)を参照。プロバイダーごとにエンドポイントをbot_managerの管理者が登録する。

1. bot_toolsの`.env`に十分長いランダムな`SANDBOX_API_TOKEN`を設定する。bot_toolsの`.env`にはOpenSandboxサーバーとSandbox APIで共有する`OPEN_SANDBOX_API_KEY`も設定する。どちらも例えば`openssl rand -hex 32`で生成できる。
2. `docker network create bot-tools-mcp`を一度実行する（MCP用に作成済みなら不要）。
3. bot_toolsのルートから`docker compose --profile sandbox -f compose.yaml -f compose.bot-manager.yaml up -d --build sandbox-api`を実行する。OpenSandboxサーバーも起動する。Sandbox APIだけを起動する場合、MCPサーバーは起動しない。
4. bot_managerの管理者設定でSandbox APIを登録する。開発環境のURLは`http://localhost:8090`、本番Composeでは`http://sandbox-api:8090`を使い、ヘッダーに`Authorization: Bearer <SANDBOX_API_TOKEN>`を設定する。本番環境ではbot_managerの手順に従ってマイグレーション後、`docker compose --env-file .env.prd -f infra/compose.production.yaml -f infra/compose.bot-tools.yaml up -d --build`を実行する。以後もComposeを更新するときは共有ネットワーク用overrideを指定する。

OpenSandboxサーバーとその設定はbot_toolsで管理し、Sandbox APIはCompose内の`opensandbox-server:3000`に接続する。APIポートは既定でホストのループバックにのみ公開する。別構成では`SANDBOX_OPEN_SANDBOX_DOMAIN`と`SANDBOX_API_BIND_ADDRESS`を変更できる。APIトークンを持つクライアントはSandbox内でコマンドを実行できるため、公開範囲を制限し、必要に応じてTLSを設定する。E2Bの直接連携はbot_managerから削除済み。

既存環境から移行する場合、bot_manager側で以前起動したOpenSandboxサーバーを停止・削除してからbot_tools側を起動する。`docker ps -a --filter label=com.docker.compose.service=opensandbox-server`で旧コンテナを特定し、対象を確認して`docker stop <コンテナ名>`と`docker rm <コンテナ名>`を実行する。既存のSandboxインスタンスの扱いは移行前に確認する。

## Filesystem API

`filesystem_api/`はクライアント指定のOpenDALサービスを操作する独立したPython製HTTPサービス。API契約とローカルFSのルート制限は[Filesystem API v1](./filesystem_api/README.md)を参照。bot_managerがメモリと一時ファイルの用途別設定を管理する。

1. bot_toolsの`.env`に十分長い`FILESYSTEM_API_TOKEN`を設定する。
2. 共有ネットワーク`bot-tools-mcp`を作成済みにする。bot_toolsで `docker compose --profile filesystem -f compose.yaml -f compose.bot-manager.yaml up -d --build filesystem-api` を実行する。
3. bot_managerの管理者設定でFilesystem APIを登録する。開発環境のURLは `http://localhost:8091`、本番Composeでは `http://filesystem-api:8091` を指定し、ヘッダーに `Authorization: Bearer <FILESYSTEM_API_TOKEN>`、contextに例えば `{"service":"fs","config":{"root":""}}` を設定する。ボットのメモリまたは組織の一時ファイル用ストレージとして登録済みAPIを選択する。

発行済みの一時ファイルURLは発行時のAPIを参照するため、保存先を変更した後もリンクの有効期限が切れるまでは旧APIを残す。既定のファイルはbot_toolsのDockerボリューム`filesystem-data`に保存される。既存のbot_manager側のローカルデータは自動移行しない。サービスは既定でポートをホストのループバックに公開する。

## Remote filesとGoogle Drive

MCPサーバーとスキーマのパスは、それぞれ`/remote-files/mcp`と`/remote-files/context-schema`、`/gdrive/mcp`と`/gdrive/context-schema`。ホスト上のbot_managerからは`http://localhost:8081`、共通Dockerネットワークからは`http://bot-tools-mcp`を先頭に付ける。

Remote filesには、ボットとMCPの接続設定でOpenDALの`service`と`configuration`（キー・値の配列）を指定する。ローカルファイルシステムを使う場合のパスはMCPコンテナ内のパスであり、必要なディレクトリは別途ボリュームとしてマウントする。Google DriveはMCPサーバーへの接続時にGoogle OAuthの認証情報またはスレッド認証を選択する。Google OAuthには読み取りに必要な`https://www.googleapis.com/auth/drive.readonly`などのスコープを設定する。Remote filesの接続でも、OpenDALのバックエンドに必要な場合は同様にOAuthを選択できる。

Google OAuthトークンはbot_managerが取得・更新し、`_meta["bot_manager/oauth"].accessToken`に入れて対象MCPサーバーへ送る。サーバーはトークンをGoogle Driveなどの接続先へ渡す。これは閉じたネットワーク向けの独自拡張であり、MCP標準のサーバー認証ではない。MCP側で接続元を認証していないため、ネットワーク参加者を信頼できる範囲に限定すること。OAuthトークンとファイル内容を含む通信には、環境に応じてTLSを設定する。

ファイル取得ツールは最大10 MiBのファイルを各MCPサーバーのメモリに一時保存し、MCPの結果にはファイルURL（MCPエンドポイントからの相対URL）を返す。bot_managerは同じMCPサーバー上のURLをすぐに取得してファイルハンドルに変換するため、既存のファイル解析やチャット添付に利用できる。Google Workspaceのファイルは利用可能な形式へエクスポートする。

URLはランダムなトークンを含み、有効期間は5分。URLを知っていれば取得できるため、トークンを認証情報として扱う。NginxとMCPサーバーのアクセスログにはファイルURLを記録しない。一時ファイルの合計は各サーバー64 MiBまでで、容量不足時は取得エラーを返す。サーバーの再起動でURLは無効になる。複数プロセスや複数レプリカで運用する場合は、URLの発行元と取得先が同じプロセスになるようにするか、共有ストレージに変更する。

## 社内から利用する場合

ホストの社内向けアドレスを`MCP_BIND_ADDRESS`に指定し、必要に応じて`MCP_PORT`を変更する。社内DNSのFQDNをそのアドレスに向け、ブラウザから利用する場合は`MCP_ALLOWED_ORIGIN`にクライアントのページのオリジンを指定する。Originはスキーム・ホスト・ポートまで一致させる。

現在のNginx設定はHTTPで、MCPの認証はない。社内公開する前に、ネットワークのアクセス制限と、環境に合ったTLS・認証を別途設定する。SearXNGとMCPサーバーのポートはホストへ公開していない。

## 実装方針

- 各フォルダにMCPサーバーと、そのツール固有の処理を置く。Pythonを使う場合は`uv`で依存関係を管理する。
- リバースプロキシは外部パスを各サーバーのMCPエンドポイントに転送する。MCPのPOST、GET、DELETEやストリーミング通信に対応させる。
- コンテナ間の内部ネットワークで各サーバーに接続し、各サーバーのポートを外部公開しない。ポートをホストにも公開する場合は、必要に応じてループバックに限定する。
- 公開するFQDNに合わせてHostおよびOriginの検証を設定する。HTTPSと認証・アクセス制御は公開範囲と利用するクライアントに合わせて決める。
- 認証情報は環境変数などで渡し、リポジトリに保存しない。
- MCPサーバー側のコンテキストとOAuthトークンの取得は`common/credentials.py`に集約する。現在はリクエストの`_meta`から取得し、呼び出しごとに読み取る。bot_manager側の認証情報の解決とOAuthメタデータの生成は`app/.server/features/mcp-credentials.ts`に集約している。

## 実装前に決めること

- 各ツールで提供する具体的な操作と、その接続先・認証方法。
- 利用範囲、FQDN、TLS終端、認証方式と、利用するMCPクライアント。
- 使用するリバースプロキシとデプロイ環境。
