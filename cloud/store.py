# -*- coding: utf-8 -*-
"""账号持久化。

云端没有 PyQt5 的内存 AccountManager，账号必须落盘，否则重启就丢。
默认路径 ~/.auto-welearn/accounts.json，文件权限 0600。

注意：密码以明文存储（WeLearn 登录需要原文加密，无法存哈希）。
服务器上请确保该目录只有运行用户可读，且不要把 accounts.json 提交进仓库。
"""
from __future__ import annotations

import json
import os
import stat
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import Dict, List, Optional, Tuple

DEFAULT_PATH = Path(os.environ.get("AUTOWL_DATA", Path.home() / ".auto-welearn")) / "accounts.json"


def _secure(path: Path) -> None:
    """尽力把文件/目录权限收紧到仅本人可读写。"""
    try:
        if path.is_dir():
            os.chmod(path, stat.S_IRWXU)
        elif path.exists():
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


class AccountStore:
    """线程安全的账号表。"""

    def __init__(self, path: Path = DEFAULT_PATH) -> None:
        self.path = Path(path)
        self._lock = Lock()
        self._accounts: List[dict] = []
        self._load()

    # ---------------- 内部 ----------------

    def _load(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _secure(self.path.parent)

        if not self.path.exists():
            self._accounts = []
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data = data.get("accounts", [])
            self._accounts = [a for a in data if a.get("username")]
        except Exception:
            # 文件损坏时保留原件，避免直接覆盖用户数据
            self._accounts = []

    def _save(self) -> None:
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps({"accounts": self._accounts}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        _secure(tmp)
        tmp.replace(self.path)
        _secure(self.path)

    # ---------------- 对外 ----------------

    def all(self) -> List[dict]:
        with self._lock:
            return [dict(a) for a in self._accounts]

    def public_list(self) -> List[dict]:
        """给前端用，不含密码。"""
        with self._lock:
            return [
                {
                    "username": a["username"],
                    "nickname": a.get("nickname", ""),
                    "has_password": bool(a.get("password")),
                    # 添加时间：ISO 8601 带时区，老数据没有就留空
                    "created_at": a.get("created_at", ""),
                    # 添加时是否验证过登录
                    "verified_at": a.get("verified_at", ""),
                    # 上一次跑任务刷的课本（名字，多本用、连起来）
                    "last_course": a.get("last_course", ""),
                    "last_course_at": a.get("last_course_at", ""),
                }
                for a in self._accounts
            ]

    def get(self, username: str) -> Optional[dict]:
        with self._lock:
            for a in self._accounts:
                if a["username"] == username:
                    return dict(a)
        return None

    def add(self, username: str, password: str, nickname: str = "", verified: bool = False) -> bool:
        """新增账号。verified=True 表示加之前已经验证过能登录，会记下验证时间。"""
        username = (username or "").strip()
        password = (password or "").strip()
        if not username or not password:
            return False
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self._lock:
            if any(a["username"] == username for a in self._accounts):
                return False
            self._accounts.append(
                {
                    "username": username,
                    "password": password,
                    "nickname": (nickname or "").strip(),
                    # 添加时间：带本地时区偏移，跨时区看也不会错
                    "created_at": now,
                    "verified_at": now if verified else "",
                }
            )
            self._save()
        return True

    def set_last_course(self, username: str, text: str) -> bool:
        """记下这个号上一次刷的是哪本书（任务启动时调用）。"""
        text = (text or "").strip()
        if not text:
            return False
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        with self._lock:
            for a in self._accounts:
                if a["username"] == username:
                    a["last_course"] = text
                    a["last_course_at"] = now
                    self._save()
                    return True
        return False

    def update(self, username: str, password: Optional[str] = None, nickname: Optional[str] = None) -> bool:
        with self._lock:
            for a in self._accounts:
                if a["username"] == username:
                    if password:
                        a["password"] = password
                    if nickname is not None:
                        a["nickname"] = nickname
                    self._save()
                    return True
        return False

    def remove(self, username: str) -> bool:
        with self._lock:
            before = len(self._accounts)
            self._accounts = [a for a in self._accounts if a["username"] != username]
            if len(self._accounts) != before:
                self._save()
                return True
        return False

    def import_text(self, text: str) -> Tuple[int, int, str]:
        """批量导入。每行 `用户名,密码[,昵称]`，支持 # 注释与空行。

        返回 (新增数, 跳过数, 错误信息)。
        """
        added = skipped = 0
        for raw in (text or "").splitlines():
            line = raw.strip().lstrip("\ufeff")
            if not line or line.startswith("#"):
                continue
            parts = [p.strip() for p in line.replace("\t", ",").split(",")]
            if len(parts) < 2 or not parts[0] or not parts[1]:
                skipped += 1
                continue
            nickname = parts[2] if len(parts) > 2 else ""
            if self.add(parts[0], parts[1], nickname):
                added += 1
            else:
                skipped += 1
        return added, skipped, ""

    def count(self) -> int:
        with self._lock:
            return len(self._accounts)
