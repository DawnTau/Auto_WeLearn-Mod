# -*- coding: utf-8 -*-
"""多课本对话链路自检：不碰真实账号，用假客户端跑通「解析→匹配→拉章节→串行起任务」。"""
import json
import os
import sys
import time

os.environ.setdefault("AUTOWL_DATA", os.path.join(os.environ["TEMP"], "autowl-multitest"))
sys.path.insert(0, r"C:\Users\ASUS\Desktop\Auto_WeLearn-修改版")

import cloud.server as server
from cloud.store import AccountStore


class ChatClient:
    """模拟 WeLearnClient：3 门课，每门 2 单元，每单元 2 章节（1 可见 1 不可见）"""

    def __init__(self):
        self.calls = []

    def get_courses(self):
        return True, [
            {"cid": "100", "name": "新视野大学英语视听说教程 3"},
            {"cid": "200", "name": "全新版大学进阶英语：综合教程（第二版）3"},
            {"cid": "300", "name": "马克思主义基本原理"},
        ], "ok"

    def get_course_info(self, cid):
        return True, {"uid": "u1", "classid": "c1", "units": [{"name": "U1"}, {"name": "U2"}]}, "ok"

    def get_sco_leaves(self, cid, uid, classid, unit_idx):
        self.calls.append(("leaves", cid, unit_idx))
        return True, [
            {"id": f"{cid}-{unit_idx}-a", "location": f"U{unit_idx + 1}-可见", "isvisible": "true", "iscomplete": "未完成"},
            {"id": f"{cid}-{unit_idx}-b", "location": f"U{unit_idx + 1}-不可见", "isvisible": "false", "iscomplete": "未完成"},
        ], "ok"

    def submit_course_progress(self, cid, uid, classid, scoid, accuracy):
        self.calls.append(("submit", cid, scoid, accuracy))
        return 1, 0, 1, 0

    def simulate_time(self, cid, uid, scoid, learning_time, should_stop=None):
        self.calls.append(("time", cid, scoid, learning_time))
        return True


def run_case(msg, expect_courses):
    server.STORE = AccountStore()
    server.STORE.add("13800138000", "pw", verified=True)
    server.SESSIONS.clear()
    server.TASKS.clear()

    fake = ChatClient()
    server.get_client = lambda username, force_login=False: fake

    resp = server.chat(server.ChatBody(message=msg))
    task = server.TASKS.get("13800138000")

    print(f"\n输入: {msg}")
    print(f"  engine={resp['engine']} started={resp['started']}")
    print(f"  回复: {resp['reply'].replace(chr(10), ' / ')}")

    if task:
        deadline = time.time() + 10
        while time.time() < deadline and task.status == "running":
            time.sleep(0.05)
        snap = task.snapshot(0)
        print(f"  任务状态={snap['status']}  结果={snap['result']}")
        logs = [l["msg"] for l in snap["logs"]]
        for l in logs[:8]:
            print("    " + l)
        courses_hit = sorted({c for (kind, c, *_rest) in fake.calls if kind in ("submit", "time")})
        print(f"  实际刷到的课程 cid: {courses_hit}")
        assert set(courses_hit) == set(expect_courses), f"期望 {expect_courses}，实际 {courses_hit}"
        return True
    return False


ok = True
ok &= run_case("给 13800138000 把视听说和综合教程都刷 60 分钟", ["100", "200"])
ok &= run_case("给 13800138000 刷视听说，作业 88 分", ["100"])

print("\n" + ("全部通过" if ok else "有用例失败"))
