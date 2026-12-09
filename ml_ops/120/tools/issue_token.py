"""LLM 推論サーバー用の JWT（HS256）を発行する

使い方: make api-token（.env の JWT_SECRET で署名する）
    uv run --project app python tools/issue_token.py --sub alice --scope chat --expires-in 3600
"""

import argparse
import os
import time

import jwt

parser = argparse.ArgumentParser()
parser.add_argument("--sub", default="local-user", help="トークンの利用者（sub クレーム）")
parser.add_argument("--scope", default="chat", help="許可する操作（スペース区切り）")
parser.add_argument("--expires-in", type=int, default=3600, help="有効期間（秒）")
args = parser.parse_args()

now = int(time.time())
claims = {
    "sub": args.sub,
    "scope": args.scope,
    "iat": now,
    "exp": now + args.expires_in,
}
print(jwt.encode(claims, os.environ["JWT_SECRET"], algorithm="HS256"))
