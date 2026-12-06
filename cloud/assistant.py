# -*- coding: utf-8 -*-
"""AI 助手：把自然语言指令解析成结构化动作，并提供课程匹配与时长预算工具。

设计成两层：
  1. parse_with_llm  —— 配了 OpenAI 兼容接口就用大模型解析（更懂自由说法）
  2. parse_fallback  —— 没配 key 时用内置规则，覆盖常见说法，保证功能可用

配置（环境变量，写在 run.bat 里）：
  AUTOWL_LLM_BASE   例如 https://api.deepseek.com/v1
  AUTOWL_LLM_KEY    你的 key
  AUTOWL_LLM_MODEL  例如 deepseek-chat

不配也能用，只是说法要贴近常见格式。
"""
from __future__ import annotations

import difflib
import json
import os
import re
from typing import Dict, List, Optional, Tuple

import requests

LLM_BASE = os.environ.get("AUTOWL_LLM_BASE", "").rstrip("/")
LLM_KEY = os.environ.get("AUTOWL_LLM_KEY", "")
LLM_MODEL = os.environ.get("AUTOWL_LLM_MODEL", "deepseek-v4-pro")

# 平台单节上限
MAX_SECONDS_PER_COURSE = 1800

SYSTEM_PROMPT = """你是 WeLearn 自动学习工具的操作助手。把用户的话解析成 JSON，只输出 JSON，不要解释。

字段：
  action            "add_and_run" 加账号并开始任务 | "add_only" 只加账号 | "run" 对已有账号开始任务
                    | "stop" 停止 | "pause" 暂停 | "resume" 恢复 | "delete" 删账号 | "list" 查账号 | "status" 查任务进度/失败情况 | "unknown" 听不懂
  username          手机号，没有就 null
  password          密码，没有就 null
  course_hints      课本/课程名数组，用户提几本就有几个元素，没有就 null
  mode              "homework" 刷作业 | "time" 刷时长 | "both" 两样都要；
                    用户同时给了正确率和时长时必须是 "both"（两件都要做完）；
                    只说了一样就填那一样；都没说就 null（服务端默认刷时长 1200 分钟）
  accuracy          作业正确率整数 0-100，没说就 null
  duration_minutes  刷时长的**分钟数**，没说就 null。
                    用户用小时说也要换算成分钟：2 小时 → 120，2h → 120，
                    半小时 → 30，一个半小时 → 90，2小时30分钟 → 150
  duration_scope    duration_minutes 的含义，必须是这三个之一：
                    "total"       全部课程加起来这么多（用户说「刷 800 分钟」）
                    "per_course"  每本书各自这么多（用户说「每本 800 分钟」）
                    "per_unit"    每个单元各自这么多（用户说「每个单元刷 30 分钟」）
                    没说就 "total"
  all_accounts      用户说「所有账号」「全部账号」「每个号」时填 true，否则 false
  unit_scope        用户指定了单元时填，否则 {"mode":"all"}：
                    「只刷第3单元」→ {"mode":"only","units":[3]}
                    「第2到第4单元」→ {"mode":"range","from":2,"to":4}
                    「前3个单元」→ {"mode":"first","count":3}
  assess_only       用户说「只刷考核」时为 true，否则 false
  reply             用中文一句话说明你打算做什么，给用户看

示例：
用户：帮我加个号 13800138000 密码 abc123，综合教程2，作业刷 95 分
输出：{"action":"add_and_run","username":"13800138000","password":"abc123","course_hints":["综合教程2"],"mode":"homework","accuracy":95,"duration_minutes":null,"reply":"添加并刷作业，正确率 95%"}

用户可能同时发一张图片（课本封面、课程列表截图、教务系统页面）。图里的课本名同样要抽到 course_hints 里。

硬规则（违反就会出错）：
1. course_hints 里的名字必须能在用户这句话里找到，或者来自图片。**绝对不许编造**用户没提过的课本。
2. 只要句子里出现「分钟」「小时」「h」，mode 必须是 "time"。
3. 出现「作业」「正确率」「分数」「做题」，mode 必须是 "homework"。
4. 用户说「每个单元」「每单元」→ duration_scope="per_unit"；「每本」「每门」「各本」→ "per_course"；否则 "total"。
5. 不确定的字段一律填 null，不要猜。
6. 手机号和密码可能连在一起写（如「13800138000abc123」），要拆成 username="13800138000"、password="abc123"。

重要：用户说话会省略和指代。遇到下面这些，结合【会话已知】把没说的字段留 null，由服务端补全：
  「再刷一次」「继续」        → action 按上次的模式，其余留 null
  「换成 800 分钟」「改成作业」→ 只填改动的那个字段，其余留 null
  「那个号」「这个账号」       → username 留 null
  「那本书」「刚才那本」       → course_hints 留 null
不要自己编造用户没提过的账号或课本名。

用户：给 13800138000 把综合教程和视听说都刷 800 分钟
输出：{"action":"run","username":"13800138000","password":null,"course_hints":["综合教程","视听说"],"mode":"time","accuracy":null,"duration_minutes":800,"duration_scope":"total","reply":"两本一共刷 800 分钟"}

用户：给 13800138000 每个单元刷 30 分钟
输出：{"action":"run","username":"13800138000","password":null,"course_hints":null,"mode":"time","accuracy":null,"duration_minutes":30,"duration_scope":"per_unit","reply":"每个单元刷 30 分钟"}

用户：把视听说和综合教程都刷 600 分钟
输出：{"action":"run","username":null,"password":null,"course_hints":["视听说","综合教程"],"mode":"time","accuracy":null,"duration_minutes":600,"duration_scope":"total","reply":"两本一共 600 分钟"}

用户：那本书作业刷 90 分
输出：{"action":"run","username":null,"password":null,"course_hints":null,"mode":"homework","accuracy":90,"duration_minutes":null,"duration_scope":"total","reply":"按上次的课本刷作业 90%"}
"""


# --------------------------------------------------------------------------- #
# 解析
# --------------------------------------------------------------------------- #

def llm_available() -> bool:
    return bool(LLM_BASE and LLM_KEY)


def _loads_loose(text: str) -> dict:
    """模型可能套 ```json 围栏或前后加话，这里抠出第一个完整 JSON 对象。"""
    s = (text or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    try:
        return json.loads(s)
    except Exception:
        pass
    start, end = s.find("{"), s.rfind("}")
    if start >= 0 and end > start:
        return json.loads(s[start:end + 1])
    raise ValueError("模型没有返回 JSON")


def parse_with_llm(message: str, history: Optional[List[dict]] = None, image: Optional[str] = None, context: Optional[str] = None) -> dict:
    """注意：agent2api 这类网关会把 system 消息丢掉，所以指令必须塞进 user。

    实测：system 里放暗号模型不认；改成单条 user 后能稳定输出 JSON。
    """
    parts = [SYSTEM_PROMPT]
    if context:
        parts.append("【会话已知】" + context)
    hist = (history or [])[-8:]
    if hist:
        parts.append("【最近对话】")
        for h in hist:
            who = "用户" if h.get("role") == "user" else "助手"
            parts.append(f"{who}：{str(h.get('content', ''))[:500]}")
    parts.append(f"用户：{message}")

    payload = "\n\n".join(parts)
    last_err: Exception = ValueError("未调用")
    # 推理模型偶尔会返回空 content，重试两次再放弃
    for _attempt in range(2):
        try:
            # 有图就发多模态内容：text + image_url
            if image:
                user_content = [
                    {"type": "text", "text": payload},
                    {"type": "image_url", "image_url": {"url": image}},
                ]
            else:
                user_content = payload

            resp = requests.post(
                f"{LLM_BASE}/chat/completions",
                headers={"Authorization": f"Bearer {LLM_KEY}", "Content-Type": "application/json"},
                json={
                    "model": LLM_MODEL,
                    "messages": [{"role": "user", "content": user_content}],
                    "temperature": 0,
                    "max_tokens": 900,
                    "response_format": {"type": "json_object"},
                },
                timeout=60,
            )
            resp.raise_for_status()
            msg = resp.json()["choices"][0]["message"]
            content = (msg.get("content") or "").strip()
            if not content:
                # 有些推理模型把内容全放 reasoning_content，content 是空的
                content = (msg.get("reasoning_content") or "").strip()
            if not content:
                last_err = ValueError("模型返回空内容")
                continue
            return _normalize(_loads_loose(content))
        except Exception as exc:
            last_err = exc
    raise last_err


_CN_DIGIT = {"零": "0", "一": "1", "二": "2", "三": "3", "四": "4",
             "五": "5", "六": "6", "七": "7", "八": "8", "九": "9"}


def _digitize(text: str) -> str:
    """把「第三册」里的中文数字换成阿拉伯数字，方便和课程名对齐"""
    return "".join(_CN_DIGIT.get(ch, ch) for ch in text or "")


def split_hints(raw) -> list:
    """把「新视野第三册和视听说」拆成多本；已经是列表就规范化。"""
    if not raw:
        return []
    if isinstance(raw, list):
        items = raw
    else:
        items = re.split(r"[、和及与,，/;；]|还有|以及", str(raw))
    out = []
    for x in items:
        s = str(x).strip().strip("《》\"'")
        if len(s) >= 2:
            out.append(s)
    return out

# 噪声词：这些词出现的地方就是「参数」，把句子切开来找课本名
_NOISE = (
    "帮我", "加个号", "加个", "加账号", "账号", "密码", "课本", "教材", "课程",
    "刷", "挂", "时长", "作业", "正确率", "准确率", "分钟", "小时", "一个", "一下",
    "停止", "停下", "都", "把", "给", "的", "了", "吧",
    "还有", "以及", "和", "及", "与",
    # 时长口径的说法，别被当成课本名
    "每个单元", "每单元", "每本", "每门", "每科", "各本", "各门", "按单元", "单元",
    # 续刷 / 改参数的说法，别当成课本名
    "改成", "换成", "改为", "换为", "再刷", "再来", "继续", "重刷", "一次",
    "刚才", "那个", "这个", "那本", "这本", "上次", "照旧",
    # 批量对象
    "所有账号", "全部账号", "每个账号", "各个账号", "所有号", "全部号", "所有", "全部", "每个", "各个", "都刷一遍",
    "一遍", "全都", "统统",
)
_NOISE_RE = "|".join(re.escape(w) for w in _NOISE)


def _extract_courses(text: str, username: Optional[str], password: Optional[str]) -> list:
    """从一句话里抠出课本名，可能有多本。先删掉账号密码，避免误判。"""
    t = text
    if username:
        t = t.replace(username, " ")
    if password:
        t = t.replace(password, " ")

    # 1) 有「课本/教材/课程/书」关键词：取后面那段，遇到别的参数就截断
    m = re.search(r"(?:课本|教材|课程|书)(?:是|叫|为|:|：)?\s*([^,;。\n]{2,40})", t)
    if m:
        tail = re.split(r"时长|作业|正确率|准确率|分钟|小时|刷|挂|\d+\s*分", m.group(1))[0]
        tail = re.sub(r"^[的是为:：\s]+", "", tail).strip()
        hints = split_hints(tail)
        if hints:
            return hints

    # 2) 没有关键词：把噪声词当分隔符切开，收集像课本名的片段
    cleaned = re.sub(_NOISE_RE, "|", t)
    out = []
    for seg in re.split(r"[|,，。;；、\s]+", cleaned):
        seg = seg.strip("《》\"'（）() ")
        seg = re.sub(r"^[的是为:：]+", "", seg)
        if len(seg) < 2 or not re.search(r"[\u4e00-\u9fa5]", seg):
            continue
        # 「考核」「到第」这类是筛选词，不是课本名
        if all(ch in "考核到第单元只仅光刷挂和及与" for ch in seg):
            continue
        # 问句 / 口头语 / 纯数字单位，都不是课本名
        if re.search(r"来着|告诉我|几点|几个|什么|哪些|多少|了吗|吗$|呢$|吧$", seg):
            continue
        if re.fullmatch(r"[到至]?\d+分?", seg):
            continue
        out.append(seg)
    return out

def split_user_pass(username, password):
    """手机号后面直接粘着密码时拆开：13800138000abc123 → (13800138000, abc123)。

    只有当后半段含字母时才拆，避免把「13800138000 1200」这种拆成密码。
    """
    if not username:
        return username, password
    m = re.match(r"^(1[3-9]\d{9})([A-Za-z0-9!@#$%^&*._\-+]{4,32})$", str(username).strip())
    if m and re.search(r"[A-Za-z]", m.group(2)):
        return m.group(1), (password or m.group(2))
    return username, password


_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_num(s: str):
    """中文数字转数值：一~九、十、十五、二十、半。认不出返回 None。"""
    s = (s or "").strip()
    if not s:
        return None
    if s == "半":
        return 0.5
    if s in _CN_DIGITS:
        return float(_CN_DIGITS[s])
    if "十" in s:
        left, _, right = s.partition("十")
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        if left and left not in _CN_DIGITS:
            return None
        if right and right not in _CN_DIGITS:
            return None
        return float(tens * 10 + ones)
    return None


def _norm_cn_numbers(text: str) -> str:
    """把紧跟「小时/钟头/分钟」的中文数字换成阿拉伯数字，其余不动。"""
    def repl(m):
        v = _cn_num(m.group(1))
        if v is None:
            return m.group(0)
        num = str(int(v)) if float(v).is_integer() else str(v)
        return num + m.group(2)

    return re.sub(r"([零一二两三四五六七八九十半]+)\s*(个?\s*(?:小时|钟头)|分钟)", repl, text)


def extract_duration_minutes(text: str):
    """从一句话里抽出时长（分钟）。支持：90分钟 / 2小时 / 2个小时 / 两小时 /
    半小时 / 1个半小时 / 2小时30分钟 / 1.5h / 3h。"""
    raw = text or ""

    # 「一个半小时」「2个半小时」先处理，否则「半」会被单独当成半小时
    m = re.search(r"([零一二两三四五六七八九十\d]+)\s*个\s*半\s*(?:小时|钟头)", raw)
    if m:
        v = _cn_num(m.group(1))
        if v is None:
            try:
                v = float(m.group(1))
            except ValueError:
                v = None
        if v is not None:
            return int(round((v + 0.5) * 60))

    t = _norm_cn_numbers(raw)

    # 先看「N 小时 M 分钟」这种组合
    m = re.search(r"(\d+(?:\.\d+)?)\s*个?\s*(?:小时|钟头|h\b|hour)\s*(\d+)\s*分钟", t)
    if m:
        return int(round(float(m.group(1)) * 60)) + int(m.group(2))

    # 「1 个半小时」
    m = re.search(r"(\d+(?:\.\d+)?)\s*个?\s*半\s*(?:小时|钟头)", t)
    if m:
        return int(round((float(m.group(1)) + 0.5) * 60))

    # 纯小时
    m = re.search(r"(\d+(?:\.\d+)?)\s*个?\s*(?:小时|钟头|h\b|hour)", t)
    if m:
        return int(round(float(m.group(1)) * 60))

    # 纯分钟
    m = re.search(r"(\d+)\s*(?:分钟|min)", t)
    if m:
        return int(m.group(1))

    return None


def parse_unit_scope(text: str) -> dict:
    """从话里认出「刷哪些单元」。
    返回 {"mode": "all"} / {"mode":"only","units":[3]} /
         {"mode":"range","from":2,"to":4} / {"mode":"first","count":3}
    用户说的是 1-based 的「第 N 单元」。"""
    t = text or ""

    # 前 N 个单元
    m = re.search(r"前\s*([0-9零一二两三四五六七八九十]+)\s*个?\s*单元", t)
    if m:
        raw = m.group(1)
        n = _cn_num(raw)
        if n is None:
            try:
                n = float(raw)
            except ValueError:
                n = None
        if n:
            return {"mode": "first", "count": int(n)}

    # 第 X 到第 Y 单元
    m = re.search(r"第?\s*(\d+)\s*(?:到|至|-|~|～|—)\s*第?\s*(\d+)\s*个?\s*单元", t)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        if a > b:
            a, b = b, a
        return {"mode": "range", "from": a, "to": b}

    # 第 3 单元 / 第1、3单元 / 第 2 和 4 单元
    m = re.search(r"第\s*([\d\s、,，和及]+)\s*个?\s*单元", t)
    if m:
        nums = [int(x) for x in re.findall(r"\d+", m.group(1))]
        if nums:
            return {"mode": "only", "units": nums}

    # unit 3
    m = re.search(r"unit\s*(\d+)", t, re.I)
    if m:
        return {"mode": "only", "units": [int(m.group(1))]}

    return {"mode": "all"}


def wants_assess_only(text: str) -> bool:
    """「只刷考核」「只要考核章节」这类说法。"""
    t = text or ""
    if not re.search(r"考核", t):
        return False
    return bool(re.search(r"只|仅|光|单刷|就刷|刷考核|考核章节|考核内容", t))


def parse_fallback(message: str) -> dict:
    """没有 LLM 时的规则解析，覆盖常见说法。"""
    msg = (message or "").strip()
    text = msg.replace("，", ",").replace("：", ":")

    # 账号：11 位手机号优先，其次 6 位以上纯数字
    username = None
    m = re.search(r"\b1[3-9]\d{9}\b", text)
    if m:
        username = m.group(0)
    else:
        m = re.search(r"(?<!\d)(\d{6,20})(?!\d)", text)
        if m:
            username = m.group(1)

    # 密码：优先取引号里的内容（允许空格和特殊字符）
    password = None
    m = re.search(r"""密码(?:是|为|:|：)?\s*["'\u201c\u201d\u2018\u2019]([^"'\u201c\u201d\u2018\u2019]{1,64})["'\u201c\u201d\u2018\u2019]""", text)
    if m:
        password = m.group(1).strip()

    # 其次取关键词后面那段（不含空格）
    if not password:
        m = re.search(r"密码(?:是|为|:|：)?\s*([A-Za-z0-9!@#$%^&*._\-+]{4,32})", text)
        if m:
            password = m.group(1)

    # 没有「密码」字样时，看手机号后面是不是直接跟着密码
    if not password:
        # 粘在一起：13800138000abc123
        m = re.search(r"(1[3-9]\d{9})([A-Za-z0-9!@#$%^&*._\-+]{4,32})", text)
        if m and re.search(r"[A-Za-z]", m.group(2)):
            username = username or m.group(1)
            password = m.group(2)
        else:
            # 空格/逗号隔开：13800138000 abc123（要求含字母，避免把「1200分钟」当密码）
            m = re.search(r"1[3-9]\d{9}[\s,]+([A-Za-z0-9!@#$%^&*._\-+]{4,32})", text)
            if m and re.search(r"[A-Za-z]", m.group(1)):
                password = m.group(1)

    # 正确率
    accuracy = None
    m = re.search(r"(?:正确率|准确率)\s*(\d{1,3})", text) or re.search(r"(\d{1,3})\s*分", text)
    if m:
        v = int(m.group(1))
        if 0 <= v <= 100:
            accuracy = v

    # 时长（分钟 / 小时 / h 都认，统一换算成分钟）
    duration = extract_duration_minutes(text)

    # 模式
    mode = None
    if re.search(r"时长|挂机|刷时间|挂时长", text):
        mode = "time"
    if re.search(r"作业|正确率|分数|做题", text):
        mode = "homework"
    if mode is None and duration:
        mode = "time"      # 只说了「刷 800 分钟」，没提作业，就按刷时长

    # 正确率和时长都说了 → 两件都要做完
    if accuracy is not None and duration:
        mode = "both"

    # 所有账号一起刷
    all_accounts = bool(re.search(r"所有账号|全部账号|每个账号|各个账号|所有号|全部号|都刷一遍", text))

    # 时长口径：每单元 / 每本 / 总共
    scope = "total"
    if re.search(r"每(个)?单元|单元各|按单元", text):
        scope = "per_unit"
    elif re.search(r"每(本|门|科|个课)|各(本|门|科)", text):
        scope = "per_course"

    # 课程名
    course_hints = _extract_courses(text, username, password)

    # 单元范围 / 只刷考核
    unit_scope = parse_unit_scope(text)
    assess_only = wants_assess_only(text)

    # 动作
    if re.search(r"停止|停下|别刷了", text):
        action = "stop"
    elif re.search(r"有(?:哪些|什么)账号|账号列表|列出账号", text):
        action = "list"
    elif re.search(r"暂停|停一下|先停停|挂起|缓一缓", text):
        action = "pause"
    elif re.search(r"恢复|继续跑|接着跑|重新开始跑|放行", text):
        action = "resume"
    elif re.search(r"进度|状态|跑完|完成了?没|哪些在跑|在跑|失败|怎么样了|跑到哪", text):
        action = "status"
    elif username and re.search(r"改昵称|昵称改|改名|换个昵称", text):
        action = "nickname"
    elif username and re.search(r"测登录|测试登录|试登录|能不能登录|登录一下|登得上", text):
        action = "login_test"
    elif username and re.search(r"有哪些课|什么课|哪些课程|课程列表|有什么课程|课程有哪些", text):
        action = "courses"
    elif username and password:
        action = "add_and_run" if (mode or course_hints) else "add_only"
    elif username:
        action = "run"
    else:
        action = "unknown"

    # 寒暄、确认、纯回应：单独回一句，别甩帮助文本
    if action == "unknown" and text.strip() and re.fullmatch(
            r"[\s好嗯哦噢okOKok的收到明白知道了解谢谢谢了行可以继续然后呢？?！!。.]*", text or ""):
        action = "chat"

    # 这两个动作不需要课本名，清掉误提取的片段
    if action in ("login_test", "courses", "nickname"):
        course_hints = []

    # 删除账号优先级最高，否则「删除 138xxx」会被当成课本名
    if re.search(r"删除|删掉|移除|去掉", text) and username:
        action = "delete"
        course_hints = []

    # 所有账号 + 说了课本 = 一次批量 run
    if all_accounts and action == "unknown" and (course_hints or mode):
        action = "run"

    return _normalize({
        "action": action,
        "username": username,
        "password": password,
        "course_hints": course_hints,
        "mode": mode,
        "accuracy": accuracy,
        "duration_minutes": duration,
        "duration_scope": scope,
        "all_accounts": all_accounts,
        "unit_scope": unit_scope,
        "assess_only": assess_only,
        "reply": "",
    })


def _normalize(plan: dict) -> dict:
    """把模型/规则的输出收敛到统一类型，防止脏值把执行层搞崩。"""
    if not isinstance(plan, dict):
        plan = {}

    def _int(v, lo, hi):
        try:
            n = int(v)
            return n if lo <= n <= hi else None
        except (TypeError, ValueError):
            return None

    action = str(plan.get("action") or "unknown").strip()
    if action not in ("add_and_run", "add_only", "run", "stop", "pause", "resume", "delete", "list", "status", "login_test", "courses", "nickname", "chat", "unknown"):
        action = "unknown"

    mode = plan.get("mode")
    mode = mode if mode in ("homework", "time", "both") else None

    scope = plan.get("unit_scope")
    if not isinstance(scope, dict) or scope.get("mode") not in ("all", "only", "range", "first"):
        scope = {"mode": "all"}

    _u, _p = split_user_pass(plan.get("username"), plan.get("password"))

    return {
        "action": action,
        "username": (_u.strip() if _u else None),
        "password": (_p if _p else None),
        # 兼容两种写法：course_hints（数组）优先，退回 course_hint（字符串）
        "course_hints": split_hints(plan.get("course_hints") or plan.get("course_hint")),
        "all_accounts": bool(plan.get("all_accounts")),
        "unit_scope": scope,
        "assess_only": bool(plan.get("assess_only")),
        "mode": mode,
        "accuracy": _int(plan.get("accuracy"), 0, 100),
        "duration_minutes": _int(plan.get("duration_minutes"), 1, 100000),
        "duration_scope": (plan.get("duration_scope") if plan.get("duration_scope") in ("total", "per_course", "per_unit") else "total"),
        "reply": str(plan.get("reply") or "").strip(),
    }


def _grounded(hint: str, message: str) -> bool:
    """课本名必须在用户原话里能找到痕迹，否则视为模型编造。

    允许部分重合：用户说「视听说」，模型给「新视野大学英语视听说教程 3」也算对。
    """
    h = _norm_name(hint)
    m = _norm_name(message)
    if not h or not m:
        return True
    if h in m or m in h:
        return True
    for i in range(len(h) - 1):
        if h[i:i + 2] in m:
            return True
    return False


def _drop_hallucinated(plan: dict, message: str, image: Optional[str]) -> dict:
    """没有图片时，把原话里找不到的课本名剔掉。"""
    if image:
        return plan
    hints = plan.get("course_hints") or []
    if not hints:
        return plan
    kept = [h for h in hints if _grounded(h, message)]
    if len(kept) != len(hints):
        plan["course_hints"] = kept
        plan["_dropped"] = [h for h in hints if h not in kept]
    return plan

def parse(message: str, history: Optional[List[dict]] = None, image: Optional[str] = None, context: Optional[str] = None) -> Tuple[dict, str]:
    """返回 (plan, 解析器名)。LLM 挂了自动退回规则解析。

    带图时必须走 LLM——规则解析读不了图。
    """
    if llm_available():
        try:
            return _drop_hallucinated(parse_with_llm(message, history, image, context), message, image), "llm"
        except Exception as exc:
            # 别静默吞掉，出问题要能在服务日志里看到
            print(f"[assistant] LLM 解析失败，退回规则：{type(exc).__name__}: {exc}", flush=True)
    plan = parse_fallback(message)
    if image and not plan["course_hints"]:
        plan["action"] = "unknown"
        plan["reply"] = "看图需要大模型，现在没连上，请直接把课本名打出来"
    return _drop_hallucinated(plan, message, image), "rule"


# --------------------------------------------------------------------------- #
# 课程匹配
# --------------------------------------------------------------------------- #

def _norm_name(s: str) -> str:
    s = _digitize(s or "").replace("册", "版")   # 「第三册」和「第三版」当同一回事
    return re.sub(r"[\s（）()《》【】\[\]·、,，。.\-_/|:：;；\"'“”‘’]", "", s).lower()


def rank_courses(courses: List[dict], hint: Optional[str]) -> List[tuple]:
    """按相似度给课程排序，返回 [(course, score), ...]。"""
    if not courses or not hint:
        return []
    h = _norm_name(hint)
    if not h:
        return []

    scored = []
    for c in courses:
        name = c.get("name") or c.get("cname") or c.get("title") or ""
        n = _norm_name(name)
        if not n:
            continue
        score = difflib.SequenceMatcher(None, h, n).ratio()
        if h in n or n in h:      # 包含关系更可信
            score += 0.35
        if re.search(r"\d", h) and re.search(r"\d", n):
            if set(re.findall(r"\d", h)) & set(re.findall(r"\d", n)):
                score += 0.1
            # 数字落在名字末尾（「…教程2」「…册3」）比「第2版」里的数字更可信
            if h[-1].isdigit() and n.endswith(h[-1]):
                score += 0.25
        scored.append((c, score))

    scored.sort(key=lambda x: x[1], reverse=True)
    return scored


def match_course(courses: List[dict], hint: Optional[str]) -> Optional[dict]:
    """按名字模糊匹配课程。匹配不到返回 None，让上层去问用户。"""
    if not courses:
        return None
    if not hint:
        return courses[0] if len(courses) == 1 else None
    ranked = rank_courses(courses, hint)
    if not ranked:
        return None
    best, best_score = ranked[0]
    return best if best_score >= 0.4 else None


# --------------------------------------------------------------------------- #
# 时长预算
# --------------------------------------------------------------------------- #

def plan_time_budget(duration_minutes: int, course_count: int) -> Dict[str, object]:
    """把总时长摊到每节课，并压到平台 1800 秒上限内。"""
    if course_count <= 0:
        return {"per_course": 0, "effective_minutes": 0, "capped": False, "requested": duration_minutes}

    per = int(duration_minutes * 60 / course_count)
    capped = per > MAX_SECONDS_PER_COURSE
    per = min(per, MAX_SECONDS_PER_COURSE)
    return {
        "per_course": per,
        "effective_minutes": round(per * course_count / 60),
        "capped": capped,
        "requested": duration_minutes,
    }
