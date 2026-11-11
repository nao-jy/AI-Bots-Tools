# MCPツール

各ツールを独立したMCPサーバーとして実装し、内部ネットワークのリバースプロキシを通じて利用する。MCPの通信方式にはStreamable HTTPを使う。

```text
bot_manager ── 共有内部ネットワーク ── http://bot-tools/<tool>/mcp ── Nginx ── 各MCPサーバー
            ├─ http://bot-tools/sandbox
            └─ http://bot-tools/filesystem
```

| フォルダ        | 公開パス            | 内部ポート | 状態     |
| --------------- | ------------------- | ---------- | -------- |
| `web_search/`   | `/web-search/mcp`   | 8001       | 実装済み |
| `remote_files/` | `/remote-files/mcp` | 8002       | 実装済み |
| `king_of_time/` | `/king-of-time/mcp` | 8003       | 実装済み |
| `gdrive/`       | `/gdrive/mcp`       | 8004       | 実装済み |

クライアントには、利用するツールごとに対応するURLを登録する。一つの入口にまとめても、すべてのツールが一つのMCPエンドポイントに統合されるわけではない。検索MCPは`search_web`を提供する。引数は`query`と、任意の`maxResults`（1〜10、既定5）で、結果の各要素には`title`、`url`、`snippet`が含まれる。検索に失敗した場合は`error`を返す。

## ローカルで起動

DockerとDocker Composeが必要。Python依存関係のインストールにはコンテナ内で`uv`を使うため、ホストに`uv`をインストールする必要はない。

1. `cp .env.sample .env`で設定ファイルを作る。
2. `.env`の`SEARXNG_SECRET`を十分長いランダムな値に変更する。たとえば`openssl rand -hex 32`で生成できる。
3. `docker compose up --build -d`を実行する。
4. 共有ネットワークに参加するクライアントに `http://bot-tools/web-search/mcp` を登録する。

停止は`docker compose down`。ログは`docker compose logs -f`で確認できる。検索にはSearXNGから外部検索エンジンへの接続が必要。

## サービスを個別に更新する

以下はbot_toolsのリポジトリのルートで実行する。`--no-deps` を指定すると、依存先や他のサービスを再作成せずに対象だけを更新できる。対象サービス自体はコンテナの入れ替え中に短時間利用できず、実行中のリクエストや接続は切れる場合がある。依存先は起動済みであること。

MCPサーバーの更新例（Google Drive）:

```bash
docker compose up -d --build --no-deps gdrive-mcp
docker compose exec nginx nginx -t
docker compose exec nginx nginx -s reload
```

`gdrive-mcp` を `web-search-mcp`、`king-of-time-mcp`、`remote-files-mcp` に置き換えれば、それぞれを個別に更新できる。MCP向けのNginx設定は名前解決結果を読み込み時に固定するため、コンテナ再作成後に設定検証とreloadを行う。reloadはNginxコンテナの再起動ではなく、他のサービスは稼働したまま。別のMCPサーバーの名前解決に失敗すると設定検証やreloadが失敗するので、原因を解消して再実行し、必要に応じて `docker compose logs nginx` を確認する。

Filesystem APIとSandbox APIの更新:

```bash
docker compose --profile filesystem up -d --build --no-deps filesystem-api
docker compose --profile sandbox up -d --build --no-deps sandbox-api
```

この2つの接続先はNginxが動的に名前解決するため、通常はreload不要。DNSキャッシュの更新まで一時的に接続できない場合がある。Sandbox APIの更新時はターミナル接続が切れる。Remote filesとGoogle Driveでは、サーバーのメモリに保存中の一時ファイルURLも対象サーバーの再作成で無効になる。

`--no-deps` は依存サービスを更新しない。`common/` など複数サービスが使うコードを変更した場合は、影響を受けるサービスをそれぞれ再ビルドする。各ツールとAPIの契約に互換性がない変更を行う場合は、呼び出し側も対応する必要がある。

## bot_managerから利用する

ホストへのポート公開は行わない。bot_managerは共有Dockerネットワークに参加するコンテナとして起動する。ホスト上で動く開発サーバーからは `http://bot-tools` に直接接続できない。

同じDockerホスト上でbot_managerの本番Composeを使う場合は、両プロジェクトを共通ネットワークに接続する。以下は各リポジトリのルートで実行する。

1. bot_toolsで`docker compose up --build -d`を実行する。Nginxとその依存先のMCPサーバーも起動し、共有ネットワークが作成される。
2. bot_managerで`docker compose --env-file .env.prd -f infra/compose.production.yaml up -d`を実行する。既存の設定に合わせて環境ファイルを指定する。
3. bot_managerのMCPサーバー登録画面に`http://bot-tools/web-search/mcp`を登録し、対象のボットに関連付ける。

従来の手順で `docker network create bot-tools-mcp` を実行済みの場合は、更新前の構成で両プロジェクトを停止し、ほかに接続中のコンテナがないことを確認して `docker network rm bot-tools-mcp` を実行する。その後、新しいComposeでbot_toolsを起動するとネットワークが再作成される。

このURLは共通ネットワークに参加したコンテナから使う。コンテナ内の`localhost`はホストではなくそのコンテナ自身を指す。共有ネットワークはbot_toolsのComposeが管理する。停止時は先にbot_managerを切り離してからbot_toolsを停止する。別ホスト間で使う場合は、到達可能なアドレスとTLS・認証を別途設定する。

bot_managerの組み込みWeb検索は削除済み。引き続き検索を使うボットには、このMCPサーバーを登録して関連付ける。

## King of Time

共通ネットワーク内のMCPサーバーURLは`http://bot-tools/king-of-time/mcp`。コンテキストスキーマURLは`http://bot-tools/king-of-time/context-schema`。ボットの編集画面でMCPサーバーを追加し、表示されたフォームにKing of TimeのAPIキーを入力する。APIキーはボットとMCPの接続ごとに暗号化して保存され、各ツール呼び出しの`params._meta["bot_manager/context"]`で送られる。

各サーバーの`/context-schema`は、コンテキスト用のJSON Schemaを返す。bot_managerはボットの設定画面でスキーマを取得し、接続を保存するときに入力を検証する。Web検索のスキーマは空のオブジェクトを定義する。これらのエンドポイントと`bot_manager/context`は、このプロジェクト独自のMCP拡張。

従業員検索、日別勤怠、日別打刻、月別勤怠、日別スケジュール、休暇区分の6ツールを提供する。従業員検索で`employeeKey`を確認してから対象月の情報を取得する。

この構成ではMCPエンドポイント自体の利用者認証は行わず、受け取ったAPIキーをKing of Timeへ渡す。共通ネットワークに参加できる相手を信頼できる範囲に限定すること。通信経路にAPIキーと勤怠情報が流れるため、別ホスト間や信頼できないネットワークではTLSとアクセス制御を設定する。

## Sandbox API

`sandbox_api/`はMCPではない独立したHTTPサービスで、現在はOpenSandboxを提供する。Sandboxの作成・コマンド・バイナリファイル・ターミナルの共通契約は[Sandbox API v1](./sandbox_api/README.md)を参照。プロバイダーごとにエンドポイントをbot_managerの管理者が登録する。

1. bot_toolsの`.env`に十分長いランダムな`SANDBOX_API_TOKEN`を設定する。bot_toolsの`.env`にはOpenSandboxサーバーとSandbox APIで共有する`OPEN_SANDBOX_API_KEY`も設定する。どちらも例えば`openssl rand -hex 32`で生成できる。
2. bot_toolsのルートから`docker compose --profile sandbox up -d --build nginx sandbox-api`を実行する。Nginx、その依存先のMCPサーバー、OpenSandboxサーバーも起動する。
3. bot_managerの管理者設定でSandbox APIを登録する。共有ネットワーク内のURL `http://bot-tools/sandbox` を使い、ヘッダーに`Authorization: Bearer <SANDBOX_API_TOKEN>`を設定する。本番環境ではbot_managerの手順に従ってマイグレーション後、`docker compose --env-file .env.prd -f infra/compose.production.yaml up -d --build`を実行する。

OpenSandboxサーバーとその設定はbot_toolsで管理し、Sandbox APIはCompose内の`opensandbox-server:3000`に接続する。APIポートはホストに公開しない。別のOpenSandboxサーバーに接続する場合は`SANDBOX_OPEN_SANDBOX_DOMAIN`を変更できる。APIトークンを持つクライアントはSandbox内でコマンドを実行できるため、公開範囲を制限し、必要に応じてTLSを設定する。E2Bの直接連携はbot_managerから削除済み。

既存環境から移行する場合、bot_manager側で以前起動したOpenSandboxサーバーを停止・削除してからbot_tools側を起動する。`docker ps -a --filter label=com.docker.compose.service=opensandbox-server`で旧コンテナを特定し、対象を確認して`docker stop <コンテナ名>`と`docker rm <コンテナ名>`を実行する。既存のSandboxインスタンスの扱いは移行前に確認する。

## Filesystem API

`filesystem_api/`はクライアント指定のOpenDALサービスを操作する独立したPython製HTTPサービス。API契約とローカルFSのルート制限は[Filesystem API v1](./filesystem_api/README.md)を参照。bot_managerがメモリと一時ファイルの用途別設定を管理する。

1. bot_toolsの`.env`に十分長い`FILESYSTEM_API_TOKEN`を設定する。
2. bot_toolsで `docker compose --profile filesystem up -d --build nginx filesystem-api` を実行する。Nginxとその依存先のMCPサーバーも起動し、共有ネットワークが作成される。
3. bot_managerの管理者設定でFilesystem APIを登録する。共有ネットワーク内のURL `http://bot-tools/filesystem` を指定し、ヘッダーに `Authorization: Bearer <FILESYSTEM_API_TOKEN>`、contextに例えば `{"service":"fs","config":{"root":""}}` を設定する。ボットのメモリまたは組織の一時ファイル用ストレージとして登録済みAPIを選択する。

以前のURL `http://sandbox-api:8090` または `http://filesystem-api:8091` をbot_managerに登録済みの場合は、上記のNginx経由のURLへ変更する。発行済みの一時ファイルURLは発行時のAPIを参照するため、保存先を変更した後もリンクの有効期限が切れるまでは旧APIを残す。既定のファイルはbot_toolsのDockerボリューム`filesystem-data`に保存される。既存のbot_manager側のローカルデータは自動移行しない。APIポートはホストに公開しない。

## Remote filesとGoogle Drive

MCPサーバーとスキーマのパスは、それぞれ`/remote-files/mcp`と`/remote-files/context-schema`、`/gdrive/mcp`と`/gdrive/context-schema`。共通Dockerネットワークからは`http://bot-tools`を先頭に付ける。

Remote filesには、ボットとMCPの接続設定でOpenDALの`service`と`configuration`（キー・値の配列）を指定する。ローカルファイルシステムを使う場合のパスはMCPコンテナ内のパスであり、必要なディレクトリは別途ボリュームとしてマウントする。Google DriveはMCPサーバーへの接続時にGoogle OAuthの認証情報またはスレッド認証を選択する。Google OAuthには読み取りに必要な`https://www.googleapis.com/auth/drive.readonly`などのスコープを設定する。Remote filesの接続でも、OpenDALのバックエンドに必要な場合は同様にOAuthを選択できる。

Google OAuthトークンはbot_managerが取得・更新し、`_meta["bot_manager/oauth"].accessToken`に入れて対象MCPサーバーへ送る。サーバーはトークンをGoogle Driveなどの接続先へ渡す。これは閉じたネットワーク向けの独自拡張であり、MCP標準のサーバー認証ではない。MCP側で接続元を認証していないため、ネットワーク参加者を信頼できる範囲に限定すること。OAuthトークンとファイル内容を含む通信には、環境に応じてTLSを設定する。

ファイル取得ツールは最大10 MiBのファイルを各MCPサーバーのメモリに一時保存し、MCPの結果にはファイルURL（MCPエンドポイントからの相対URL）を返す。bot_managerは同じMCPサーバー上のURLをすぐに取得してファイルハンドルに変換するため、既存のファイル解析やチャット添付に利用できる。Google Workspaceのファイルは利用可能な形式へエクスポートする。

URLはランダムなトークンを含み、有効期間は5分。URLを知っていれば取得できるため、トークンを認証情報として扱う。NginxとMCPサーバーのアクセスログにはファイルURLを記録しない。一時ファイルの合計は各サーバー64 MiBまでで、容量不足時は取得エラーを返す。サーバーの再起動でURLは無効になる。複数プロセスや複数レプリカで運用する場合は、URLの発行元と取得先が同じプロセスになるようにするか、共有ストレージに変更する。

## ネットワーク

`default` と `bot-tools-mcp` はDockerの内部ネットワーク。NginxとWeb検索MCPは内部ネットワークだけに接続し、ホストにポートを公開しない。外部接続が必要なSearXNG、King of Time、Remote files、Google Drive、Filesystem API、OpenSandbox関連サービスは別の `egress` ネットワークにも接続するため、システム全体がインターネットから隔離されるわけではない。OpenSandboxが作成する実行用コンテナの通信はOpenSandbox側の設定に従う。

Sandbox APIとFilesystem APIはNginx経由で利用し、両APIは共有ネットワークには直接参加しない。オプションのAPIが未起動のときは、そのパスへのリクエストはエラーになるが、NginxとMCPは起動できる。共有ネットワークに参加できるコンテナは、認証のないMCPエンドポイントにアクセスできる。ネットワーク参加者を信頼できる範囲に限定する。Sandbox APIとFilesystem APIはBearerトークンで認証する。通信はHTTPであり、別ホストや信頼できないネットワークで使う場合はTLS・認証などを別途用意する。

既存の `bot-tools-mcp` ネットワークは内部ネットワークへの変更に伴い再作成が必要。両プロジェクトとほかの接続中コンテナを停止・切断してから、bot_toolsで `docker compose --profile sandbox --profile filesystem down` を実行し、ネットワークが残っていれば `docker network rm bot-tools-mcp` で削除する。その後bot_tools、bot_managerの順に起動する。ボリュームを消す `-v` は指定しない。

## 実装方針

- 各フォルダにMCPサーバーと、そのツール固有の処理を置く。Pythonを使う場合は`uv`で依存関係を管理する。
- リバースプロキシは外部パスを各サーバーのMCPエンドポイントに転送する。MCPのPOST、GET、DELETEやストリーミング通信に対応させる。
- コンテナ間の内部ネットワークで各サーバーに接続し、各サーバーのポートを外部公開しない。ポートをホストにも公開する場合は、必要に応じてループバックに限定する。
- 外部に公開する場合はHostおよびOriginの検証と、HTTPS・認証・アクセス制御を利用環境に合わせて追加する。
- 認証情報は環境変数などで渡し、リポジトリに保存しない。
- MCPサーバー側のコンテキストとOAuthトークンの取得は`common/credentials.py`に集約する。現在はリクエストの`_meta`から取得し、呼び出しごとに読み取る。bot_manager側の認証情報の解決とOAuthメタデータの生成は`app/.server/features/mcp-credentials.ts`に集約している。

## 実装前に決めること

- 各ツールで提供する具体的な操作と、その接続先・認証方法。
- 利用範囲、FQDN、TLS終端、認証方式と、利用するMCPクライアント。
- 使用するリバースプロキシとデプロイ環境。
