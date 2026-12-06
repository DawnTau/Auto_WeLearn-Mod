# -*- coding: utf-8 -*-
"""云端无 GUI 执行器。

把 ui/workers.py 里的 QThread 逻辑剥离成纯 Python 回调式函数，
不 import PyQt5，可直接在服务器上跑。

与 PyQt5 版的对应关系：
    LoginThread        -> login()
    CourseThread       -> list_courses()
    UnitsThread        -> list_units()
    StudyThread        -> run_homework()
    TimeStudyThread    -> run_time()
"""
from __future__ import annotations

import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from core.api import WeLearnClient

# 平台单节计时上限（秒），超过部分平台不计入
MAX_SECONDS_PER_COURSE = 1800

# (level, message) -> None
LogFn = Callable[[str, str], None]


class StopToken:
    """可跨线程传递的停止标志。"""

    def __init__(self) -> None:
        self._event = threading.Event()

    def stop(self) -> None:
        self._event.set()

    @property
    def stopped(self) -> bool:
        return self._event.is_set()


class PauseToken:
    """可跨线程传递的暂停标志。暂停时阻塞执行线程，恢复后原地继续。"""

    def __init__(self) -> None:
        self._event = threading.Event()

    def pause(self) -> None:
        self._event.set()

    def resume(self) -> None:
        self._event.clear()

    @property
    def paused(self) -> bool:
        return self._event.is_set()

    def wait(self, stop: "StopToken") -> bool:
        """暂停中就在这里卡住，直到恢复或停止。返回 True 表示期间被停止。"""
        if not self._event.is_set():
            return stop.stopped
        while self._event.is_set():
            if stop.stopped:
                return True
            time.sleep(0.2)
        return stop.stopped


def _noop(level: str, message: str) -> None:
    return None


def _visible(chapters: Iterable[dict]) -> List[dict]:
    """过滤掉平台标记为不可见的章节。"""
    return [c for c in chapters if c.get("isvisible") != "false"]


def _pick_accuracy(cfg) -> str:
    """accuracy 可以是固定数字，也可以是 (min, max) 随机区间。"""
    if isinstance(cfg, (tuple, list)) and len(cfg) == 2:
        lo, hi = int(cfg[0]), int(cfg[1])
        if lo > hi:
            lo, hi = hi, lo
        return str(random.randint(lo, hi))
    return str(int(cfg))


# --------------------------------------------------------------------------- #
# 登录 / 拉课程 / 拉单元
# --------------------------------------------------------------------------- #

def login(username: str, password: str) -> Tuple[bool, str, Optional[WeLearnClient]]:
    """登录并返回可复用的 client（内含 session cookie）。"""
    client = WeLearnClient()
    ok, msg = client.login(username, password)
    if not ok:
        return False, msg, None
    return True, msg, client


def list_courses(client: WeLearnClient) -> Tuple[bool, List[dict], str]:
    return client.get_courses()


def list_units(client: WeLearnClient, cid) -> Tuple[bool, Dict, str]:
    """返回 {uid, classid, units, leaves_by_unit}。"""
    ok, data, msg = client.get_course_info(cid)
    if not ok:
        return False, {}, msg

    leaves_by_unit: Dict[int, Optional[List[dict]]] = {}
    for unit_index in range(len(data.get("units") or [])):
        ok2, leaves, _ = client.get_sco_leaves(cid, data["uid"], data["classid"], unit_index)
        # None 表示这一单元拉取失败，与「确实没有章节」区分开
        leaves_by_unit[unit_index] = leaves if ok2 else None

    data["leaves_by_unit"] = leaves_by_unit
    return True, data, msg


# --------------------------------------------------------------------------- #
# 刷作业
# --------------------------------------------------------------------------- #

def run_homework(
    client: WeLearnClient,
    cid,
    uid,
    classid,
    chapters: Optional[List[dict]] = None,
    units: Optional[List[int]] = None,
    accuracy=100,
    log: Optional[LogFn] = None,
    stop: Optional[StopToken] = None,
    pause: Optional[PauseToken] = None,
    include_hidden: bool = False,
) -> Dict[str, int]:
    """逐章节提交完成状态与分数。对应 StudyThread.run()。

    include_hidden=True 时连平台标记为不可见的章节也提交（考核章节常是这种）。
    """
    log = log or _noop
    stop = stop or StopToken()

    counter = {"way1_succeed": 0, "way1_failed": 0, "way2_succeed": 0, "way2_failed": 0}

    def handle(batch: List[dict]) -> None:
        for ch in batch:
            if stop.stopped:
                return
            if pause is not None and pause.paused:
                log("info", "[暂停] 已暂停，恢复后继续")
                if pause.wait(stop):
                    return
                log("info", "[继续] 已恢复")
            loc = ch.get("location") or ch.get("name") or "未知课程"

            if ch.get("isvisible") == "false" and not include_hidden:
                log("skip", f"[跳过] {loc}")
                continue

            if "未" not in str(ch.get("iscomplete", "")):
                log("done", f"[已完成] {loc}")
                continue

            acc = _pick_accuracy(accuracy)
            log("run", f"[进行] {loc}")

            try:
                w1s, w1f, w2s, w2f = client.submit_course_progress(cid, uid, classid, ch["id"], acc)
            except Exception as exc:  # 单章节异常不中断整批
                log("err", f"[异常] {loc}: {exc}")
                counter["way1_failed"] += 1
                counter["way2_failed"] += 1
                continue

            counter["way1_succeed"] += w1s
            counter["way1_failed"] += w1f
            counter["way2_succeed"] += w2s
            counter["way2_failed"] += w2f

            log(
                "ok" if (w1s or w2s) else "err",
                f"[完成] {loc} - 正确率 {acc}% "
                f"步骤1:{'成功' if w1s else '失败'} 步骤2:{'成功' if w2s else '失败'}",
            )

    if chapters:
        log("info", f"=== 开始处理选定的 {len(chapters)} 个章节 ===")
        handle(chapters)

    for unit_index in (units or []):
        if stop.stopped:
            break
        log("info", f"=== 开始处理第 {unit_index + 1} 单元 ===")
        ok, leaves, msg = client.get_sco_leaves(cid, uid, classid, unit_index)
        if not ok:
            log("err", f"获取单元详情失败: {msg}")
            continue
        handle(leaves)

    return counter


# --------------------------------------------------------------------------- #
# 刷时长
# --------------------------------------------------------------------------- #

def run_time(
    client: WeLearnClient,
    cid,
    uid,
    classid,
    chapters: Optional[List[dict]] = None,
    units: Optional[List[int]] = None,
    total_minutes: int = 1200,
    per_unit_minutes: Optional[int] = None,
    random_range: int = 0,
    concurrency: int = 1,
    log: Optional[LogFn] = None,
    stop: Optional[StopToken] = None,
    pause: Optional[PauseToken] = None,
    include_hidden: bool = False,
) -> Dict[str, int]:
    """按课程数平分总时长，并发提交学习时长。对应 TimeStudyThread.run()。

    include_hidden=True 时连不可见章节也刷。
    """
    log = log or _noop
    stop = stop or StopToken()
    concurrency = max(1, int(concurrency))
    random_range = max(0, int(random_range))

    all_chapters: List[dict] = []

    if chapters:
        picked = list(chapters) if include_hidden else _visible(chapters)
        skipped = len(chapters) - len(picked)
        msg = f"使用选定的 {len(picked)} 个章节"
        if skipped:
            msg += f"（跳过 {skipped} 个不可见）"
        log("info", msg)
        all_chapters.extend(picked)

    for unit_index in (units or []):
        if stop.stopped:
            break
        ok, leaves, msg = client.get_sco_leaves(cid, uid, classid, unit_index)
        if ok:
            visible = list(leaves) if include_hidden else _visible(leaves)
            all_chapters.extend(visible)
            log("info", f"单元 {unit_index + 1}: 发现 {len(visible)} 个课程")
        else:
            log("err", f"单元 {unit_index + 1}: 获取失败 - {msg}")

    if not all_chapters:
        log("err", "没有找到可刷的课程")
        return {"way1_succeed": 0, "way1_failed": 0, "way2_succeed": 0, "way2_failed": 0}

    def _cap(secs: int) -> int:
        return MAX_SECONDS_PER_COURSE if secs > MAX_SECONDS_PER_COURSE else secs

    # 组装 (章节, 该章节要刷的秒数)
    if per_unit_minutes:
        # 按单元分配：每个单元各分 per_unit_minutes，单元内再平分给章节
        groups: Dict[int, List[dict]] = {}
        for ch in all_chapters:
            groups.setdefault(ch.get("_unit", 0), []).append(ch)
        tasks: List[tuple] = []
        for unit_key, group in groups.items():
            secs = _cap(max(1, (int(per_unit_minutes) * 60) // len(group)))
            tasks.extend((ch, secs) for ch in group)
        log("info", f"共 {len(all_chapters)} 个章节 / {len(groups)} 个单元，"
                    f"每单元 {per_unit_minutes} 分钟，并发 {concurrency}")
        if any(s >= MAX_SECONDS_PER_COURSE for _ch, s in tasks):
            log("info", f"部分单元单节超过平台 {MAX_SECONDS_PER_COURSE} 秒上限，已压到上限")
    else:
        actual_minutes = max(1, int(total_minutes) + random.randint(-random_range, random_range))
        secs = _cap(max(1, (actual_minutes * 60) // len(all_chapters)))
        tasks = [(ch, secs) for ch in all_chapters]
        log("info", f"共 {len(all_chapters)} 个课程，总时长 {actual_minutes} 分钟，"
                    f"每课程 {secs} 秒，并发 {concurrency}")
        if (actual_minutes * 60) // len(all_chapters) > MAX_SECONDS_PER_COURSE:
            log("info", f"单节超过平台 {MAX_SECONDS_PER_COURSE} 秒上限，已压到 {MAX_SECONDS_PER_COURSE} 秒")

    ok_count = 0
    fail_count = 0

    def one(ch: dict, secs: int):
        """返回 True=完成 / False=失败 / None=被停止（不计入统计）"""
        if stop.stopped:
            return None
        if pause is not None and pause.paused:
            log("info", "[暂停] 已暂停，恢复后继续")
            if pause.wait(stop):
                return None
            log("info", "[继续] 已恢复")

        loc = ch.get("location") or "未知课程"
        log("run", f"[并发刷时长] {loc} - {secs}秒")
        try:
            # 把停止标志传下去，让 simulate_time 每秒检查一次，
            # 否则一节 40 分钟的课要等它跑完才响应停止
            def should_stop_now():
                # 暂停时在这里卡住，停止仍然能打断
                if pause is not None and pause.paused:
                    pause.wait(stop)
                return stop.stopped

            done = client.simulate_time(
                cid, uid, ch["id"], secs,
                should_stop=should_stop_now,
            )
        except Exception as exc:
            log("err", f"[异常] {loc}: {exc}")
            return False

        if stop.stopped:
            log("warn", f"[已中断] {loc}")
            return None

        log("ok" if done else "err", f"[{'完成' if done else '失败'}] {loc} - {secs}秒")
        return bool(done)

    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        futures = [executor.submit(one, ch, secs) for ch, secs in tasks]
        for future in as_completed(futures):
            if stop.stopped:
                executor.shutdown(wait=False, cancel_futures=True)
                break
            result = future.result()
            if result is True:
                ok_count += 1
            elif result is False:
                fail_count += 1
            # None：被停止，不计入成功也不计入失败

    return {
        "way1_succeed": ok_count,
        "way1_failed": fail_count,
        "way2_succeed": ok_count,
        "way2_failed": fail_count,
    }
