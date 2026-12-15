"""Occasional web discoveries from public topics, with optional private context."""

import asyncio
import hashlib
import re
import secrets
import time
import unicodedata
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from .chat_history import selected_chat
from .chat_interests import EXTRA_TOPICS
from .discovery_search import search, search_status, valid_topic
from .discovery_writer import compose
from .interest_memory import InterestMemory
from .private_message import direct_text
from .settings import discover_span, minute_of_day
from .suggestions import private_persona
from .triage import model_safe

_DAY = 86400
# Never extract an open-ended search query from private text. Only a known
# public label or an explicitly configured topic can leave the server.
_INTERESTS = {
    "AstrBot 插件": ("astrbot",),
    "开源 AI 工具": ("大模型", "开源模型", "ai 助手", "ai 工具", "智能体", "llm"),
    "Python 编程": ("python", "fastapi", "pytest"),
    "开源软件": ("开源软件", "github", "开源项目"),
    "智能家居": ("智能家居", "home assistant", "智能灯"),
    "数码摄影": ("摄影", "镜头", "拍照", "相机"),
    "天文观测": ("天文", "星空", "流星雨", "望远镜"),
    "城市骑行": ("骑行", "公路车", "自行车"),
    "户外徒步": ("徒步", "登山", "露营"),
    "旅行攻略": ("旅行", "旅游", "自由行"),
    "咖啡冲煮": ("咖啡", "手冲", "意式浓缩"),
    "烘焙食谱": ("烘焙", "做面包", "烤蛋糕"),
    "家常菜食谱": ("做饭", "菜谱", "家常菜"),
    "音乐新作": ("听歌", "乐队", "音乐", "专辑"),
    "吉他演奏": ("吉他", "指弹"),
    "电影推荐": ("电影", "影评", "导演"),
    "动漫新作": ("动漫", "番剧", "新番"),
    "独立游戏": ("独立游戏", "steam", "游戏设计"),
    "科幻小说": ("科幻", "太空歌剧"),
    "插画设计": ("插画", "画画", "绘画"),
    "产品设计": ("交互设计", "产品设计", "界面设计", "figma"),
    "园艺种植": ("园艺", "养花", "多肉植物"),
    "猫咪趣闻": ("猫咪", "养猫", "小猫"),
    "狗狗趣闻": ("狗狗", "养狗", "小狗"),
}
_IGNORE = re.compile(
    r"不喜欢|不感兴趣|没兴趣|讨厌|别推|不要推|不想看|不想聊|https?://|@|\b(?:dislike|hate)\b",
    re.IGNORECASE,
)


def _token(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _normalized(value):
    return unicodedata.normalize("NFKC", value).casefold().strip()


def _mentions(text, word):
    if word.isascii():
        return re.search(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])", text) is not None
    return word in text


def _matches(text, configured):
    if len(text) > 1200 or text.startswith(("/", "自动同步规则 ", "同步确认 ", "发到设备 ")):
        return []
    text = _normalized(text)
    if not model_safe(text) or _IGNORE.search(text):
        return []
    found = [t for t in configured if _mentions(text, _normalized(t))]
    found.extend(
        label for label, words in _INTERESTS.items() if any(_mentions(text, w) for w in words)
    )
    return found[:3]


def _period(now, start, end):
    """Return the local start date, offset and width of a half-open sharing window."""
    begin = minute_of_day(start)
    width = discover_span(start, end)
    minute = now.hour * 60 + now.minute
    offset = (minute - begin) % 1440
    if offset >= width:
        return None
    day = now.date() - timedelta(days=int(minute < begin))
    return day.isoformat(), offset, width


def _draw(offset, width, count):
    # Sample without replacement. On late startup only draw from minutes that
    # haven't passed, never replay a backlog of missed recommendations.
    n = min(count, width - offset)
    return sorted(secrets.SystemRandom().sample(range(offset, width), n))


def _article_keys(item):
    url = urlsplit(item["url"])
    page = url.netloc.casefold() + url.path.rstrip("/") + "?" + url.query
    headline = re.sub(r"[\W_]+", "", _normalized(item["title"]))
    return ["article:" + _token(page), "headline:" + _token(headline)]


class Discovery:
    """Reserve each drawn minute before search and run independently of urgent reminders."""

    def __init__(self, engine):
        self.engine = engine
        self.sync = engine.sync
        self.memory = InterestMemory(self)
        self.reset()

    def reset(self):
        self.status = ""
        self.busy = False
        self._last_chat = 0
        self.memory.reset()

    @property
    def enabled(self):
        return self.engine._enabled("discovery")

    @property
    def provider(self):
        return search_status(self.sync.star.context, self.sync.umo)

    def _topics(self):
        return [t.strip() for t in self.engine._setting("topics") if valid_topic(t)]

    def catalog(self):
        public = {}
        for topic in [*self._topics(), *_INTERESTS, *EXTRA_TOPICS]:
            public.setdefault(_normalized(topic), topic)
        return list(public.values())

    def prune(self, state):
        if "discovery" not in state:
            return False
        data = state["discovery"]
        before = len(data.get("matches", {}))
        if not self.enabled or self.engine._setting("discover_chat") is not True:
            data.pop("matches", None)
        elif data.get("matches"):
            cutoff = time.time() - 7 * _DAY
            data["matches"] = {k: t for k, t in data["matches"].items() if t > cutoff}
        return self.memory.prune(data) or len(data.get("matches", {})) != before

    async def observe(self, event):
        """Match owner-authored plain text only. Never inspect injected chat context."""
        if not self.enabled or not self.sync.owner_request(event):
            return
        self._last_chat = time.time()
        self.memory.observe()
        if self.engine._setting("discover_chat") is not True:
            return
        binding = self.sync.binding
        topics = _matches(direct_text(event), self._topics())
        if not topics:
            return
        async with self.engine._lock:
            state = await self.engine._read()
            if (
                not self.enabled
                or binding != self.sync.binding
                or self.engine._setting("discover_chat") is not True
            ):
                return
            self.prune(state)
            matches = state.setdefault("discovery", {}).setdefault("matches", {})
            for topic in topics:
                matches[_token(binding + _normalized(topic))] = self._last_chat
            await self.engine._write(state)

    def _choose(self, data, now, interests=()):
        manual = self._topics()
        pool = {_normalized(t): t for t in manual}
        recent = {}
        binding = self.sync.binding
        if self.engine._setting("discover_chat") is True:
            for topic in [*manual, *_INTERESTS]:
                normalized = _normalized(topic)
                stamp = data.get("matches", {}).get(_token(binding + normalized), 0)
                if 0 <= now.timestamp() - stamp < 7 * _DAY:
                    recent[normalized] = topic
        pool.update(recent)
        weights = {}
        for item in interests:
            name = _normalized(item["topic"])
            if item["level"] == "avoid":
                pool.pop(name, None)
                continue
            pool[name] = item["topic"]
            weight = 4 if item["level"] == "focus" else 2
            if now.timestamp() - item["at"] < 7 * _DAY:
                weight *= 2
            weights[name] = weight
        if not pool:
            return None
        if len(pool) > 1:
            pool = {k: v for k, v in pool.items() if _token(binding + k) != data.get("last_topic")}
        # Favor topics seen recently while leaving room for a different interest.
        choices = sorted(pool) + sorted(recent.keys() & pool.keys())
        for name in sorted(pool):
            choices.extend([name] * weights.get(name, 0))
        return pool[secrets.choice(choices)]

    def _period(self, now):
        return _period(
            now, self.engine._setting("discover_start"), self.engine._setting("discover_end")
        )

    def _spec(self):
        return [
            self.engine._setting("discover_" + field) for field in ("start", "end", "count")
        ] + [self.engine._setting("timezone")]

    async def _claim(self, now, binding, period, spec):
        day, offset, width = period
        # A wall-clock minute identifies a slot even when daylight saving time
        # repeats an hour. Reserve it under the same lock as delivery receipts.
        stamp = now.strftime("%Y-%m-%d %H:%M")
        async with self.engine._lock:
            state = await self.engine._read()
            if (
                self.memory.clearing
                or not self.enabled
                or binding != self.sync.binding
                or spec != self._spec()
            ):
                return
            data = state.setdefault("discovery", {})
            plan = data.get("plan", {})
            changed = plan.get("day") != day or plan.get("spec") != spec
            if changed:
                used = plan.get("used", 0) if plan.get("day") == day else 0
                first = offset + int(data.get("last_slot") == stamp)
                picks = _draw(first, width, max(0, spec[2] - used))
                plan = data["plan"] = {"day": day, "spec": spec, "minutes": picks, "used": used}
                self.status = "已抽取随机分享时间" if picks else "本时段抽奖已结束"
            if offset not in plan["minutes"]:
                if changed:
                    await self.engine._write(state)
                return
            plan["minutes"].remove(offset)
            plan["used"] += 1
            data["last_slot"] = stamp
            worker = self.engine._workers.get("discovery")
            use_history = self.memory.enabled
            topic = None if use_history else self._choose(data, now)
            ready, label = self.provider
            if (worker and not worker.done()) or not self.quiet(state, now.timestamp()):
                self.status = "刚有活动，这次先不打扰"
            elif not topic and not use_history:
                self.status = "等待感兴趣的话题"
            elif not ready:
                self.status = label
            elif not use_history:
                data["last_topic"] = _token(binding + _normalized(topic))
            await self.engine._write(state)
            if (
                self.memory.clearing
                or (not topic and not use_history)
                or not ready
                or not self.enabled
                or self.sync.binding != binding
                or (worker and not worker.done())
                or not self.quiet(state, now.timestamp())
            ):
                return
            self.engine._workers["discovery"] = asyncio.create_task(
                self._publish(now, day, topic, binding, state["seen"], use_history),
                name="proactive-discovery",
            )

    def quiet(self, state, clock):
        return (
            not self.busy
            and not state["sending"]
            and not any(not item.get("hold") for item in state["queue"])
            and clock - self._last_chat >= 1200
            and clock - state.get("last_reminder", 0) >= 3600
        )

    async def schedule(self, now, state):
        if not self.enabled:
            return
        period = self._period(now)
        if period is None:
            self.status = "等待分享时段"
            return
        day, offset, _ = period
        spec = self._spec()
        plan = state.get("discovery", {}).get("plan", {})
        if plan.get("day") == day and plan.get("spec") == spec and offset not in plan["minutes"]:
            if not self.status:
                self.status = (
                    "等待抽中的时刻"
                    if any(t > offset for t in plan["minutes"])
                    else "本时段抽奖已结束"
                )
            return
        await self._claim(now, self.sync.binding, period, spec)

    async def _publish(self, now, day, topic, binding, seen, use_history):
        try:
            async with asyncio.timeout(50 if use_history else 35):
                await self._run(now, day, topic, binding, seen, use_history)
        except Exception:  # noqa: BLE001 - no queries, keys or search results in logs
            self.status = "本次分享未完成，留到下次再看"

    async def _run(self, now, day, topic, binding, seen, use_history):
        engine = self.engine
        started = time.monotonic()

        def current():
            return (
                self.enabled
                and self.sync.binding == binding
                and (not use_history or engine._setting("chat_history") is True)
            )

        if not current():
            return
        context, umo = self.sync.star.context, self.sync.umo
        cid, angle = None, "general"
        if use_history:
            # A draw can collect newly expressed interests or refusals before the
            # next timer. Already summarized messages never trigger a second call.
            self.status = "正在选择话题"
            summary = await self.memory.refresh(now, sharing=True)
            if not summary:
                if self.status == "正在选择话题":
                    self.status = "这次没有合适的话题"
                return
            cid, interests = summary
            async with engine._lock:
                state = await engine._read()
                if not current() or not self.quiet(state, time.time()):
                    return
                data = state["discovery"]
                topic = self._choose(data, now, interests)
                if not topic:
                    self.status = "等待感兴趣的话题"
                    return
                angle = next((r["angle"] for r in interests if r["topic"] == topic), "general")
                data["last_topic"] = _token(binding + _normalized(topic))
                await engine._write(state)
            if not current() or not self.provider[0] or await selected_chat(self.sync) != cid:
                return
        self.status = "正在找有趣的内容"
        rows = await search(context, umo, topic)
        results = [r for r in rows if not any(k in seen for k in _article_keys(r))]
        if not results or not current():
            self.status = "这次没有新的合适内容"
            return
        persona = await private_persona(context, umo, engine._setting("persona") is True)
        if not current():
            return
        choice = await compose(
            context,
            umo,
            engine._setting("provider_id"),
            engine._setting("prompt"),
            topic,
            results,
            now,
            persona=persona,
            angle=angle,
        )
        if not choice:
            self.status = "这次没有值得分享的内容"
            return
        item = results[choice["index"]]
        message = choice["message"]

        def can_send():
            finished = datetime.fromtimestamp(
                now.timestamp() + time.monotonic() - started, now.tzinfo
            )
            period = self._period(finished)
            return (
                current()
                and self.provider[0]
                and period is not None
                and period[0] == day
                and not self.busy
                and finished.timestamp() - self._last_chat >= 1200
            )

        if (cid and await selected_chat(self.sync) != cid) or not can_send():
            self.status = "分享时间或权限已变化，本次跳过"
            return
        keys = ["share:" + now.strftime("%Y-%m-%d %H:%M"), *_article_keys(item)]
        sent = await engine._deliver(
            "discovery", binding, keys, message + "\n" + item["url"], guard=can_send
        )
        if sent:
            self.status = "已分享一条"
            engine.suggestions.shared(message)
        else:
            self.status = "本次未确认分享"
