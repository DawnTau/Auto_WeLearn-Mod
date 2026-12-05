# -*- coding: utf-8 -*-
"""一次性迁移：给功能上线前添加的账号补 created_at。

补的值是服务部署时间（2026-12-05T19:01:00+08:00），
因为那几个账号确实是在这之后加的，但具体分钟没记录。
"""
import json
import pathlib
import sys

PATH = pathlib.Path(r"C:\auto-welearn-data\accounts.json")
FALLBACK = "2026-12-05T19:01:00+08:00"

data = json.loads(PATH.read_text(encoding="utf-8"))
changed = 0
for acc in data.get("accounts", []):
    if not acc.get("created_at"):
        acc["created_at"] = FALLBACK
        changed += 1

PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"backfilled={changed} total={len(data.get('accounts', []))}")
