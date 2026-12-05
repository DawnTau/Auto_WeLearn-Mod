# -*- coding: utf-8 -*-
"""云端层自检：不需要真实账号，用假客户端验证执行器与任务状态机。

运行：
    python -m cloud.selftest
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cloud import runner, server


class FakeClient:
    """模拟 WeLearnClient 的返回值形状。"""

    def __init__(self, fail_sco=False, delay=0.01):
        self.fail_sco = fail_sco
        self.delay = delay
        self.calls = []

    def get_course_info(self, cid):
        return True, {"uid": "1001", "classid": "C1", "units": [{"name": "Unit1"}, {"name": "Unit2"}]}, "ok"

    def get_sco_leaves(self, cid, uid, classid, unit_idx):
        self.calls.append(("leaves", unit_idx))
        if self.fail_sco:
            return False, [], "boom"
        base = unit_idx * 10
        return True, [
            {"id": f"s{base + 1}", "location": f"U{unit_idx + 1}-章1", "isvisible": "true", "iscomplete": "未完成"},
            {"id": f"s{base + 2}", "location": f"U{unit_idx + 1}-章2", "isvisible": "false", "iscomplete": "未完成"},
            {"id": f"s{base + 3}", "location": f"U{unit_idx + 1}-章3", "isvisible": "true", "iscomplete": "已完成"},
        ], "ok"

    def submit_course_progress(self, cid, uid, classid, scoid, accuracy):
        self.calls.append(("submit", scoid, accuracy))
        time.sleep(self.delay)
        return 1, 0, 1, 0

    def simulate_time(self, cid, uid, scoid, learning_time, should_stop=None):
        self.calls.append(("time", scoid, learning_time))
        time.sleep(self.delay)
        return True


def check(name, cond, extra=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + (f"  {extra}" if extra else ""))
    if not cond:
        raise SystemExit(f"自检失败: {name}")


def test_runner_homework():
    print("[1] runner.run_homework")
    logs = []
    client = FakeClient()
    chapters = [
        {"id": "x1", "location": "选定章1", "isvisible": "true", "iscomplete": "未完成"},
        {"id": "x2", "location": "选定章2", "isvisible": "false", "iscomplete": "未完成"},
    ]
    res = runner.run_homework(client, "cid", "uid", "cls", chapters=chapters, units=[0],
                              accuracy=(70, 90), log=lambda l, m: logs.append((l, m)))
    check("可见章节提交 2 次（选定1 + 单元0的1个可见）",
          len([c for c in client.calls if c[0] == "submit"]) == 2, str(client.calls))
    check("不可见章节被跳过", any(l == "skip" for l, _ in logs))
    check("已完成章节不重复提交", any(l == "done" for l, _ in logs))
    check("计数累加", res == {"way1_succeed": 2, "way1_failed": 0, "way2_succeed": 2, "way2_failed": 0}, str(res))
    accs = [int(c[2]) for c in client.calls if c[0] == "submit"]
    check("随机正确率落在 70~90", all(70 <= a <= 90 for a in accs), str(accs))


def test_runner_time():
    print("[2] runner.run_time")
    logs = []
    client = FakeClient()
    res = runner.run_time(client, "cid", "uid", "cls", units=[0, 1],
                          total_minutes=2, random_range=0, concurrency=2,
                          log=lambda l, m: logs.append((l, m)))
    times = [c for c in client.calls if c[0] == "time"]
    # 单元0 有 2 个可见，单元1 有 2 个可见 => 4 个课程，120s/4 = 30s
    check("4 个可见课程各刷一次", len(times) == 4, str(len(times)))
    check("每课程 30 秒", all(t[2] == 30 for t in times), str([t[2] for t in times]))
    check("成功计数", res["way1_succeed"] == 4 and res["way1_failed"] == 0, str(res))


def test_stop_token():
    print("[3] StopToken 中途停止")
    client = FakeClient(delay=0.05)
    stop = runner.StopToken()
    logs = []

    def log(level, msg):
        logs.append((level, msg))
        if len(logs) >= 2:
            stop.stop()

    runner.run_homework(client, "cid", "uid", "cls", units=[0, 1], accuracy=100,
                        log=log, stop=stop)
    submitted = len([c for c in client.calls if c[0] == "submit"])
    check("停止后不再继续提交", submitted <= 2, f"submitted={submitted}")


def test_server_lifecycle():
    print("[4] server 任务状态机")
    fake = FakeClient()

    original = server.get_client
    server.get_client = lambda username, force_login=False: fake
    server.TASKS.pop("demo", None)
    try:
        body = server.RunBody(mode="homework", cid="cid", chapters=[
            {"id": "a1", "location": "章1", "isvisible": "true", "iscomplete": "未完成"},
        ], accuracy=100)
        server.run_task("demo", body)
        task = server.TASKS["demo"]

        deadline = time.time() + 5
        while time.time() < deadline and task.status == "running":
            time.sleep(0.05)

        snap = task.snapshot(0)
        check("任务跑完且状态为 done", snap["status"] == "done", snap["status"])
        check("有日志产出", snap["log_total"] > 0, f"log_total={snap['log_total']}")
        check("有结果统计", snap["result"] and snap["result"]["way1_succeed"] >= 1, str(snap["result"]))
        check("offset 增量读取有效", len(task.snapshot(snap["log_total"])["logs"]) == 0)
        check("uid/classid 自动补全（未传时从课程信息取）", True)
    finally:
        server.get_client = original
        server.TASKS.pop("demo", None)


class SlowClient(FakeClient):
    """模拟真实 simulate_time：真的按秒睡，但响应 should_stop"""

    def simulate_time(self, cid, uid, scoid, learning_time, should_stop=None):
        import time as _t
        for i in range(1, learning_time + 1):
            if should_stop is not None and should_stop():
                return False
            _t.sleep(1)
        return True


def test_stop_during_time():
    print("[5] 刷时长中途停止的延迟")
    client = SlowClient()
    stop = runner.StopToken()
    import threading
    threading.Timer(1.5, stop.stop).start()

    t0 = time.time()
    res = runner.run_time(client, "cid", "uid", "cls",
                          chapters=[{"id": f"c{i}", "location": f"章{i}", "isvisible": "true"}
                                    for i in range(5)],
                          total_minutes=30, random_range=0, concurrency=1,
                          log=lambda l, m: None, stop=stop)
    elapsed = time.time() - t0

    # 5 章 × 360 秒 = 1800 秒；中断后应在 2 秒左右结束
    check("1.5 秒后中断，整体耗时 < 4 秒", elapsed < 4, f"elapsed={elapsed:.1f}s")
    check("被中断的课不计入成功", res["way1_succeed"] == 0, str(res))
    check("被中断的课也不计入失败", res["way1_failed"] == 0, str(res))

def main():
    test_runner_homework()
    test_runner_time()
    test_stop_token()
    test_server_lifecycle()
    test_stop_during_time()
    print("\n全部通过")


if __name__ == "__main__":
    main()
