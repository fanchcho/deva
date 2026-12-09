"""Desktop-compatible five-field cron and wall-clock scheduling."""
from datetime import datetime, timedelta, timezone
import re
from zoneinfo import ZoneInfo


def parse_cron(expression):
    fields = expression.split()
    if len(fields) != 5:
        raise ValueError("cron requires five fields")
    sets = []
    for field, (minimum, maximum) in zip(fields, ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))):
        allowed = set()
        for part in field.split(","):
            match = re.fullmatch(r"(\*|[0-9]+|[0-9]+-[0-9]+)(?:/([0-9]+))?", part)
            if not match:
                raise ValueError("invalid cron field")
            span, stride = match.groups()
            step = int(stride) if stride else 1
            if span == "*":
                lo, hi = minimum, maximum
            elif "-" in span:
                lo, hi = map(int, span.split("-"))
            else:
                lo, hi = int(span), maximum if stride else int(span)
            if step < 1 or lo < minimum or hi > maximum or lo > hi:
                raise ValueError("cron field outside range")
            allowed.update(range(lo, hi + 1, step))
        sets.append(allowed)
    sets[4] = {v % 7 for v in sets[4]}
    return sets, fields[2] == "*", fields[4] == "*"


def next_run(schedule, after):
    zone = ZoneInfo(schedule["tz"])
    if schedule["kind"] == "once":
        match = re.fullmatch(r"([0-9]{4})-([0-9]{2})-([0-9]{2})[T ]([0-9]{2}):([0-9]{2})(?::[0-9]{2})?",
                             schedule["at"].strip())
        if not match:
            raise ValueError("invalid once wall-clock time")
        y, month, day, hour, minute = map(int, match.groups())
        if not 1 <= month <= 12 or not 1 <= day <= 31 or hour > 23 or minute > 59:
            raise ValueError("invalid once wall-clock time")
        # Mirror Date.UTC normalization and the desktop's two-offset correction.
        wall = datetime(y + 1900 if y < 100 else y, month, 1, hour, minute, tzinfo=timezone.utc) + timedelta(days=day-1)
        first = wall.astimezone(zone).utcoffset()
        guess = wall - first
        second = guess.astimezone(zone).utcoffset()
        if first != second:
            guess = wall - second
        timestamp = int(guess.timestamp() * 1000)
        return timestamp if timestamp > after else None
    if schedule["kind"] != "recurring":
        raise ValueError("unknown schedule kind")
    (minutes, hours, days, months, weekdays), dom_star, dow_star = parse_cron(schedule["cron"])
    cursor = (int(after) // 60000 + 1) * 60000
    limit = cursor + (366 * 8 + 10) * 24 * 60 * 60000
    previous_day, previous_minute = None, -1
    while cursor < limit:
        wall = datetime.fromtimestamp(cursor / 1000, zone)
        day_match, dow_match = wall.day in days, (wall.weekday() + 1) % 7 in weekdays
        match = (True if dom_star and dow_star else dow_match if dom_star else
                 day_match if dow_star else day_match or dow_match)
        minute_of_day = wall.hour * 60 + wall.minute
        if wall.month not in months or not match:
            cursor += (1440 - minute_of_day) * 60000
            previous_day, previous_minute = None, -1
            continue
        if wall.hour in hours and wall.minute in minutes:
            return cursor
        if wall.date() == previous_day and minute_of_day > previous_minute + 1:
            if any(n // 60 in hours and n % 60 in minutes for n in range(previous_minute + 1, minute_of_day)):
                return cursor
        previous_day, previous_minute = wall.date(), minute_of_day
        cursor += 60000
    return None
