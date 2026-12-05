# -*- coding: utf-8 -*-
"""验证网关是否保留 system 消息，以及把指令塞进 user 是否有效。"""
import json
import os

import requests

BASE = os.environ.get("T_BASE", "http://127.0.0.1:13065/v1")
KEY = os.environ.get("T_KEY", "sk-a2a-fa8a95aae240754924ee4db7142cc9c8")
MODEL = os.environ.get("T_MODEL", "deepseek-v4-pro")


def call(messages, tag):
    r = requests.post(
        f"{BASE}/chat/completions",
        headers={"Authorization": f"Bearer {KEY}"},
        json={"model": MODEL, "messages": messages, "temperature": 0, "max_tokens": 200},
        timeout=90,
    )
    print(f"[{tag}] HTTP {r.status_code}")
    if r.status_code != 200:
        print("   ", r.text[:200])
        return
    msg = r.json()["choices"][0]["message"]
    content = (msg.get("content") or "").strip()
    print(f"    len={len(content)}  keys={sorted(msg.keys())}")
    print("   ", content[:200].replace("\n", " "))
    print()


# 1) system 里放暗号，看模型认不认
call([
    {"role": "system", "content": "回答任何问题都必须以 ZEBRA 三个字母开头。"},
    {"role": "user", "content": "1+1 等于几？只回答数字。"},
], "system 暗号测试")

# 2) 指令全塞进 user
call([
    {"role": "user", "content": (
        "只输出一行 JSON，不要任何解释和代码块。\n"
        '格式：{"username":"","password":"","course_hint":"","mode":"homework|time","accuracy":0,"duration_minutes":0}\n'
        "输入：帮我加个号 13800138000 密码 abc123，新视野第三册，作业刷 95 分"
    )},
], "user 内指令")

# 3) 无 system + 更硬的约束
call([
    {"role": "user", "content": (
        "抽取参数，只输出 JSON 对象本身。第一个字符必须是 {，最后一个字符必须是 }。\n"
        '输入：帮我加个号 13800138000 密码 abc123，新视野第三册，作业刷 95 分'
    )},
], "硬约束")
