# -*- coding: utf-8 -*-
"""AI 行为体检：覆盖各类说法，检查是否崩溃、是否答得合理。"""
import os
import sys
import time

os.environ.setdefault("AUTOWL_DATA", os.path.join(os.environ["TEMP"], "autowl-audit"))
sys.path.insert(0, r"C:\Users\ASUS\Desktop\Auto_WeLearn-修改版")

import cloud.server as server
from cloud.store import AccountStore


COURSES = [
    {"cid": "3313", "name": "全新版大学进阶英语：综合教程(第二版)2"},
    {"cid": "3314", "name": "全新版大学进阶英语：综合教程(第二版)1"},
    {"cid": "2832", "name": "新世纪大学英语视听说教程（第四版）3"},
]


class FakeClient:
    def __init__(self, u="13800138000"):
        self.u = u

    def get_courses(self):
        return True, COURSES, "ok"

    def get_course_info(self, cid):
        return True, {"uid": "u1", "classid": "c1",
                      "units": [{"name": f"Unit {i + 1}"} for i in range(4)]}, "ok"

    def get_sco_leaves(self, cid, uid, classid, i):
        # 每个单元 2 节，第 2 节带考核标记
        return True, [
            {"id": f"{cid}-{i}-a", "location": f"U{i+1}-A", "isvisible": "true",
             "iscomplete": "未完成", "DisplayAccessStyle": ""},
            {"id": f"{cid}-{i}-b", "location": f"U{i+1}-B", "isvisible": "true",
             "iscomplete": "未完成", "DisplayAccessStyle": '<span class="check-flag">考核</span>'},
        ], "ok"

    def submit_course_progress(self, cid, uid, classid, scoid, acc):
        return 1, 0, 1, 0

    def simulate_time(self, cid, uid, scoid, secs, should_stop=None):
        return True


def reset(with_account=True):
    server.STORE = AccountStore()
    server.CHAT_MEMORY.clear()
    server.SESSIONS.clear()
    server.TASKS.clear()
    if with_account:
        server.STORE.add("13800138000", "pw", verified=True)
        server.STORE.add("13800138001", "pw", verified=True)
    server.runner.login = lambda u, p: (True, "ok", FakeClient(u))
    server.get_client = lambda u, force_login=False: FakeClient(u)


def say(msg, sid="audit"):
    for t in list(server.TASKS.values()):
        t.stop_token.stop()
    server.TASKS.clear()
    t0 = time.time()
    try:
        r = server.chat(server.ChatBody(message=msg, session_id=sid))
    except Exception as exc:
        return {"crash": f"{type(exc).__name__}: {exc}", "ms": int((time.time() - t0) * 1000)}
    return {
        "engine": r.get("engine"),
        "action": (r.get("plan") or {}).get("action"),
        "started": r.get("started"),
        "reply": r.get("reply", ""),
        "ms": int((time.time() - t0) * 1000),
    }


CASES = [
    # (说明, 输入, 期望动作, 期望回复里含有的关键词, 是否需要账号)
    ("查账号", "有哪些账号", "list", "账号", True),
    ("查进度", "现在哪些在跑", "status", "运行中", True),
    ("停止单个", "停止 13800138000", "stop", "", True),
    ("全部暂停", "全部暂停", "pause", "", True),
    ("恢复", "恢复运行", "resume", "", True),
    ("只加号", "加账号 13800138000 密码 abc123", "add_only", "要刷什么", True),
    ("加号并刷", "加账号 13800138000 密码 abc123，综合教程1，作业 95 分", "add_and_run", "任务已启动", True),
    ("刷指定课", "给 13800138000 刷综合教程1，作业 90 分", "run", "任务已启动", True),
    ("刷不存在的课", "给 13800138000 刷大学物理", "run", "没匹配到", True),
    ("刷不在库的号", "给 19900007777 刷综合教程1", "run", "没有", True),
    ("所有账号", "所有账号刷综合教程1，作业 90 分", "run", "批量启动", True),
    ("空消息", "", "unknown", "", True),
    ("打招呼", "你好", "unknown", "", True),
    ("删除账号", "删除 13800138000", "delete", "手动", True),
    ("非法号码", "加账号 12345 密码 x", "unknown", "", True),
    ("停止所有", "停止所有账号", "stop", "", True),
    ("测登录", "测登录 13800138000", "login_test", "登录", True),
    ("查课程", "看看 13800138000 有哪些课", "courses", "门课", True),
    ("改昵称", "改昵称 13800138000 叫小明", "nickname", "昵称", True),
    ("寒暄", "好", "chat", "", True),
    ("零时长", "给 13800138000 刷时长 0 分钟", "run", "", True),
    ("正确率+时长", "给 13800138000 刷综合教程1，作业 95 分，时长 800 分钟", "run", "再刷时长", True),
    ("只刷第N单元", "给 13800138000 刷综合教程1，只刷第 2 单元，作业 90 分", "run", "第 2 单元", True),
    ("前N单元", "给 13800138000 刷综合教程1，前 2 个单元，作业 90 分", "run", "前 2 个单元", True),
    ("只刷考核", "给 13800138000 刷综合教程1，只刷考核，作业 90 分", "run", "只刷考核", True),
    ("单元区间", "给 13800138000 刷综合教程1，第 2 到第 3 单元，作业 90 分", "run", "2~3 单元", True),
    ("小时为单位", "给 13800138000 刷综合教程1，刷 2 小时", "run", "120 分钟", True),
    ("h 为单位", "给 13800138000 刷综合教程1，刷3h", "run", "180 分钟", True),
]

# 需要上下文的两条
CTX_CASES = [
    ("指代这本书", "刷这本书", "run", "任务已启动"),
    ("省略重刷", "再刷一次", "run", "任务已启动"),
    ("改时长", "改成 800 分钟", "run", "800"),
    ("按单元", "每个单元刷 30 分钟", "run", "每单元"),
    ("换作业", "换成作业，88 分", "run", "88"),
]


def main():
    print("=" * 70)
    print("第一部分：独立指令")
    print("=" * 70)
    problems = []
    for name, msg, want_action, want_kw, with_acc in CASES:
        reset(with_acc)
        r = say(msg)
        if r.get("crash"):
            print(f"✗ {name:12} 崩溃 {r['crash']}")
            problems.append(f"{name}: 崩溃")
            continue
        bad = []
        if want_action and (r.get("action") or "?") != want_action:
            bad.append(f"action={r['action']} 期望 {want_action}")
        if want_kw and want_kw not in r["reply"]:
            bad.append(f"回复缺「{want_kw}」")
        flag = "✓" if not bad else "✗"
        print(f"{flag} {name:12} {r['ms']:5}ms action={r['action']:<12} {'; '.join(bad)}")
        if bad:
            print(f"    回复: {r['reply'][:120].replace(chr(10), ' / ')}")
            problems.append(f"{name}: {'; '.join(bad)}")

    print()
    print("=" * 70)
    print("第二部分：依赖上下文（同一会话连续对话）")
    print("=" * 70)
    reset(True)
    say("加账号 13800138000 密码 pw1234，刷综合教程1，600 分钟")
    for name, msg, want_action, want_kw in CTX_CASES:
        r = say(msg)
        if r.get("crash"):
            print(f"✗ {name:12} 崩溃 {r['crash']}")
            problems.append(f"{name}: 崩溃")
            continue
        bad = []
        if want_action and (r.get("action") or "?") != want_action:
            bad.append(f"action={r['action']}")
        if want_kw and want_kw not in r["reply"]:
            bad.append(f"缺「{want_kw}」")
        flag = "✓" if not bad else "✗"
        print(f"{flag} {name:12} {r['ms']:5}ms action={r['action']:<12} {'; '.join(bad)}")
        if bad:
            print(f"    回复: {r['reply'][:120].replace(chr(10), ' / ')}")
            problems.append(f"{name}: {'; '.join(bad)}")

    print()
    print("=" * 70)
    if problems:
        print(f"发现 {len(problems)} 个问题：")
        for p in problems:
            print("  - " + p)
    else:
        print("全部通过")
    return len(problems)


if __name__ == "__main__":
    sys.exit(0 if main() == 0 else 1)
