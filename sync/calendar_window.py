"""Resolve a local calendar interval, with strict validation for model-supplied dates."""

import re
import unicodedata
from datetime import date, datetime, time, timedelta

_DAY = timedelta(days=1)
_ERROR = "请指定一个有效日期或连续 1 到 7 天的范围。"
_RELATIVE = {
    -3: "大前天",
    -2: "前天",
    -1: "昨天 昨日 昨晚 昨早 yesterday",
    0: "今天 今日 今晚 今早 今晨 today",
    1: "明天 明日 明晚 明早 明晨 tomorrow",
    2: "后天",
    3: "大后天",
}
_OFFSET = {word: n for n, words in _RELATIVE.items() for word in words.split()}
_NUMBERS = dict(zip("一二三四五六七", range(1, 8))) | {"两": 2, "日": 7, "天": 7}
_NUMBERS.update({str(i): i for i in range(1, 8)})

# Keep unsupported date-like expressions in the same scan. An incomplete date
# or a second, unsupported endpoint must never turn into today's query.
_TOKEN = re.compile(
    rf"""
    (?P<iso>     (?<!\d)\d{{4}}-\d{{1,2}}-\d{{1,2}}(?!\d))
  | (?P<month>   (?<!\d)(?:\d{{4}}\s*年\s*)?\d{{1,2}}\s*月\s*\d{{1,2}}\s*[日号])
  | (?P<future>  (?:未来|接下来|今后)\s*(?:[1-7一二两三四五六七]\s*[天日]|[1一]\s*周))
  | (?P<week>    [本这上下]?周(?:[一二三四五六天末1-7]|日(?![历程]))|[本这上下]周(?![几八九十\d])
                |(?<![a-z])(?:next|this)\s+week(?![a-z]))
  | (?P<day>     {"|".join(w for w in _OFFSET if not w.isascii())}
                |(?<![a-z])(?:today|tomorrow|yesterday)(?![a-z]))
  | (?P<invalid> (?<![\d:])\d{{1,6}}\s*[-/.]\s*\d{{1,6}}(?!\d|\s*[:点时])
                |[零一二两三四五六七八九十几\d]{{1,8}}\s*(?:个?[年月周]|天|日(?!程)|号|小时)
                |[本这上下每]个?[月季周]|[今明去前后]年|半个?[年月]|每天|[上下]{{2}}周|周[几八九十\d]
                |月[底末初]|[上中下]旬|今明两?天|明后两?天|[这近]几天|未来
                |(?<![a-z])(?:next|last|this)\s+(?:week|month|year|weekend|[a-z]+day)(?![a-z]))
    """,
    re.VERBOSE,
)
_JOIN = re.compile(r"\s*(?:早上|晚上|[上中下]午)?\s*(?:到|至|~|—|-|to)\s*")


def _dates(token: re.Match, today: date, anchor: date) -> tuple[date, date]:
    """Return inclusive endpoints. Bare weekdays and month-days use the next occurrence."""
    word = token.group()
    if token.lastgroup == "day":
        day = today + _OFFSET[word] * _DAY
    elif token.lastgroup == "iso":
        day = date(*map(int, word.split("-")))
    elif token.lastgroup == "month":
        *year, month, number = map(int, re.findall(r"\d+", word))
        y = year[0] if year else anchor.year + ((month, number) < (anchor.month, anchor.day))
        day = date(y, month, number)
    elif token.lastgroup == "future":
        count = re.sub(r"\s", "", word)[-2]
        n = 7 if word.endswith("周") else _NUMBERS[count]
        return today, today + (n - 1) * _DAY
    elif token.lastgroup == "week":
        week = {"上": -1, "下": 1}.get(word[0], int(word.startswith("next")))
        monday = today + (week * 7 - today.weekday()) * _DAY
        if word.endswith(("周", "week")):
            return monday, monday + 6 * _DAY
        if word.endswith("末"):
            return monday + 5 * _DAY, monday + 6 * _DAY
        weekday = _NUMBERS[word[-1]] - 1
        day = monday + weekday * _DAY
        if word.startswith("周"):
            day = anchor + ((weekday - anchor.weekday()) % 7) * _DAY
    else:
        raise ValueError(_ERROR)
    return day, day


def window(text: str, now: datetime, *, explicit=False) -> tuple[datetime, datetime]:
    """Return a half-open interval in now's timezone, capped at seven civil days."""
    if not isinstance(text, str) or not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError(_ERROR)
    text = (
        unicodedata.normalize("NFKC", text).casefold().replace("星期", "周").replace("礼拜", "周")
    )
    text = re.sub(r"([上下这])个周", r"\1周", text)
    tokens = list(_TOKEN.finditer(text))
    today = now.date()
    try:
        if not tokens:
            if explicit and text.strip():
                raise ValueError(_ERROR)
            return now, datetime.combine(today + _DAY, time.min, now.tzinfo)
        first, last = tokens[0], tokens[-1]
        if explicit and (text[: first.start()].strip() or text[last.end() :].strip()):
            raise ValueError(_ERROR)
        suffix = text[last.end() :].lstrip()
        if len(tokens) > 2 or re.match(r"到|至|[~—-]|及?[以之][前后]|起", suffix):
            raise ValueError(_ERROR)
        if last.lastgroup == "week" and re.match(r"[和或、,]\s*[一二三四五六日天]", suffix):
            raise ValueError(_ERROR)
        start, end = _dates(first, today, today)
        if len(tokens) == 2:
            if not _JOIN.fullmatch(text[first.end() : last.start()]):
                raise ValueError(_ERROR)
            other, stop = _dates(last, today, start)
            if start != end or other != stop:
                raise ValueError(_ERROR)
            end = stop
        elif re.search(r"(?:从|到|至|[~—-])\s*$", text[: first.start()]):
            raise ValueError(_ERROR)
        if not 0 <= (end - start).days < 7:
            raise ValueError(_ERROR)
        return (
            datetime.combine(start, time.min, now.tzinfo),
            datetime.combine(end + _DAY, time.min, now.tzinfo),
        )
    except (ValueError, OverflowError):
        raise ValueError(_ERROR) from None
