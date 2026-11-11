# Filesystem API v1

OpenDALサービスを操作する独立したPython製HTTPサービス。用途やパスの割り当てはクライアントが決め、操作のたびにファイルシステムのコンテキストを送る。セッションは使わない。

すべてのリクエストに `Authorization: Bearer <FILESYSTEM_API_TOKEN>` が必要。コンテキストには外部ストレージの認証情報を含められるため、信頼できるネットワークに置き、必要に応じてTLSとアクセス制御を設定する。トークンを持つクライアントは指定したサービスを操作できる。

## コンテキスト

`GET /context-schema`はコンテキストのJSON Schemaを返す。各操作には`{"service":"fs", "config":{"root":"example"}}`のようなオブジェクトを渡す。`service`はOpenDALサービス名、`config`はそのサービスの設定を表す文字列のマップ。URLには設定を含めない。

OpenDALの`memory`サービスはインスタンスごとにデータを保持するため、操作ごとにインスタンスを生成するこのAPIでは利用できない。`fs`、S3などの永続バックエンドを使う。

## ローカルFSの制限

`FILESYSTEM_FS_ROOT`（既定 `/data`）をローカルFSの基準ディレクトリとする。`fs`サービスの`config.root`はこの基準からの相対ディレクトリを指定する。未指定または空文字列なら基準ディレクトリそのものを使用する。絶対パス、`..`、シンボリックリンクによる基準外への移動を拒否する。`fs`以外のサービスでは`config`をそのままOpenDALに渡す。

## HTTP契約

操作対象のパスは設定されたルートからの相対パスで、`..`は使えない。各操作はPOSTで、書き込み以外のボディは`application/json`。書き込みは`multipart/form-data`で`context`（JSON文字列）、`path`（文字列）、`file`（バイナリ）を送る。エラー応答はJSONの`error`を返す。

| パス | ボディと操作 |
| --- | --- |
| `/v1/read` | `{context,path}`。バイナリ取得。存在しない場合は404。 |
| `/v1/write` | 上記multipartでバイト列を書き込む。 |
| `/v1/delete` | `{context,path}`。`{deleted: boolean}`を返す。 |
| `/v1/list` | `{context,prefix,mode?}`。省略時または `mode: "recursive"` は `prefix` に一致するファイルを再帰的に `{entries:[{path,size,updatedAt}]}` で返す。`mode: "directory"` は `prefix` が示すディレクトリの直下のファイルとディレクトリを `{entries:[{path,type,size,updatedAt}]}` で返す。`prefix` はルートでは空文字、それ以外は `/` で終わる相対パス。`type` は `file` または `directory`。ディレクトリの `size` と、日時を取得できない場合の `updatedAt` は `null`。 |
| `/v1/rename` | `{context,from,to}`でファイルを移動する。 |
