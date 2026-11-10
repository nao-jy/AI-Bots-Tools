# Filesystem API v1

任意のOpenDALサービスを操作する独立したPython製HTTPサービス。クライアントがサービス名と設定を渡してファイルシステムを開き、取得したセッションに対して読み書きする。用途やパスの割り当てはクライアントが決める。

すべてのリクエストに `Authorization: Bearer <FILESYSTEM_API_TOKEN>` が必要。設定には外部ストレージの認証情報を含められるため、信頼できるネットワークに置き、必要に応じてTLSとアクセス制御を設定する。トークンを持つクライアントは指定したサービスを操作できる。

## ローカルFSの制限

`FILESYSTEM_FS_ROOT`（既定 `/data`）をローカルFSの基準ディレクトリとする。`fs`サービスの`config.root`はこの基準からの相対ディレクトリを指定する。未指定または空文字列なら基準ディレクトリそのものを使用する。絶対パス、`..`、シンボリックリンクによる基準外への移動を拒否する。`fs`以外のサービスでは`config`をそのままOpenDALに渡す。

## HTTP契約

`POST /v1/filesystems`に`{service: string, config: {string: string}}`を渡し、`{sessionId}`を受け取る。設定はリクエストボディに指定し、URLには含めない。以降のパスの`{id}`はセッションIDを示す。操作対象のパスは設定されたルートからの相対パスで、`..`は使えない。エラー応答はJSONの`error`を返す。

| メソッド・パス | 操作 |
| --- | --- |
| `GET /v1/filesystems/{id}/file?path=...` | バイナリ取得。存在しない場合は404。 |
| `PUT /v1/filesystems/{id}/file?path=...` | リクエストボディのバイト列を書き込む。 |
| `DELETE /v1/filesystems/{id}/file?path=...` | `{deleted: boolean}`を返す。 |
| `GET /v1/filesystems/{id}/list?prefix=...` | 一致するファイルの`{entries:[{path,size,updatedAt}]}`を返す。 |
| `POST /v1/filesystems/{id}/rename` | `{from,to}`でファイルを移動する。 |
| `DELETE /v1/filesystems/{id}` | セッションを解放する。保存データは削除しない。 |

永続バックエンドのセッションは1時間使用されないと期限切れになる。存在しないセッションへの応答は404で`X-Filesystem-Session: missing`ヘッダーを付ける。サービス再起動後もセッションは失われるので、クライアントは再作成する。`memory`バックエンドは明示的に解放されるかサービスが停止するまで保持され、再起動後のデータは失われる。
