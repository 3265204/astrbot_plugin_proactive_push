"""Infer short, repeated activity sequences in memory. Never retain a user profile."""

from datetime import datetime

# Fixed labels keep names, subjects, chat messages and document titles local.
# Unrecognized messages cannot establish a routine just by coming from the same app.
_TOPICS = (
    ("评审", ("评审", "审稿", "审阅", "code review")),
    ("会议纪要", ("会议纪要", "会议记录", "meeting notes")),
    ("会议", ("开会", "会议", "周会", "例会", "晨会", "meeting")),
    ("文档", ("文档", "知识库", "说明书", "documentation")),
    ("代码", ("代码", "编程", "调试", "构建", "pull request")),
    ("报告", ("周报", "日报", "报告", "汇报")),
    ("学习", ("学习", "课程", "上课", "复习", "作业", "图书馆")),
    ("出行", ("打车", "叫车", "高铁", "航班", "登机", "出发", "地铁")),
    ("运动", ("健身", "跑步", "锻炼", "运动")),
    ("用餐", ("早餐", "午餐", "晚餐", "吃饭", "外卖")),
)
_NAMES = {
    "messages": "手动记录",
    "notifications": "通知",
    "wechat": "微信",
    "qq": "QQ",
    "chat": "聊天",
}


def _activity(item):
    source, text = item["source"], item["text"]
    host = ""
    if source == "browser":
        host, sep, text = text.partition("\n")
        if not sep or not host or len(host) > 80:
            return None
    text = text.casefold()
    topic = next((name for name, words in _TOPICS if any(w in text for w in words)), "")
    if host or topic:
        return source, host, topic
    return None


def _describe(activity):
    source, host, topic = activity
    if host:
        return "浏览 " + host + (f"（{topic}）" if topic else "")
    return _NAMES[source] + "提到" + topic


def repeated_followups(recent, earlier, zone):
    """Find the next distinct activity on at least two prior local dates, newest first."""
    cues = {cue for item in recent if (cue := _activity(item))}
    if not cues:
        return []
    days, latest = {}, {}
    following = None
    # The input is newest first, so the previous iteration holds the next activity.
    for stamp, item in earlier:
        activity = _activity(item)
        if not activity:
            continue
        if activity in cues and following:
            target, next_stamp, next_time = following
            day = datetime.fromtimestamp(stamp, zone).date()
            if (
                target not in cues
                and 0 < next_stamp - stamp <= 1800
                and day == datetime.fromtimestamp(next_stamp, zone).date()
                and not (activity[1] and activity[1] == target[1])
            ):
                key = activity, target
                days.setdefault(key, set()).add(day)
                latest.setdefault(key, (next_stamp, next_time))
        following = activity, stamp, item["time"]

    result = []
    for key in sorted(days, key=lambda k: (len(days[k]), latest[k][0]), reverse=True):
        if len(days[key]) < 2 or len(result) == 3:
            break
        cue, target = key
        result.append(
            {
                "source": target[0],
                "time": latest[key][1],
                "text": f"{_describe(cue)}后，接着{_describe(target)}",
                "days": len(days[key]),
            }
        )
    return result
