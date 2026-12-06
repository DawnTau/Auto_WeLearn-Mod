# -*- coding: utf-8 -*-
"""WeLearn 云端控制台（FastAPI）。

设计目标：服务器上无图形界面也能操作——浏览器/手机打开网页，
填账号密码、选课程章节、点开始，实时看日志。

启动：
    python -m cloud.server              # 默认 127.0.0.1:8848
    AUTOWL_HOST=0.0.0.0 python -m cloud.server
    AUTOWL_TOKEN=你的口令 python -m cloud.server   # 开启访问令牌

接口：
    GET    /                              单页控制台
    GET    /api/accounts                  账号列表（不含密码）
    POST   /api/accounts                  新增账号
    POST   /api/accounts/import           批量导入（文本）
    DELETE /api/accounts/{u}              删除账号
    POST   /api/accounts/{u}/login        测试登录
    GET    /api/accounts/{u}/courses      课程列表
    GET    /api/accounts/{u}/units?cid=   单元 + 章节树
    POST   /api/accounts/{u}/run          启动任务
    POST   /api/accounts/{u}/stop         停止任务
    GET    /api/accounts/{u}/task?offset= 任务状态 + 增量日志
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from core.api import WeLearnClient
from cloud import assistant, runner
from cloud.store import AccountStore

BASE = Path(__file__).resolve().parent
STATIC = BASE / "static"

STORE = AccountStore()
SESSIONS: Dict[str, WeLearnClient] = {}
TASKS: Dict[str, "Task"] = {}
AUTH_TOKEN = os.environ.get("AUTOWL_TOKEN", "").strip()

app = FastAPI(title="WeLearn 云端控制台", version="1.0.0")


# --------------------------------------------------------------------------- #
# 任务状态
# --------------------------------------------------------------------------- #

@dataclass
class Task:
    username: str
    mode: str = ""
    status: str = "idle"          # idle / running / paused / stopping / done / stopped / error
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    result: Optional[dict] = None
    error: str = ""
    logs: List[dict] = field(default_factory=list)
    stop_token: runner.StopToken = field(default_factory=runner.StopToken)
    pause_token: runner.PauseToken = field(default_factory=runner.PauseToken)
    thread: Optional[threading.Thread] = None
    lock: threading.Lock = field(default_factory=threading.Lock)

    def log(self, level: str, message: str) -> None:
        with self.lock:
            self.logs.append({"t": round(time.time(), 3), "level": level, "msg": message})
            # 长任务防止内存无限增长
            if len(self.logs) > 6000:
                del self.logs[:2000]

    def snapshot(self, offset: int = 0) -> dict:
        with self.lock:
            total = len(self.logs)
            chunk = self.logs[offset:] if offset < total else []
        return {
            "username": self.username,
            "mode": self.mode,
            "status": self.status,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "result": self.result,
            "error": self.error,
            "log_total": total,
            "logs": chunk,
        }


BUSY_STATES = ("running", "stopping", "paused")


def _busy(task: Optional["Task"]) -> bool:
    """任务是不是真在跑。线程已死但状态没更新时顺手修掉，避免状态卡死。"""
    if task is None or task.status not in BUSY_STATES:
        return False
    th = task.thread
    if th is not None and not th.is_alive():
        task.status = "error" if task.error else "done"
        if not task.finished_at:
            task.finished_at = time.time()
        task.log("warn", "任务线程已结束但状态未更新，已自动标记为结束")
        return False
    return True


def _task(username: str) -> Task:
    task = TASKS.get(username)
    if task is None:
        task = Task(username=username)
        TASKS[username] = task
    return task


# --------------------------------------------------------------------------- #
# 鉴权
# --------------------------------------------------------------------------- #

def check_auth(request: Request, token: str = Query(default="")) -> None:
    """设置 AUTOWL_TOKEN 后，所有 /api 请求都要带令牌。"""
    if not AUTH_TOKEN:
        return
    supplied = token or request.headers.get("x-auth-token", "")
    if supplied != AUTH_TOKEN:
        raise HTTPException(status_code=401, detail="需要访问令牌")


# --------------------------------------------------------------------------- #
# 会话
# --------------------------------------------------------------------------- #

def _edit_distance(a: str, b: str) -> int:
    """Levenshtein 距离，用来猜「是不是少打/多打了一位」。"""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _closest_account(name: str, max_dist: int = 2) -> Optional[str]:
    """在库里找最像的账号。

    只有「唯一最近」且相差不超过 max_dist 位时才返回，
    否则两个号一样像的时候会纠错到错的那个。
    """
    if not name:
        return None
    scored = [(_edit_distance(name, a["username"]), a["username"]) for a in STORE.public_list()]
    if not scored:
        return None
    scored.sort()
    best_d, best = scored[0]
    if best_d == 0:
        return best
    if best_d > max_dist:
        return None
    if len(scored) > 1 and scored[1][0] == best_d:
        return None          # 并列最近，别猜
    return best


def _near_accounts(name: str, limit: int = 3, max_dist: int = 3) -> List[str]:
    """列出最像的几个账号，只用于提示，不用于自动纠正。"""
    if not name:
        return []
    scored = sorted((_edit_distance(name, a["username"]), a["username"])
                    for a in STORE.public_list())
    return [u for d, u in scored if 0 < d <= max_dist][:limit]


def _no_such_account(username: str) -> str:
    """账号不在库里时，给一句能照着做的话。"""
    near = _near_accounts(username)
    lines = [f"库里没有 {username} 这个号。"]
    if near:
        lines.append("最接近的：" + "、".join(near) + "，是不是打错了？")
    lines.append(f"要加它：加账号 {username} 密码 你的密码")
    lines.append("要看看都有哪些号：有哪些账号")
    return "\n".join(lines)


def get_client(username: str, force_login: bool = False) -> WeLearnClient:
    if not force_login:
        cached = SESSIONS.get(username)
        if cached is not None:
            return cached

    acc = STORE.get(username)
    if not acc:
        raise HTTPException(status_code=404, detail="账号不存在")

    ok, msg, client = runner.login(acc["username"], acc["password"])
    if not ok:
        SESSIONS.pop(username, None)
        raise HTTPException(status_code=400, detail=f"登录失败: {msg}")

    SESSIONS[username] = client
    return client


# --------------------------------------------------------------------------- #
# 请求体
# --------------------------------------------------------------------------- #

class AddAccount(BaseModel):
    username: str
    password: str
    nickname: str = ""
    verify: bool = True
    force: bool = False        # 已存在时强制覆盖（跳过密码校验）          # 默认先校验登录，登录不上就不入库


class ImportBody(BaseModel):
    text: str


class UpdateAccount(BaseModel):
    password: Optional[str] = None
    nickname: Optional[str] = None


class RunBody(BaseModel):
    mode: str = "homework"                 # homework / time
    # 多门课一起刷：每项 {cid, uid?, classid?, chapters?, units?}
    courses: Optional[List[dict]] = None
    cid: str = ""
    uid: Optional[str] = None
    classid: Optional[str] = None
    chapters: Optional[List[dict]] = None
    units: Optional[List[int]] = None
    accuracy: int = 100
    total_minutes: int = 1200
    random_range: int = 0
    concurrency: int = 1
    course_concurrency: bool = False   # 多门课是否并发跑
    include_hidden: bool = False       # 连不可见章节也刷（考核章节常是不可见）


# --------------------------------------------------------------------------- #
# 页面
# --------------------------------------------------------------------------- #

@app.get("/")
def index():
    # 页面改动要立刻生效，别让浏览器/WebView 拿缓存里的旧版本
    return FileResponse(
        STATIC / "index.html",
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/service-worker.js")
def service_worker():
    # Service Worker 必须从根路径提供，作用域才能覆盖整个站点
    return FileResponse(
        STATIC / "service-worker.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


app.mount("/icons", StaticFiles(directory=STATIC / "icons"), name="icons")


@app.get("/health")
def health():
    return {"ok": True, "accounts": STORE.count(), "auth_required": bool(AUTH_TOKEN)}


# --------------------------------------------------------------------------- #
# 账号
# --------------------------------------------------------------------------- #

@app.get("/api/accounts", dependencies=[Depends(check_auth)])
def list_accounts():
    items = STORE.public_list()
    for item in items:
        task = TASKS.get(item["username"])
        item["task_status"] = task.status if task else "idle"
        item["task_result"] = task.result if task else None
    return {"accounts": items}


def _parse_import_lines(text: str) -> List[tuple]:
    """把批量导入的文本拆成 (username, password, nickname, 原始行)；格式不对的 username 为 None。"""
    rows = []
    for raw in (text or "").splitlines():
        line = raw.strip().lstrip("\ufeff")
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.replace("\t", ",").split(",")]
        if len(parts) < 2 or not parts[0] or not parts[1]:
            rows.append((None, None, None, line))
        else:
            rows.append((parts[0], parts[1], parts[2] if len(parts) > 2 else "", line))
    return rows


@app.post("/api/accounts", dependencies=[Depends(check_auth)])
def add_account(body: AddAccount):
    username = (body.username or "").strip()
    password = (body.password or "").strip()
    if not username or not password:
        raise HTTPException(status_code=400, detail="用户名和密码不能为空")
    existing = STORE.get(username)

    # 已存在：直接删掉重加（用户要的语义），但正在跑任务的号不让动
    if existing:
        task = TASKS.get(username)
        if _busy(task):
            raise HTTPException(status_code=400,
                                detail=f"{username} 正在跑任务，先停止再重新添加")

        verified = False
        login_msg = ""
        client = None
        if body.verify and not body.force:
            try:
                ok, login_msg, client = runner.login(username, password)
                verified = ok
            except Exception as exc:
                login_msg = f"{type(exc).__name__}: {exc}"

        STORE.remove(username)
        SESSIONS.pop(username, None)
        TASKS.pop(username, None)      # 旧任务对象一起清掉，别留残状态
        if not STORE.add(username, password, body.nickname, verified=verified):
            raise HTTPException(status_code=400, detail="添加失败：用户名或密码为空")
        if verified and client is not None:
            SESSIONS[username] = client

        note = "已删除原有记录并重新添加"
        if not verified and body.verify and not body.force:
            note += f"；但这个密码登录失败：{login_msg}"
        return {"ok": True, "verified": verified, "updated": True, "note": note}

    # 新号：先验证登录，登不上就不入库（避免把打错的密码存进来）
    client = None
    if body.verify and not body.force:
        try:
            ok, msg, client = runner.login(username, password)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"登录时网络异常：{exc}")
        if not ok:
            raise HTTPException(status_code=400, detail=f"登录失败，未添加：{msg}")
        SESSIONS[username] = client

    if not STORE.add(username, password, body.nickname, verified=bool(body.verify and not body.force)):
        raise HTTPException(status_code=400, detail="添加失败：用户名或密码为空")

    return {"ok": True, "verified": body.verify, "updated": False}



@app.post("/api/accounts/import", dependencies=[Depends(check_auth)])
def import_accounts(body: ImportBody):
    """批量导入：逐条校验登录，只把能登录的入库。"""
    rows = _parse_import_lines(body.text)
    if not rows:
        return {"added": 0, "skipped": 0, "failed": [], "error": ""}

    bad_format = [r[3] for r in rows if r[0] is None]
    todo = [(u, p, n) for (u, p, n, _raw) in rows if u]

    added = 0
    failed: List[dict] = []
    seen = set()

    def verify_one(item):
        u, p, n = item
        if u in seen:
            return (u, "已存在（本批次里重复）", None)
        old = STORE.get(u)
        if old:
            return (u, "已存在", None)
        ok, msg, client = runner.login(u, p)
        if not ok:
            return (u, f"登录失败：{msg}", None)
        return (u, None, (client, p, n))

    with ThreadPoolExecutor(max_workers=4) as pool:
        for u, reason, payload in pool.map(verify_one, todo):
            if u in seen:
                continue
            seen.add(u)
            if reason:
                failed.append({"username": u, "reason": reason})
                continue
            client, p, n = payload
            if STORE.add(u, p, n, verified=True):
                SESSIONS[u] = client
                added += 1
            else:
                failed.append({"username": u, "reason": "入库失败"})

    return {
        "added": added,
        "skipped": len(bad_format) + len([f for f in failed if f["reason"] == "已存在"]),
        "failed": [f for f in failed if f["reason"] != "已存在"],
        "bad_lines": bad_format[:20],
        "error": "",
    }


@app.patch("/api/accounts/{username}", dependencies=[Depends(check_auth)])
def update_account(username: str, body: UpdateAccount):
    if not STORE.update(username, body.password, body.nickname):
        raise HTTPException(status_code=404, detail="账号不存在")
    SESSIONS.pop(username, None)
    _clear_login_failed(username)
    return {"ok": True}


@app.delete("/api/accounts/{username}", dependencies=[Depends(check_auth)])
def delete_account(username: str):
    task = TASKS.get(username)
    if task and task.status == "running":
        raise HTTPException(status_code=409, detail="任务运行中，请先停止")
    STORE.remove(username)
    SESSIONS.pop(username, None)
    TASKS.pop(username, None)
    _clear_login_failed(username)
    return {"ok": True}


@app.post("/api/accounts/{username}/login", dependencies=[Depends(check_auth)])
def test_login(username: str):
    acc = STORE.get(username)
    if not acc:
        raise HTTPException(status_code=404, detail="账号不存在")
    ok, msg, client = runner.login(acc["username"], acc["password"])
    if ok:
        SESSIONS[username] = client
    return {"ok": ok, "message": msg}


# --------------------------------------------------------------------------- #
# 课程 / 单元
# --------------------------------------------------------------------------- #

@app.get("/api/accounts/{username}/courses", dependencies=[Depends(check_auth)])
def courses(username: str):
    client = get_client(username)
    ok, data, msg = runner.list_courses(client)
    if not ok:
        # session 可能过期，重登一次再试
        client = get_client(username, force_login=True)
        ok, data, msg = runner.list_courses(client)
    if not ok:
        raise HTTPException(status_code=502, detail=msg)
    return {"courses": data}


def _filter_chapters(chapters: List[dict], scope: dict, assess_only: bool) -> List[dict]:
    """按「第几单元」和「只刷考核」筛章节。scope 用 1-based 单元号。"""
    out = list(chapters or [])
    mode = (scope or {}).get("mode") or "all"

    if mode != "all":
        def keep(ch: dict) -> bool:
            try:
                u = int(ch.get("_unit", 0)) + 1        # 内部是 0-based
            except (TypeError, ValueError):
                return True
            if mode == "only":
                return u in set(scope.get("units") or [])
            if mode == "range":
                return scope.get("from", 1) <= u <= scope.get("to", 9999)
            if mode == "first":
                return u <= scope.get("count", 9999)
            return True
        out = [c for c in out if keep(c)]

    if assess_only:
        out = [c for c in out if "考核" in (c.get("DisplayAccessStyle") or "")]

    return out


def _scope_desc(scope: dict, assess_only: bool) -> str:
    mode = (scope or {}).get("mode") or "all"
    bits = []
    if mode == "only":
        bits.append("第 " + "、".join(str(x) for x in (scope.get("units") or [])) + " 单元")
    elif mode == "range":
        bits.append(f"第 {scope.get('from')}~{scope.get('to')} 单元")
    elif mode == "first":
        bits.append(f"前 {scope.get('count')} 个单元")
    if assess_only:
        bits.append("只刷考核")
    return "，".join(bits)


def _access_flag(style: str) -> str:
    """平台在 DisplayAccessStyle 里塞了 <span class="check-flag">考核</span> 这种标记，
    剥掉标签取纯文本；没有标记就返回空串。"""
    if not style:
        return ""
    txt = re.sub(r"<[^>]+>", "", style).strip()
    return txt


@app.get("/api/accounts/{username}/units", dependencies=[Depends(check_auth)])
def units(username: str, cid: str = Query(...)):
    client = get_client(username)
    ok, data, msg = runner.list_units(client, cid)
    if not ok:
        client = get_client(username, force_login=True)
        ok, data, msg = runner.list_units(client, cid)
    if not ok:
        raise HTTPException(status_code=502, detail=msg)

    # 给每个章节标出考核属性，前端据此显示角标
    for leaves in (data.get("leaves_by_unit") or {}).values():
        for ch in (leaves or []):
            ch["assess"] = _access_flag(ch.get("DisplayAccessStyle") or "")
    return data


# --------------------------------------------------------------------------- #
# 任务
# --------------------------------------------------------------------------- #

def _launch_task(
    username: str,
    client: WeLearnClient,
    mode: str,
    plans: List[dict],
    accuracy=100,
    total_minutes: int = 1200,
    random_range: int = 0,
    concurrency: int = 1,
    parallel_courses: bool = False,
    include_hidden: bool = False,
) -> Task:
    """起一个任务线程，按顺序跑完 plans 里的每一本书。

    plans 每项：{"cid","uid","classid","name","chapters","units"}
    同一账号串行跑多本，不并发——同账号并发容易被平台风控。
    """
    task = _task(username)
    task.mode = mode
    task.status = "running"
    task.started_at = time.time()
    task.finished_at = None
    task.result = None
    task.error = ""
    task.stop_token = runner.StopToken()
    task.pause_token = runner.PauseToken()

    # 记下这次刷的是哪本书，账号列表里能直接看到
    try:
        names = [p.get("name") or str(p.get("cid")) for p in plans]
        STORE.set_last_course(username, "、".join(names))
    except Exception:
        pass
    with task.lock:
        task.logs.clear()

    def _run_one(p: dict, logfn) -> dict:
        """跑一门课。logfn 由调用方决定要不要加课程前缀。"""
        def _time():
            return runner.run_time(
                client, p["cid"], p["uid"], p["classid"],
                chapters=p.get("chapters"), units=p.get("units"),
                total_minutes=p.get("total_minutes", total_minutes),
                per_unit_minutes=p.get("per_unit_minutes"),
                random_range=random_range,
                concurrency=concurrency,
                log=logfn, stop=task.stop_token, pause=task.pause_token,
            )

        def _homework():
            return runner.run_homework(
                client, p["cid"], p["uid"], p["classid"],
                chapters=p.get("chapters"), units=p.get("units"),
                accuracy=accuracy, include_hidden=include_hidden,
                log=logfn, stop=task.stop_token, pause=task.pause_token,
            )

        if mode == "time":
            return _time()
        if mode == "homework":
            return _homework()

        # both：先刷作业，再刷时长，两件都做完
        r1 = _homework()
        if task.stop_token.stopped:
            return r1
        logfn("info", "—— 作业刷完，接着刷时长 ——")
        r2 = _time()
        return {k: r1.get(k, 0) + r2.get(k, 0) for k in set(r1) | set(r2)}

    def _run_phase(p: dict, phase: str, logfn) -> dict:
        """只跑一个阶段：homework 或 time。"""
        if phase == "homework":
            return runner.run_homework(
                client, p["cid"], p["uid"], p["classid"],
                chapters=p.get("chapters"), units=p.get("units"),
                accuracy=accuracy,
                log=logfn, stop=task.stop_token, pause=task.pause_token,
            )
        return runner.run_time(
            client, p["cid"], p["uid"], p["classid"],
            chapters=p.get("chapters"), units=p.get("units"),
            total_minutes=p.get("total_minutes", total_minutes),
            per_unit_minutes=p.get("per_unit_minutes"),
            random_range=random_range,
            concurrency=concurrency,
            include_hidden=include_hidden,
            log=logfn, stop=task.stop_token, pause=task.pause_token,
        )

    def _prefixed(name: str):
        """并发时每行日志带上课程名，否则几本书的日志混在一起看不懂。"""
        def _log(level: str, msg: str) -> None:
            task.log(level, f"[{name}] {msg}")
        return _log

    def work() -> None:
        agg = {"way1_succeed": 0, "way1_failed": 0, "way2_succeed": 0, "way2_failed": 0}
        try:
            total = len(plans)

            # 开头就把关键参数打出来，事后能对账「我说的」和「实际跑的」
            acc_desc = ("随机 %s~%s" % tuple(accuracy)) if isinstance(accuracy, (list, tuple)) else str(accuracy)
            param = f"模式={mode}"
            if mode in ("homework", "both"):
                param += f" 正确率={acc_desc}%"
            if mode in ("time", "both"):
                param += f" 时长={total_minutes}分钟/本"
            task.log("info", f"[启动] {param} 共 {total} 门课")
            parallel = parallel_courses and total > 1

            if parallel:
                names = [p.get("name") or p["cid"] for p in plans]
                task.log("info", f"=== 并发跑 {total} 门课：{'、'.join('《' + n + '》' for n in names)} ===")
                with ThreadPoolExecutor(max_workers=min(total, 4)) as pool:
                    futures = []
                    for p in plans:
                        name = p.get("name") or p["cid"]
                        cnt = len(p.get("chapters") or [])
                        task.log("info", f"--- 《{name}》{cnt} 个章节 ---")
                        futures.append(pool.submit(_run_one, p, _prefixed(name)))
                    for fut in futures:
                        try:
                            res = fut.result()
                        except Exception as exc:
                            task.log("err", f"某门课异常：{exc}")
                            continue
                        for k in agg:
                            agg[k] += res.get(k, 0)
                task.log("info", f"=== {total} 门课并发结束 ===")
            elif mode == "both":
                # 两阶段：先把所有课本的作业刷完，再统一刷时长
                task.log("info", f"=== 阶段 1/2 · 刷作业（正确率 {accuracy}%）===")
                for idx, p in enumerate(plans):
                    if task.stop_token.stopped:
                        break
                    name = p.get("name") or p["cid"]
                    cnt = len(p.get("chapters") or [])
                    task.log("info", f"--- [{idx + 1}/{total}] 《{name}》{cnt} 节 作业 ---")
                    res = _run_phase(p, "homework", task.log)
                    for k in agg:
                        agg[k] += res.get(k, 0)

                if not task.stop_token.stopped:
                    task.log("info", "=== 阶段 2/2 · 刷时长 ===")
                    for idx, p in enumerate(plans):
                        if task.stop_token.stopped:
                            break
                        name = p.get("name") or p["cid"]
                        cnt = len(p.get("chapters") or [])
                        task.log("info", f"--- [{idx + 1}/{total}] 《{name}》{cnt} 节 时长 ---")
                        res = _run_phase(p, "time", task.log)
                        for k in agg:
                            agg[k] += res.get(k, 0)
                task.log("info", "=== 作业和时长都跑完了 ===")
            else:
                for idx, p in enumerate(plans):
                    if task.stop_token.stopped:
                        break
                    if total > 1:
                        name = p.get("name") or p["cid"]
                        cnt = len(p.get("chapters") or [])
                        task.log("info", f"=== [{idx + 1}/{total}] 《{name}》{cnt} 个章节 ===")
                    res = _run_one(p, task.log)
                    for k in agg:
                        agg[k] += res.get(k, 0)

            task.result = agg
            task.status = "stopped" if task.stop_token.stopped else "done"
            task.log("info", f"任务结束：{agg}")
        except Exception as exc:
            task.error = str(exc)
            task.status = "error"
            task.log("err", f"任务异常：{exc}")
        finally:
            task.finished_at = time.time()

    task.thread = threading.Thread(target=work, name=f"task-{username}", daemon=True)
    task.thread.start()
    return task


@app.post("/api/accounts/{username}/run", dependencies=[Depends(check_auth)])
def run_task(username: str, body: RunBody):
    task = _task(username)
    if _busy(task):
        raise HTTPException(status_code=409, detail="该账号已有任务在运行")

    client = get_client(username)
    accuracy = body.accuracy

    # 新格式：一次带多门课；老格式（单 cid）继续兼容
    if body.courses:
        raw = [c for c in body.courses if c.get("cid")]
    elif body.cid:
        raw = [{"cid": body.cid, "uid": body.uid, "classid": body.classid,
                "chapters": body.chapters, "units": body.units}]
    else:
        raise HTTPException(status_code=400, detail="没有指定课程")

    if not raw:
        raise HTTPException(status_code=400, detail="没有指定课程")

    plans: List[dict] = []
    for c in raw:
        cid = str(c.get("cid"))
        chapters = c.get("chapters") or None
        units = c.get("units") or None
        if not chapters and not units:
            raise HTTPException(status_code=400, detail=f"课程 {cid} 没选章节或单元")

        uid = c.get("uid")
        classid = c.get("classid")
        name = c.get("name") or ""
        if not uid or not classid or not name:
            ok, info, msg = client.get_course_info(cid)
            if not ok:
                raise HTTPException(status_code=502, detail=f"课程 {cid}：{msg}")
            uid = uid or info["uid"]
            classid = classid or info["classid"]
            name = name or info.get("name") or cid

        plans.append({"cid": cid, "uid": uid, "classid": classid, "name": name,
                      "chapters": chapters, "units": units})

    run_mode = body.mode if body.mode in ("homework", "time", "both") else "homework"
    _launch_task(
        username, client, run_mode, plans,
        accuracy=accuracy,
        total_minutes=body.total_minutes,
        random_range=body.random_range,
        concurrency=body.concurrency,
        parallel_courses=body.course_concurrency,
        include_hidden=body.include_hidden,
    )

    return {"ok": True, "status": "running", "courses": [p["name"] for p in plans],
            "parallel": bool(body.course_concurrency and len(plans) > 1)}


@app.post("/api/accounts/{username}/stop", dependencies=[Depends(check_auth)])
def stop_task(username: str):
    task = TASKS.get(username)
    if not task or task.status != "running":
        return {"ok": False, "detail": "没有正在运行的任务"}
    task.stop_token.stop()
    task.status = "stopping"
    task.log("warn", "已请求停止，等待当前章节结束…")
    return {"ok": True}


@app.get("/api/accounts/{username}/task", dependencies=[Depends(check_auth)])
def task_state(username: str, offset: int = 0):
    return _task(username).snapshot(offset)


# --------------------------------------------------------------------------- #
# 批量启动
# --------------------------------------------------------------------------- #

def _batch_prepare_one(username: str, hint: str, mode: str, accuracy: int,
                       duration: int, scope: str, fallback_all: bool,
                       max_courses: int = 0, unit_scope: Optional[dict] = None,
                       assess_only: bool = False) -> tuple:
    """给一个账号准备好 plans（可能多门课）。返回 (用户名, [课程名], plans, 失败原因)。"""
    task = _task(username)
    if _busy(task):
        return username, None, None, "已有任务在跑"

    if not STORE.get(username):
        return username, None, None, f"库里没有这个号（{username}）"

    try:
        client = get_client(username)
    except HTTPException as exc:
        return username, None, None, f"登录失败：{exc.detail}"

    ok, courses, msg = runner.list_courses(client)
    if not ok or not courses:
        return username, None, None, f"拉课程失败：{msg}"

    # 用这个账号自己的课程列表去匹配，所以不同账号可以命中不同的课
    picked: List[dict] = []
    if hint:
        for h in assistant.split_hints(hint):
            ranked = assistant.rank_courses(courses, h)
            if ranked and ranked[0][1] >= 0.4:
                c = ranked[0][0]
                if all(str(c.get("cid")) != str(p.get("cid")) for p in picked):
                    picked.append(c)
        if not picked:
            if not fallback_all:
                return username, None, None, f"没匹配到「{hint}」"
            picked = list(courses)
    else:
        # 没指定课本：默认只刷第一门；明确给了本数就取前 N 门
        picked = list(courses[:max_courses]) if max_courses else list(courses[:1])

    # 指定了课本时，本数只作为上限
    if hint and max_courses and len(picked) > max_courses:
        picked = picked[:max_courses]

    plans: List[dict] = []
    names: List[str] = []
    reasons: List[str] = []

    for course in picked:
        cid = str(course.get("cid"))
        cname = course.get("name") or cid

        ok, info, msg = client.get_course_info(cid)
        if not ok:
            reasons.append(f"{cname}:读课程信息失败")
            continue

        ok, data, msg = runner.list_units(client, cid)
        if not ok:
            reasons.append(f"{cname}:拉章节失败")
            continue

        chapters: List[dict] = []
        for unit_key, leaves in (data.get("leaves_by_unit") or {}).items():
            for ch in (leaves or []):
                if ch.get("isvisible") == "false" and not assess_only:
                    continue
                ch["_unit"] = int(unit_key) if str(unit_key).isdigit() else unit_key
                chapters.append(ch)

        chapters = _filter_chapters(chapters, unit_scope, assess_only)
        if not chapters:
            reasons.append(f"{cname}:按单元/考核筛选后没有章节")
            continue

        plan = {"cid": cid, "uid": info["uid"], "classid": info["classid"],
                "name": cname, "chapters": chapters, "units": None}
        if mode in ("time", "both"):
            if scope == "per_unit":
                plan["per_unit_minutes"] = duration
            else:
                plan["total_minutes"] = duration
        plans.append(plan)
        names.append(cname)

    if not plans:
        return username, None, None, "；".join(reasons) or "没有可用课程"

    return username, names, plans, None

class BatchRunBody(BaseModel):
    usernames: List[str]
    # 课本名，可写多个（用 、和 逗号分隔）。每个账号拿自己的课程列表去匹配，
    # 所以不同账号可以命中不同的课。留空 = 刷每个账号的全部课程。
    course_hint: str = ""
    # 单独指定：{"13800138000": "视听说3"}，优先级高于 course_hint
    per_account: Dict[str, str] = {}
    fallback_all: bool = False     # 匹配不到时是否退回刷该账号全部课程
    max_courses: int = 0           # 每个账号最多刷几本，0 = 不限制
    unit_scope: Optional[dict] = None   # {"mode":"only","units":[3]} 之类
    assess_only: bool = False           # 只刷考核章节
    mode: str = "time"             # time / homework
    accuracy: int = 100
    duration_minutes: int = 1200
    duration_scope: str = "total"  # total / per_course / per_unit
    concurrency: int = 1

class PauseBody(BaseModel):
    usernames: List[str] = []
    action: str = "pause"      # pause / resume


def _set_paused(username: str, paused: bool) -> dict:
    """暂停/恢复一个账号的任务。暂停是原地卡住，不是结束。"""
    task = TASKS.get(username)
    if task is None or task.status not in ("running", "paused"):
        return {"username": username, "ok": False, "reason": "没有在跑的任务"}

    if paused:
        if task.status == "paused":
            return {"username": username, "ok": True, "status": "paused"}
        task.pause_token.pause()
        task.status = "paused"
        task.log("info", "已暂停（恢复后从原处继续）")
    else:
        if task.status != "paused":
            return {"username": username, "ok": False, "reason": "任务没在暂停中"}
        task.pause_token.resume()
        task.status = "running"
        task.log("info", "已恢复运行")

    return {"username": username, "ok": True, "status": task.status}


@app.post("/api/accounts/{username}/pause", dependencies=[Depends(check_auth)])
def pause_one(username: str):
    r = _set_paused(username, True)
    if not r["ok"]:
        raise HTTPException(status_code=409, detail=r["reason"])
    return r


@app.post("/api/accounts/{username}/resume", dependencies=[Depends(check_auth)])
def resume_one(username: str):
    r = _set_paused(username, False)
    if not r["ok"]:
        raise HTTPException(status_code=409, detail=r["reason"])
    return r


@app.post("/api/batch/pause", dependencies=[Depends(check_auth)])
def batch_pause(body: PauseBody):
    """批量暂停/恢复。不传 usernames 就作用于所有在跑的任务。"""
    want_pause = body.action != "resume"
    names = [u.strip() for u in body.usernames if u and u.strip()]
    if not names:
        target = ("running", "paused") if want_pause else ("paused",)
        names = [u for u, t in TASKS.items() if t.status in target]

    done, skipped = [], []
    for u in names:
        r = _set_paused(u, want_pause)
        (done if r["ok"] else skipped).append(r)

    return {
        "action": "pause" if want_pause else "resume",
        "ok_count": len(done),
        "ok": done,
        "skipped": skipped,
    }


@app.post("/api/batch/run", dependencies=[Depends(check_auth)])
def batch_run(body: BatchRunBody):
    names = [u.strip() for u in body.usernames if u and u.strip()]
    if not names:
        raise HTTPException(status_code=400, detail="没有选中账号")
    mode = body.mode if body.mode in ("homework", "time", "both") else "time"
    scope = body.duration_scope if body.duration_scope in ("total", "per_course", "per_unit") else "total"

    started, skipped = [], []

    # 登录+拉课程+拉章节比较慢，4 路并发准备；起任务本身是独立的
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(_batch_prepare_one, u,
                        (body.per_account.get(u) or body.course_hint).strip(), mode,
                        body.accuracy, body.duration_minutes, scope, body.fallback_all,
                        body.max_courses, body.unit_scope, body.assess_only)
            for u in names
        ]
        for fut in futures:
            try:
                username, cnames, plans, reason = fut.result()
            except Exception as exc:
                skipped.append({"username": "?", "reason": f"准备失败：{exc}"})
                continue

            if reason:
                skipped.append({"username": username, "reason": reason})
                continue

            try:
                client = get_client(username)
                _launch_task(
                    username, client, mode, plans,
                    accuracy=body.accuracy,
                    total_minutes=body.duration_minutes,
                    concurrency=body.concurrency,
                )
                started.append({"username": username, "courses": cnames})
            except Exception as exc:
                skipped.append({"username": username, "reason": f"启动失败：{exc}"})

    return {"started": started, "skipped": skipped,
            "started_count": len(started), "skipped_count": len(skipped)}

# --------------------------------------------------------------------------- #
# AI 助手：一句话加账号 + 选课本 + 起任务
# --------------------------------------------------------------------------- #


class ChatBody(BaseModel):
    message: str
    history: Optional[List[dict]] = None
    image: Optional[str] = None      # data:image/xxx;base64,...  多模态识别用
    session_id: Optional[str] = None # 前端会话 id，用来记住这次聊到哪了
    request_id: Optional[str] = None # 前端生成的请求 id，断线重试时用它去重


# 每个会话记住「上次刷的号 / 课本 / 模式 / 参数」，用户省略时自动补全
CHAT_MEMORY: Dict[str, dict] = {}
MEM_LOCK = threading.Lock()   # 多线程下改记忆要加锁


def _memory_path():
    try:
        return STORE.path.parent / "chat_memory.json"
    except Exception:
        return None


def _load_memory() -> None:
    p = _memory_path()
    if not p or not p.exists():
        return
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            CHAT_MEMORY.update({k: v for k, v in data.items() if isinstance(v, dict)})
    except Exception:
        pass


def _save_memory() -> None:
    p = _memory_path()
    if not p:
        return
    with MEM_LOCK:
        _save_memory_locked(p)


def _save_memory_locked(p) -> None:
    try:
        # 只留最近 200 个会话，别无限涨
        if len(CHAT_MEMORY) > 10:
            for k in list(CHAT_MEMORY)[: len(CHAT_MEMORY) - 10]:
                CHAT_MEMORY.pop(k, None)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(CHAT_MEMORY, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
    except Exception:
        pass


def _clear_login_failed(username: str) -> None:
    """账号密码变了或被删了，把各会话里针对它的「登录失败」标记清掉。"""
    changed = False
    with MEM_LOCK:
        for mem in CHAT_MEMORY.values():
            bad = mem.get("login_failed") or {}
            if bad.get("username") == username:
                mem.pop("login_failed", None)
                changed = True
    if changed:
        _save_memory()


def _mem(session_id: Optional[str]) -> dict:
    return CHAT_MEMORY.setdefault(session_id or "default", {})


def _mem_context(mem: dict) -> str:
    bits = []
    if mem.get("username"):
        bits.append(f"账号={mem['username']}")
    if mem.get("courses"):
        bits.append("课本=" + "、".join(mem["courses"]))
    if mem.get("mode"):
        bits.append("模式=" + ("刷时长" if mem["mode"] == "time" else "刷作业"))
    if mem.get("accuracy") is not None:
        bits.append(f"正确率={mem['accuracy']}%")
    if mem.get("duration"):
        scope_cn = {"total": "总共", "per_course": "每本", "per_unit": "每单元"}.get(mem.get("scope"), "总共")
        bits.append(f"时长={mem['duration']} 分钟（{scope_cn}）")
    return "；".join(bits) if bits else "（空）"


def _merge_with_memory(plan: dict, mem: dict, message: str = "") -> dict:
    """用户省略的字段用会话记忆补全。"""
    if plan["action"] in ("list", "stop"):
        return plan

    if not plan["username"]:
        plan["username"] = mem.get("username")
    if not plan["course_hints"]:
        plan["course_hints"] = list(mem.get("courses") or [])
    if not plan["mode"]:
        plan["mode"] = mem.get("mode")
    if plan["accuracy"] is None and plan["mode"] == "homework":
        plan["accuracy"] = mem.get("accuracy")
    if plan["duration_minutes"] is None and plan["mode"] == "time":
        plan["duration_minutes"] = mem.get("duration")
        if plan["duration_minutes"]:
            plan["duration_scope"] = mem.get("scope") or "total"

    # 模型没听懂，但明显是在延续上一次：改参数、或者直接说「再刷一次」
    if plan["action"] == "unknown" and mem.get("username") and mem.get("courses"):
        continuing = (
            plan["duration_minutes"] is not None
            or plan["mode"] is not None
            or plan["accuracy"] is not None
            or bool(re.search(
                r"再刷|再来|继续|重刷|一样|同样|按上次|照旧"
                r"|刷这|刷那|这本|那本|这个|那个|挂这|挂那|跑这|跑那", message or ""))
        )
        if continuing:
            plan["action"] = "run"

    return plan


def _remember(mem: dict, **kw) -> None:
    changed = False
    for k, v in kw.items():
        if v is not None and v != [] and v != "":
            mem[k] = v
            changed = True
    if changed:
        _save_memory()

HELP_TEXT = (
    "没太听懂。可以这样说：\n"
    "· 加账号 13800138000 密码 abc123，综合教程1，作业刷 95 分\n"
    "· 给 13800138000 刷时长 800 分钟，视听说\n"
    "· 所有账号刷综合教程1\n"
    "· 现在哪些在跑 / 全部暂停 / 恢复运行\n"
    "· 停止 13800138000 / 有哪些账号"
)


def _mask(pw: str) -> str:
    """回显密码时只露首尾，够看出拆没拆错就行。"""
    pw = pw or ""
    if len(pw) <= 2:
        return "*" * len(pw)
    if len(pw) <= 6:
        return pw[0] + "*" * (len(pw) - 2) + pw[-1]
    return pw[:2] + "*" * (len(pw) - 4) + pw[-2:]


def _chat_reply(text: str, plan: dict, engine: str, started: bool = False, extra: Optional[dict] = None):
    payload = {"reply": text, "plan": plan, "engine": engine, "started": started}
    if extra:
        payload.update(extra)
    return payload


class ForgetBody(BaseModel):
    keep: Optional[str] = None      # 保留这个会话的记忆，其余全清


@app.post("/api/chat/forget", dependencies=[Depends(check_auth)])
def chat_forget(body: ForgetBody):
    """新建会话时调用：清掉旧会话的记忆，省内存也省 token。"""
    keep = body.keep
    removed = [k for k in list(CHAT_MEMORY) if k != keep]
    for k in removed:
        CHAT_MEMORY.pop(k, None)
    if removed:
        _save_memory()
    return {"ok": True, "removed": len(removed), "left": len(CHAT_MEMORY)}


CHAT_CACHE: Dict[str, tuple] = {}          # request_id -> (时间戳, 回复)
CHAT_CACHE_LOCK = threading.Lock()
CHAT_CACHE_TTL = 300                       # 5 分钟内重复请求直接返回上次结果


def _cache_get(req_id: Optional[str]):
    if not req_id:
        return None
    with CHAT_CACHE_LOCK:
        item = CHAT_CACHE.get(req_id)
        if not item:
            return None
        ts, payload = item
        if time.time() - ts > CHAT_CACHE_TTL:
            CHAT_CACHE.pop(req_id, None)
            return None
        return payload


def _cache_put(req_id: Optional[str], payload) -> None:
    if not req_id:
        return
    with CHAT_CACHE_LOCK:
        CHAT_CACHE[req_id] = (time.time(), payload)
        if len(CHAT_CACHE) > 200:
            for k in list(CHAT_CACHE)[:100]:
                CHAT_CACHE.pop(k, None)


@app.post("/api/chat", dependencies=[Depends(check_auth)])
def chat(body: ChatBody):
    """兜底包一层：AI 链路上任何未预期异常都变成一句人话，不要甩 500 给用户。

    同一个 request_id 重复到达（手机断线重试）时，直接返回上次结果，
    不会重复执行——否则「加账号」「起任务」这类动作会被做两遍。
    """
    req_id = (body.request_id or "").strip() or None
    cached = _cache_get(req_id)
    if cached is not None:
        return cached

    try:
        result = _chat_impl(body)
        _cache_put(req_id, result)
        return result
    except HTTPException:
        raise
    except Exception as exc:
        print(f"[chat] 未捕获异常：{type(exc).__name__}: {exc}", flush=True)
        return _chat_reply(
            f"处理时出了点问题（{type(exc).__name__}）：{exc}\n"
            "可以直接用页面上的「添加账号」表单，或者换个说法再发一次。",
            {}, "error",
        )


def _chat_impl(body: ChatBody):
    # 超长输入只取前 3000 字：再长也解析不出更多信息，白烧 token
    if body.message and len(body.message) > 3000:
        print(f"[chat] 输入过长（{len(body.message)} 字），截到 3000 字解析", flush=True)
        body.message = body.message[:3000]

    image = (body.image or "").strip() or None
    if image:
        if not image.startswith("data:image/"):
            raise HTTPException(status_code=400, detail="图片格式不对，需要 data:image/...;base64,...")
        if len(image) > 8_000_000:
            raise HTTPException(status_code=413, detail="图片太大，前端会先压缩，超过 8MB 请重试")

    mem = _mem(body.session_id)

    # 上一轮问了「选哪本」，这一轮如果只回了个数字，就直接接着跑
    pend = mem.get("pending")
    if pend:
        pick = re.fullmatch(r"\s*(?:第)?\s*([1-9]\d*)\s*(?:个|本|册|条)?\s*", body.message or "")
        options = pend.get("options") or []
        if pick and 0 <= int(pick.group(1)) - 1 < len(options):
            chosen = options[int(pick.group(1)) - 1]
            original = pend.get("message") or ""
            hint = pend.get("hint") or ""
            if hint and hint in original:
                rewritten = original.replace(hint, chosen)
            else:
                rewritten = f"{original}（用《{chosen}》）"
            mem.pop("pending", None)
            _save_memory()
            return chat(ChatBody(message=rewritten, history=body.history,
                                 session_id=body.session_id))
        mem.pop("pending", None)   # 不是选号，丢掉继续正常解析

    plan, engine = assistant.parse(body.message, body.history, image, _mem_context(mem))
    plan = _merge_with_memory(plan, mem, body.message)
    action = plan["action"]
    username = plan["username"]

    # 手机号少打/多打一位时，自动纠正到库里最像的号（要新增账号时不动）
    if username and not STORE.get(username) and not plan.get("password"):
        near = _closest_account(username)
        if near:
            plan["_corrected"] = f"{username} → {near}"
            username = near
            plan["username"] = near

    # ---- 查账号 ----
    if action == "list":
        accs = STORE.public_list()
        if not accs:
            return _chat_reply("现在一个账号都没有。", plan, engine)
        lines = [f"{a['username']}（{a['created_at'][:10] or '日期未知'} 添加）" for a in accs]
        return _chat_reply(f"共 {len(accs)} 个账号：\n" + "\n".join(lines), plan, engine)

    # ---- 删除账号：只指路，不自动删 ----
    if action == "delete":
        return _chat_reply(
            f"删账号要在列表里手动点：找到 {username or '那一行'}，点右边的「删除」。\n"
            "AI 不自动删号——万一它把正在刷的号删了，课程进度和密码都得重来。",
            plan, engine,
        )

    # ---- 暂停 / 恢复 ----
    if action in ("pause", "resume"):
        want_pause = action == "pause"
        names = [username] if username else []
        r = batch_pause(PauseBody(usernames=names, action=action))
        label = "暂停" if want_pause else "恢复"
        text = f"已{label} {r['ok_count']} 个任务"
        if r["skipped"]:
            text += f"；{len(r['skipped'])} 个没动（{r['skipped'][0]['reason']}）"
        return _chat_reply(text, plan, engine)

    # ---- 查进度 ----
    if action == "status":
        accs = STORE.public_list()
        running, done, failed, idle = [], [], [], 0
        for a in accs:
            u = a["username"]
            tk = TASKS.get(u)
            st = tk.status if tk else "idle"
            if st in ("running", "stopping"):
                logs = tk.snapshot(0)["log_total"] if tk else 0
                running.append(f"· {u} 运行中（日志 {logs} 条）")
            elif st == "done":
                r = tk.result or {}
                done.append(f"· {u} 已完成（成功 {r.get('way1_succeed', 0)} / 失败 {r.get('way1_failed', 0)}）")
            elif st == "error":
                failed.append(f"· {u} 出错：{(tk.error or '未知')[:50]}")
            elif st == "stopped":
                done.append(f"· {u} 已停止")
            else:
                idle += 1

        head = (f"共 {len(accs)} 个账号：运行中 {len(running)}、已完成 {len(done)}、"
                f"出错 {len(failed)}、空闲 {idle}")
        parts = [head]
        if running:
            parts.append("运行中：\n" + "\n".join(running[:10]) + ("\n…" if len(running) > 10 else ""))
        if failed:
            parts.append("出错：\n" + "\n".join(failed[:10]))
        if not running and not failed:
            parts.append("现在没有在跑的任务。")
        return _chat_reply("\n\n".join(parts), plan, engine)

    # ---- 停止 ----
    if action == "stop":
        if plan.get("all_accounts") or not username:
            names = [u for u, t in TASKS.items() if _busy(t)]
            if not names:
                return _chat_reply("现在没有在跑的任务。", plan, engine)
            for u in names:
                TASKS[u].stop_token.stop()
                TASKS[u].status = "stopping"
            return _chat_reply(f"已停止 {len(names)} 个任务：{'、'.join(names[:8])}"
                               + ("…" if len(names) > 8 else ""), plan, engine)
        if not username:
            return _chat_reply("要停哪个账号？把手机号告诉我。", plan, engine)
        task = TASKS.get(username)
        if not task or task.status not in ("running", "stopping"):
            return _chat_reply(f"{username} 当前没有在跑的任务。", plan, engine)
        task.stop_token.stop()
        task.status = "stopping"
        task.log("warn", "已请求停止（AI 助手）")
        return _chat_reply(f"已让 {username} 停止，1 秒内生效。", plan, engine)

    # ---- 一句话给所有账号批量起任务 ----
    if plan.get("all_accounts"):
        names = [a["username"] for a in STORE.public_list()]
        if not names:
            return _chat_reply("还没有账号，先加一个。", plan, engine)

        mode = plan["mode"] or "time"
        r = batch_run(BatchRunBody(
            usernames=names,
            course_hint="、".join(plan.get("course_hints") or []),
            fallback_all=False,   # 说了具体课程就只跑有这门的
            mode=mode,
            accuracy=plan["accuracy"] if plan["accuracy"] is not None else 100,
            duration_minutes=plan["duration_minutes"] or 1200,
            duration_scope=plan.get("duration_scope") or "total",
        ))

        lines = [f"给 {len(names)} 个账号批量启动：成功 {r['started_count']}、跳过 {r['skipped_count']}"]
        for s in r["started"][:8]:
            lines.append(f"✓ {s['username']} → {'、'.join(s['courses'])}")
        if r["started_count"] > 8:
            lines.append(f"… 还有 {r['started_count'] - 8} 个")
        for s in r["skipped"][:6]:
            lines.append(f"✗ {s['username']}：{s['reason']}")

        _remember(mem, mode=mode,
                  courses=[n for s in r["started"] for n in s["courses"]][:5])
        return _chat_reply("\n".join(lines), plan, engine, started=True)

    # ---- 闲聊 ----
    if action == "chat":
        return _chat_reply(
            "在的。要刷哪个号、哪本书直接说；也可以说「现在哪些在跑」「全部暂停」。",
            plan, engine,
        )

    # ---- 改昵称 ----
    if action == "nickname":
        return _chat_reply(
            "昵称现在只能在添加账号时填。要改的话：在列表里点「删除」，再用同样的手机号重新添加，"
            "这次把昵称填上——重新添加不会丢课程进度，密码也会一起更新。",
            plan, engine,
        )

    # ---- 测登录 ----
    if action == "login_test":
        if not username:
            return _chat_reply("要测哪个号？把手机号发我。", plan, engine)
        if not STORE.get(username):
            return _chat_reply(_no_such_account(username), plan, engine)
        try:
            get_client(username, force_login=True)
            return _chat_reply(f"{username} 登录成功，密码没问题。", plan, engine)
        except HTTPException as exc:
            return _chat_reply(f"{username} 登录失败：{exc.detail}\n"
                               "去账号列表点「删除」，再重新添加一次把密码换掉。", plan, engine)

    # ---- 查这个号有哪些课 ----
    if action == "courses":
        if not username:
            return _chat_reply("要查哪个号？把手机号发我。", plan, engine)
        if not STORE.get(username):
            return _chat_reply(_no_such_account(username), plan, engine)
        try:
            client = get_client(username)
        except HTTPException as exc:
            return _chat_reply(f"{username} 登录失败：{exc.detail}", plan, engine)
        ok2, courses, msg = runner.list_courses(client)
        if not ok2 or not courses:
            return _chat_reply(f"{username} 拉课程失败：{msg}", plan, engine)
        listing = "\n".join("· " + (c.get("name") or str(c.get("cid"))) for c in courses[:20])
        return _chat_reply(f"{username} 有 {len(courses)} 门课：\n{listing}", plan, engine)

    if action == "unknown" or not username:
        # 图里认出了课本但没给账号：先把识别结果报给用户，再要账号
        hints = plan.get("course_hints") or []
        if hints:
            listing = "\n".join("· " + h for h in hints)
            return _chat_reply(
                f"识别到 {len(hints)} 本课本：\n{listing}\n\n"
                "要给哪个账号刷？把手机号发我，例如：\n"
                f"给 13800138000 刷这些，时长 600 分钟",
                plan, engine,
            )
        return _chat_reply(HELP_TEXT, plan, engine)

    # ---- 加账号 ----
    notes: List[str] = []
    if plan["password"]:
        pw = plan["password"]
        acc = STORE.get(username)

        if acc and acc.get("password") == pw:
            notes.append(f"账号 {username} 已在库里，直接用")
        else:
            # 没加过、或密码变了：先登录校验，登录得上才入库（和网页添加一致）
            try:
                ok_login, msg, client = runner.login(username, pw)
            except Exception as exc:
                return _chat_reply(
                    f"登录 {username} 时网络异常：{type(exc).__name__}: {exc}\n"
                    "稍等几秒再发一次；反复失败就检查服务器能不能访问 WeLearn。",
                    plan, engine,
                )
            if not ok_login:
                if acc:
                    notes.append(f"{username} 已在库里，但新密码登录失败（{msg}），沿用原密码")
                else:
                    return _chat_reply(
                        f"{username} 登录失败，没加：{msg}\n"
                        f"我理解成：手机号「{username}」，密码「{_mask(pw)}」。\n"
                        "如果密码拆错了，把它用引号包起来重发，例如：密码 \"abc 123\"",
                        plan, engine,
                    )
            else:
                SESSIONS[username] = client
                mem.pop("login_failed", None)      # 能登上了，清掉失败标记
                _remember(mem, username=username)
                if acc:
                    STORE.update(username, password=pw)
                    notes.append(f"账号 {username} 的密码已更新")
                else:
                    STORE.add(username, pw, verified=True)
                    notes.append(f"已添加账号 {username}")

    # 只说加账号，没提刷什么
    if action == "add_only" or (not plan["mode"] and not plan.get("course_hints")):
        return _chat_reply(
            "；".join(notes) + "。\n要刷什么？告诉我课本名和模式（作业 95 分 / 时长 800 分钟）。",
            plan, engine,
        )

    # ---- 起任务 ----
    task = _task(username)
    if _busy(task):
        started = ""
        if task.started_at:
            started = time.strftime("%m-%d %H:%M", time.localtime(task.started_at))
        return _chat_reply(
            f"{username} 已经有任务在跑（{task.status}"
            + (f"，{started} 开始" if started else "") + "）。\n"
            "如果页面上看不到它在跑，说明状态卡住了：点一下「停止」清掉再开。",
            plan, engine,
        )

    # 先确认这个号在库里，别拿一个不存在的号去登录
    if not STORE.get(username):
        return _chat_reply(_no_such_account(username), plan, engine)

    # 这个号本轮已经确认密码登不上：别再撞一次登录，直接给解法
    bad = mem.get("login_failed") or {}
    if bad.get("username") == username:
        return _chat_reply(
            f"{username} 在库里的密码登不上（{bad.get('msg') or '帐号或密码错误'}），这次没再重试。\n"
            "两种解法：\n"
            f"· 发「加账号 {username} 密码 新密码」——能登上就直接换掉\n"
            "· 或者去账号列表点「删除」再重新添加",
            plan, engine,
        )

    try:
        client = get_client(username)
    except HTTPException as exc:
        detail = exc.detail
        if "不存在" in detail:
            return _chat_reply(_no_such_account(username), plan, engine)
        mem["login_failed"] = {"username": username, "msg": detail}
        _save_memory()
        return _chat_reply(
            f"{username} 登录失败：{detail}\n"
            "这个号在库里，但存的密码平台不认（可能是改过密码，或者当初就没加对）。\n"
            f"发「加账号 {username} 密码 正确的密码」我就直接更新；"
            "或者去账号列表点「删除」重新添加。",
            plan, engine,
        )

    ok, courses, msg = runner.list_courses(client)
    if not ok or not courses:
        return _chat_reply(f"拉课程失败：{msg}", plan, engine)

    hints = plan.get("course_hints") or []
    if not hints:
        names = "\n".join("· " + (c.get("name") or str(c.get("cid"))) for c in courses[:12])
        return _chat_reply(f"没说刷哪本书。这个账号有这些课：\n{names}", plan, engine)

    # 逐本匹配 + 拉章节；能用的放进 plans，其余记到 unmatched
    plans: List[dict] = []
    unmatched: List[str] = []
    ambiguous: Dict[str, dict] = {}
    for hint in hints:
        ranked = assistant.rank_courses(courses, hint)
        if not ranked or ranked[0][1] < 0.4:
            unmatched.append(hint)
            continue

        course = ranked[0][0]
        cid = str(course.get("cid"))
        cname = course.get("name") or cid

        # 前两名分数接近 = 有歧义。仍然按最匹配的跑，但要在回复里说清楚，
        # 不能因为一个名字含糊就卡住其余几本。
        if len(ranked) > 1 and ranked[1][1] >= 0.4 and (ranked[0][1] - ranked[1][1]) < 0.08:
            ambiguous[hint] = {
                "chosen": cname,
                "options": [c.get("name") for c, sc in ranked[:4] if sc >= 0.4],
            }

        ok, info, msg = client.get_course_info(cid)
        if not ok:
            unmatched.append(f"{hint}（读课程信息失败：{msg}）")
            continue

        ok, data, msg = runner.list_units(client, cid)
        if not ok:
            unmatched.append(f"{hint}（拉章节失败：{msg}）")
            continue

        chapters: List[dict] = []
        want_hidden = False   # 不可见章节一律不刷（用户确认：不可见就算了）
        for unit_key, leaves in (data.get("leaves_by_unit") or {}).items():
            for ch in (leaves or []):
                if ch.get("isvisible") == "false" and not want_hidden:
                    continue
                # 记下所属单元，按单元分配时长时要用
                ch["_unit"] = int(unit_key) if str(unit_key).isdigit() else unit_key
                chapters.append(ch)

        # 按「第几单元 / 只刷考核」筛一遍
        chapters = _filter_chapters(chapters, plan.get("unit_scope"), plan.get("assess_only"))
        if not chapters:
            if plan.get("assess_only"):
                unmatched.append(f"{hint}（没有可见的考核章节）")
            elif (plan.get("unit_scope") or {}).get("mode") not in (None, "all"):
                unmatched.append(f"{hint}（指定单元里没有可刷章节）")
            else:
                unmatched.append(f"{hint}（没有可刷章节）")
            continue

        plans.append({
            "cid": cid, "uid": info["uid"], "classid": info["classid"],
            "name": cname, "chapters": chapters, "units": None,
        })

    if not plans:
        names = "\n".join("· " + (c.get("name") or str(c.get("cid"))) for c in courses[:12])
        prefix = ("没匹配到：" + "、".join(unmatched) + "\n") if unmatched else "一本都没匹配上。\n"
        return _chat_reply(prefix + f"这个账号有这些课：\n{names}\n换个说法再试一次。", plan, engine)

    # 没说刷作业还是刷时长时，默认刷时长（配合下面 1200 分钟的默认值）
    mode = plan["mode"] or "time"

    def _alloc_time():
        """按口径把时长分到各本书上，返回 (总分钟, 口径, 说明片段, 是否被压过)。"""
        requested = plan["duration_minutes"] or 1200
        scope = plan.get("duration_scope") or "total"
        parts, capped_any = [], False

        if scope == "per_unit":
            for p in plans:
                unit_count = len({ch.get("_unit", 0) for ch in p["chapters"]})
                p["per_unit_minutes"] = requested
                parts.append(f"《{p['name']}》{unit_count} 个单元 × {requested} 分钟")
        elif scope == "per_course":
            for p in plans:
                p["total_minutes"] = requested
                b = assistant.plan_time_budget(requested, len(p["chapters"]))
                capped_any = capped_any or b["capped"]
                parts.append(f"《{p['name']}》{len(p['chapters'])} 节 × {b['per_course']} 秒")
        else:
            total_ch = sum(len(p["chapters"]) for p in plans) or 1
            for p in plans:
                alloc = max(1, round(requested * len(p["chapters"]) / total_ch))
                p["total_minutes"] = alloc
                b = assistant.plan_time_budget(alloc, len(p["chapters"]))
                capped_any = capped_any or b["capped"]
                parts.append(f"《{p['name']}》{len(p['chapters'])} 节 × {b['per_course']} 秒")

        return requested, scope, parts, capped_any

    scope_label_map = {"per_unit": "每单元", "per_course": "每本", "total": "总共"}

    # 用户指定了单元范围 / 只刷考核，回复里写清楚，避免以为刷了全部
    _scope_note = _scope_desc(plan.get("unit_scope"), plan.get("assess_only"))
    if _scope_note:
        notes.append(f"范围：{_scope_note}")

    if mode == "both":
        # 正确率和时长都说了：先刷作业，再刷时长，两件都做完
        requested, scope, parts, capped_any = _alloc_time()
        accuracy = plan["accuracy"] if plan["accuracy"] is not None else 100
        notes.append(
            f"{len(plans)} 本，先刷作业（正确率 {accuracy}%），再刷时长"
            f"（{scope_label_map[scope]} {requested} 分钟）：" + "；".join(parts)
        )
        if capped_any:
            notes.append("有课本单节超了平台 1800 秒上限，已自动压缩")
        _launch_task(
            username, client, "both", plans,
            accuracy=accuracy, total_minutes=requested,
            random_range=0, concurrency=1,
            include_hidden=False,
        )

    elif mode == "time":
        requested, scope, parts, capped_any = _alloc_time()
        if not plan["duration_minutes"]:
            notes.append("没说时长，默认按 1200 分钟")
        notes.append(f"{len(plans)} 本，{scope_label_map[scope]} {requested} 分钟：" + "；".join(parts))
        if capped_any:
            notes.append("有课本单节超了平台 1800 秒上限，已自动压缩")
        _launch_task(
            username, client, "time", plans,
            total_minutes=requested, random_range=0, concurrency=1,
            include_hidden=False,
        )

    else:
        accuracy = plan["accuracy"] if plan["accuracy"] is not None else 100
        notes.append(
            f"{len(plans)} 本，刷作业，正确率 {accuracy}%：" +
            "、".join(f"《{p['name']}》{len(p['chapters'])} 节" for p in plans)
        )
        _launch_task(username, client, "homework", plans, accuracy=accuracy,
                     include_hidden=False)

    if ambiguous:
        lines = []
        for hint, info in ambiguous.items():
            opts = "、".join(f"《{n}》" for n in info["options"])
            lines.append(f"「{hint}」有 {len(info['options'])} 本，这次用了《{info['chosen']}》；"
                         f"要换就说全名：{opts}")
        notes.append("\n".join(lines))

    if unmatched:
        notes.append("未匹配：" + "、".join(unmatched))

    if plan.get("_corrected"):
        notes.append(f"（你说的号库里没有，按 {plan['_corrected'].split(' → ')[1]} 处理了）")

    # 记住这次刷的号、课本、模式、参数，下一轮省略时自动补全
    _remember(
        mem,
        username=username,
        courses=[p["name"] for p in plans],
        mode=mode,
    )
    if mode == "homework":
        _remember(mem, accuracy=(plan["accuracy"] if plan["accuracy"] is not None else 100))
    else:
        _remember(mem, duration=plan["duration_minutes"], scope=plan.get("duration_scope") or "total")

    return _chat_reply("；".join(notes) + "。\n任务已启动，进度看下面日志。", plan, engine,
                       started=True,
                       extra={"username": username, "courses": [p["name"] for p in plans]})


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #

def main() -> None:
    _load_memory()
    import uvicorn

    host = os.environ.get("AUTOWL_HOST", "127.0.0.1")
    port = int(os.environ.get("AUTOWL_PORT", "8848"))
    ai = f"llm:{assistant.LLM_MODEL}" if assistant.llm_available() else "规则(未配 LLM)"
    print(f"[auto-welearn] http://{host}:{port}  账号数={STORE.count()}  令牌={'开' if AUTH_TOKEN else '关'}  AI={ai}")
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    main()
