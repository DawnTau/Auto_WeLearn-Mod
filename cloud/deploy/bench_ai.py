# -*- coding: utf-8 -*-
"""AI 识别能力基准测试：同一批句子跑多个模型，按字段比对准确率。"""
import json
import os
import sys
import time

os.environ.setdefault("AUTOWL_DATA", os.path.join(os.environ["TEMP"], "autowl-bench"))
sys.path.insert(0, r"C:\Users\ASUS\Desktop\Auto_WeLearn-修改版")

import requests
import cloud.assistant as a

CTX = "账号=13800138000；课本=新视野大学英语视听说教程 3；模式=刷时长；时长=600 分钟（总共）"
HIST = [
    {"role": "user", "content": "加账号 13800138000 密码 pw1234，刷视听说，600 分钟"},
    {"role": "assistant", "content": "1 本，总共 600 分钟：《新视野大学英语视听说教程 3》。任务已启动"},
]

# (输入, 期望字段, 是否带上下文)
CASES = [
    ("加账号 13800138000 密码 abc123，新视野第三册，作业刷 95 分",
     {"action": "add_and_run", "username": "13800138000", "password": "abc123",
      "course_hints": ["新视野第三册"], "mode": "homework", "accuracy": 95}, False),
    ("给 13800138000 刷 800 分钟",
     {"action": "run", "username": "13800138000", "mode": "time",
      "duration_minutes": 800, "duration_scope": "total"}, False),
    ("把视听说和综合教程都刷 600 分钟",
     {"action": "run", "course_hints": ["视听说", "综合教程"], "mode": "time",
      "duration_minutes": 600, "duration_scope": "total"}, True),
    ("每个单元刷 30 分钟",
     {"action": "run", "mode": "time", "duration_minutes": 30, "duration_scope": "per_unit"}, True),
    ("每本刷 400 分钟",
     {"action": "run", "mode": "time", "duration_minutes": 400, "duration_scope": "per_course"}, True),
    ("再刷一次",
     {"action": "run", "course_hints": []}, True),
    ("改成作业 88 分",
     {"action": "run", "mode": "homework", "accuracy": 88}, True),
    ("停止 13800138000",
     {"action": "stop", "username": "13800138000"}, False),
    ("有哪些账号",
     {"action": "list"}, False),
    ("那个号现在什么状态",
     {"action": "list"}, True),
]


def compare(plan, expect):
    bad = []
    for k, v in expect.items():
        got = plan.get(k)
        if k == "course_hints":
            got_set = {str(x) for x in (got or [])}
            exp_set = {str(x) for x in v}
            # 允许「视听说」匹配「新视野大学英语视听说教程 3」这类包含关系
            ok = got_set == exp_set or (not exp_set and not got_set)
            if not ok:
                bad.append(f"{k}: 期望{v} 实际{got}")
        elif got != v:
            bad.append(f"{k}: 期望{v!r} 实际{got!r}")
    return bad


def run_model(model):
    a.LLM_MODEL = model
    total_fields = 0
    good_fields = 0
    passed_cases = 0
    t0 = time.time()

    print(f"\n===== 模型 {model} =====")
    for msg, expect, use_ctx in CASES:
        try:
            plan = a.parse_with_llm(msg, history=HIST if use_ctx else None,
                                    context=CTX if use_ctx else None)
        except Exception as exc:
            print(f"  ✗ {msg[:26]:28} 异常 {type(exc).__name__}")
            total_fields += len(expect)
            continue

        bad = compare(plan, expect)
        total_fields += len(expect)
        good_fields += len(expect) - len(bad)
        if not bad:
            passed_cases += 1
            print(f"  ✓ {msg[:26]:28}")
        else:
            print(f"  ✗ {msg[:26]:28} {bad[0]}")

    dur = time.time() - t0
    print(f"  ---- 用例 {passed_cases}/{len(CASES)}，字段 {good_fields}/{total_fields}，"
          f"耗时 {dur:.0f}s，平均 {dur/len(CASES):.1f}s/条")
    return passed_cases, good_fields, total_fields


if __name__ == "__main__":
    for m in ["auto", "deepseek-v4-pro-202606"]:
        run_model(m)
