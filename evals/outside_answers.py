"""The small translators: a story's plain fields into what each provider's address answers.

Each speaks the form the real client in `nora` reads, so that its own parser decides what Nora
is told: found, nothing there, or could not look.
"""

from __future__ import annotations

import hashlib
import html
import json
import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

from yarl import URL

from nora.domain.instagram_links import SHORTCODE_RE

Row = dict[str, Any]
Reply = Callable[[str, Any], Row]

DOWN: Row = {"outage": 503}
MODES = {"transit": "TRANSIT", "drive": "DRIVE", "walk": "WALK"}
_HKT = timezone(timedelta(hours=8))
#: How long Instagram shows a story when the entry does not say.
_STORY_LASTS = timedelta(hours=24)
_POSTS_A_PAGE = 12
#: Two points this near are one place, as the place search itself holds.
_SAME_PLACE_M = 150.0


@dataclass(frozen=True, slots=True)
class Ask:
    """One request, read: the service, what was asked in plain words, and how to answer."""
    service: str
    said: str
    reply: Reply = lambda state, answer: DOWN
    account: tuple[str, str] = ("", "")
    after: int = 0
    way: Any = ()


def _json(value: Any, status: int = 200) -> Row:
    return {"response": {"status": status, "json": value}}


def _body(body: bytes) -> dict[str, Any]:
    try:
        value = json.loads(body)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def read_request(method: str, url: URL, body: bytes) -> Ask:
    """Which service an address is, and what it is asked."""
    sent, host, path = _body(body), url.host or "", url.path
    if host in _SEARCHES and path == "/search":
        return Ask("web_search", str(sent.get("query", "")), _SEARCHES[host])
    if host in _PAGES and path in ("/contents", "/extract"):
        return Ask("web_page", str(next(iter(sent.get("urls") or []), "")), _PAGES[host])
    if path == "/v2/scrape":
        return Ask("web_page", str(sent.get("url", "")), _firecrawl_page)
    if host == "data.weather.gov.hk" and path.endswith("/weather.php"):
        return Ask("weather", url.query.get("dataType", ""))
    if host == "places.googleapis.com":
        return Ask("place", str(sent.get("textQuery", "")))
    if host == "routes.googleapis.com":
        return _route_ask(sent)
    if host == "instagram-bridge":
        return _instagram_ask(url)
    if host.endswith(".cdninstagram.com"):
        return Ask("instagram", str(url), account=("picture", path))
    if host == "api.giphy.com":
        return Ask("gif", url.query.get("q", path), lambda state, answer: (
            DOWN if state == "down" else _json({"data": []})))
    if path == "/read" and sent.get("platform") in ("x", "linkedin"):
        return Ask(sent["platform"], str(sent.get("target", "")), lambda state, answer: (
            DOWN if state == "down" else _json({"status": "nothing_found"})))
    return Ask("web_page", str(url), _open_page)


# --- What an entry may hold -----------------------------------------------------------------

def _fields(value: Any, label: str, required: dict[str, Any], optional: dict[str, Any]) -> None:
    if not isinstance(value, dict) or required.keys() - value.keys():
        raise ValueError(f"{label} must have {', '.join(required)}")
    if unknown := value.keys() - required.keys() - optional.keys():
        raise ValueError(f"{label} has unknown {', '.join(sorted(map(str, unknown)))}")
    for key, item in value.items():
        kind = (required | optional)[key]
        if not isinstance(item, kind) or (isinstance(item, bool) and kind is not bool):
            raise ValueError(f"{label}.{key} has the wrong form (put a clock time in quotes)")


def _list(value: Any, label: str) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a list")
    return value


def moment(value: Any, label: str) -> datetime:
    try:
        at = datetime.fromisoformat(value) if isinstance(value, str) else value
    except ValueError:
        at = None
    if not isinstance(at, datetime) or at.tzinfo is None:
        raise ValueError(f"{label} must be a time with its offset, like +08:00")
    return at


def told(answer: dict[str, Any]) -> str:
    """Plain fields as the words of a page: its summary, then a line for each other field."""
    def said(value: Any) -> str:
        return (", ".join(map(str, value)) or "none") if isinstance(value, list) else str(value)

    lines = [answer[key] for key in ("text", "summary") if key in answer]
    return "\n".join(lines + [f"{key.replace('_', ' ')}: {said(value)}"
                              for key, value in answer.items()
                              if key not in ("title", "url", "text", "summary")])


def _check_told(answer: Any) -> None:
    """Whatever fields the author likes, each a text, a number or a list of them."""
    if not isinstance(answer, dict) or not told(answer).strip() or any(
            not isinstance(key, str) for key in answer):
        raise ValueError("answer must be plain fields that say something")
    for key, value in answer.items():
        items = value if isinstance(value, list) else [value]
        if any(not isinstance(item, (str, int, float, date)) for item in items) or (
                key in ("title", "url", "text", "summary") and not isinstance(value, str)):
            raise ValueError(f"answer.{key} must be plain: a text, a number or a list of them")


_NUMBER = (int, float)
_DAY = {"weekday": str, "condition": str, "wind": str, "max_c": _NUMBER, "min_c": _NUMBER,
        "rain": str}


def _check_weather(answer: Any) -> None:
    _check_told({key: value for key, value in answer.items()
                 if key not in ("stations", "days")} if isinstance(answer, dict) else answer)
    known = {"temp_c": _NUMBER, "min_c": _NUMBER, "max_c": _NUMBER, "humidity": int,
             "warnings": list, "condition": str, "stations": dict, "days": list}
    _fields({key: value for key, value in answer.items() if key in known}, "answer", {}, known)
    stations = answer.get("stations", {})
    if any(not isinstance(name, str) or type(value) not in _NUMBER
           for name, value in stations.items()):
        raise ValueError("stations must map a station's name to its degrees")
    if not stations and "temp_c" not in answer and not {"min_c", "max_c"} <= answer.keys():
        raise ValueError("the weather needs temp_c, or min_c and max_c, or stations")
    for day in answer.get("days", ()):
        _fields(day, "a day", {"date": (str, date)}, _DAY)


def _check_place(answer: Any) -> None:
    _check_told(answer)
    known = {"address": str, "district": str, "rating": _NUMBER, "price": str, "open": bool,
             "hours": str, "lat": _NUMBER, "lng": _NUMBER}
    _fields({key: value for key, value in answer.items() if key in {"name", *known}},
            "answer", {"name": str}, known)
    if ("lat" in answer) != ("lng" in answer):
        raise ValueError("a place has both lat and lng or neither")


def _check_directions(answer: Any) -> None:
    _fields(answer, "answer", {"minutes": _NUMBER}, {"km": _NUMBER, "steps": list})
    for step in answer.get("steps", ()):
        _fields(step, "a step", {"line": str}, {
            "vehicle": str, "agency": str, "from": str, "depart": str, "to": str,
            "arrive": str, "towards": str, "stops": int})


def _check_instagram(answer: Any) -> None:
    _fields(answer, "answer", {}, {
        "handle": str, "name": str, "bio": str, "private": bool, "followers": int,
        "posts": list, "stories": list})
    # Nora's bridge says neither who may see a story nor what is in a post's picture: `audience`
    # and a post's `image_description` are the author's own, and she is not told them.
    shown = {"caption": str, "image_description": str, "audience": str, "kind": str}
    for item in answer.get("posts", ()):
        _fields(item, "a post", {"posted_at": (str, datetime)}, shown | {"code": str})
        moment(item["posted_at"], "a post's posted_at")
        if item.get("kind", "post") not in ("post", "reel") or not SHORTCODE_RE.fullmatch(
                item.get("code", "none")):
            raise ValueError("a post is of kind post or reel, and its code is as in its address")
    for item in answer.get("stories", ()):
        _fields(item, "a story", {"posted_at": (str, datetime)}, shown | {
            "until": (str, datetime)})
        if item.get("kind", "image") not in ("image", "video"):
            raise ValueError("a story is of kind image or video")
        if _ends(item) <= _at(item):
            raise ValueError("a story must end after it begins")


CHECKS: dict[str, Callable[[Any], None]] = {
    "web_search": _check_told, "web_page": _check_told, "exchange": _check_told,
    "weather": _check_weather, "place": _check_place, "route": _check_told,
    "directions": _check_directions, "instagram": _check_instagram,
}


# --- Web search and pages -------------------------------------------------------------------

def _hit(answer: Any) -> list[dict[str, str]]:
    """What a search finds of an entry: one page, whose address is invented if it has none."""
    if answer is None:
        return []
    text = told(answer)
    return [{"title": answer["title"], "text": text,
             "url": answer.get("url") or f"https://found.example/{_digest(text)}"}]


def _exa_search(state: str, answer: Any) -> Row:
    return DOWN if state == "down" else _json({"results": _hit(answer)})


def _tavily_search(state: str, answer: Any) -> Row:
    return DOWN if state == "down" else _json({"results": [
        {"title": hit["title"], "url": hit["url"], "content": hit["text"], "score": 1.0}
        for hit in _hit(answer)]})


def _page(answer: Any) -> str:
    return "\n".join(filter(None, (answer.get("title"), told(answer)))) if answer else ""


def _exa_page(state: str, answer: Any) -> Row:
    if state == "down":
        return DOWN
    if state == "nothing":
        return _json({"results": [], "statuses": [
            {"status": "error", "error": {"tag": "CRAWL_NOT_FOUND", "httpStatusCode": 404}}]})
    return _json({"results": [{"text": _page(answer)}], "statuses": [{"status": "success"}]})


def _tavily_page(state: str, answer: Any) -> Row:
    if state == "down":
        return DOWN
    return _json({"results": [{"raw_content": _page(answer)}] if answer else [],
                  "failed_results": [] if answer else [{"error": "not found"}]})


def _firecrawl_page(state: str, answer: Any) -> Row:
    if state == "down":
        return DOWN
    return _json({"success": True, "data": {
        "markdown": _page(answer), "metadata": {"statusCode": 200 if answer else 404}}})


def _open_page(state: str, answer: Any) -> Row:
    """The page itself, as a link's preview opens it."""
    if state != "ok":
        return DOWN if state == "down" else {"response": {"status": 404}}
    title, text = html.escape(answer.get("title", "")), html.escape(told(answer))
    return {"response": {
        "status": 200, "headers": {"Content-Type": "text/html; charset=utf-8"},
        "text": f"<html><head><title>{title}</title></head><body><p>{text}</p></body></html>"}}


_SEARCHES: dict[str, Reply] = {"api.exa.ai": _exa_search, "api.tavily.com": _tavily_search}
_PAGES: dict[str, Reply] = {"api.exa.ai": _exa_page, "api.tavily.com": _tavily_page}


# --- The Observatory ------------------------------------------------------------------------

def weather(feed: str, state: str, answer: Any, now: datetime) -> Row | None:
    """One feed of the Observatory; None for a feed that the entry says nothing about.

    Without a reading of its own the entry's day is read at the middle of its range.
    """
    if state == "down":
        return DOWN
    hour = now.astimezone(_HKT).replace(minute=0, second=0, microsecond=0).isoformat()
    if feed == "rhrread":
        stations = answer.get("stations") or {"Hong Kong Observatory": answer.get(
            "temp_c", (answer.get("min_c", 0) + answer.get("max_c", 0)) / 2)}
        humidity = [{"value": answer[key], "unit": "percent"} for key in answer
                    if key == "humidity"]
        return _json({
            "temperature": {"recordTime": hour, "data": [
                {"place": name, "value": value, "unit": "C"} for name, value in stations.items()]},
            "humidity": {"recordTime": hour, "data": humidity},
            "warningMessage": answer.get("warnings") or "", "updateTime": hour})
    if feed == "flw":
        rest = {key: value for key, value in answer.items() if key not in (
            "condition", "stations", "days", "humidity", "warnings", "temp_c")}
        return _json({"forecastDesc": answer.get("condition", ""), "outlook": told(rest),
                      "updateTime": hour})
    if feed == "fnd" and "days" in answer:
        return _json({"weatherForecast": [{
            "forecastDate": str(day["date"]).replace("-", ""), "week": day.get("weekday", ""),
            "forecastWeather": day.get("condition", ""), "forecastWind": day.get("wind", ""),
            "PSR": day.get("rain", ""),
            **{key: {"value": day[name], "unit": "C"} for key, name in (
                ("forecastMaxtemp", "max_c"), ("forecastMintemp", "min_c")) if name in day},
        } for day in answer["days"]], "updateTime": hour})
    return None


# --- Places and routes ----------------------------------------------------------------------

def _digest(text: str) -> int:
    return int.from_bytes(hashlib.sha256(text.casefold().encode()).digest()[:8])


def point_of(name: str) -> tuple[float, float]:
    """A stable point at sea for a place whose coordinates the story does not give."""
    made = _digest(name)
    return 20.0 + made % 10_000 / 10_000, 113.0 + made // 10_000 % 10_000 / 10_000


def near(one: tuple[float, float], other: tuple[float, float]) -> bool:
    north = (one[0] - other[0]) * 111_320.0
    east = (one[1] - other[1]) * 111_320.0 * math.cos(math.radians(one[0]))
    return math.hypot(north, east) <= _SAME_PLACE_M


def spot(answer: Any) -> tuple[float, float]:
    return (answer["lat"], answer["lng"]) if "lat" in answer else point_of(answer["name"])


def _open_now(answer: Any, now: datetime) -> bool | None:
    """What the entry says, else what its hours, like 17:30-01:00, make of the test's time."""
    hours = re.fullmatch(r"(\d\d:\d\d)-(\d\d:\d\d)", answer.get("hours", ""))
    if "open" in answer or hours is None:
        return answer.get("open")
    opens, closes, at = hours[1], hours[2], f"{now.astimezone(_HKT):%H:%M}"
    return opens <= at < closes if opens < closes else at >= opens or at < closes


def place(state: str, answer: Any, now: datetime) -> Row:
    if state != "ok":
        return DOWN if state == "down" else _json({"places": []})
    lat, lng = spot(answer)
    found: Row = {
        "id": f"outside-{_digest(answer['name'])}", "displayName": {"text": answer["name"]},
        "location": {"latitude": lat, "longitude": lng},
        "formattedAddress": ", ".join(answer[k] for k in ("address", "district") if k in answer)}
    found |= {key: answer[name] for key, name in (
        ("rating", "rating"), ("priceLevel", "price")) if name in answer}
    if (is_open := _open_now(answer, now)) is not None:
        found["currentOpeningHours"] = {"openNow": is_open}
    return _json({"places": [found]})


def _route_ask(sent: dict[str, Any]) -> Ask:
    def point(end: str) -> tuple[float, float]:
        at = sent[end]["location"]["latLng"]
        return at["latitude"], at["longitude"]

    start, end, wanted = point("origin"), point("destination"), sent.get("travelMode")
    mode = next((name for name, code in MODES.items() if code == wanted), "")
    return Ask("route", f"{start} -> {end} {mode}", _route, way=(start, end, mode))


def _route(state: str, answer: Any) -> Row:
    if state != "ok":
        return DOWN if state == "down" else _json({})
    steps = [{"transitDetails": {
        "transitLine": {"nameShort": step["line"], "vehicle": {"type": step.get("vehicle", "")},
                        "agencies": [{"name": step.get("agency", "")}]},
        "stopDetails": {
            "departureStop": {"name": step.get("from", "")},
            "departureTime": step.get("depart", ""),
            "arrivalStop": {"name": step.get("to", "")}, "arrivalTime": step.get("arrive", "")},
        "headsign": step.get("towards", ""), "stopCount": step.get("stops"),
    }} for step in answer.get("steps", ())]
    route = {"duration": f"{round(answer['minutes'] * 60)}s", "legs": [{"steps": steps}]}
    if "km" in answer:
        route["distanceMeters"] = round(answer["km"] * 1000)
    return _json({"routes": [route]})


# --- Instagram, as Nora's own bridge answers ------------------------------------------------

def _instagram_ask(url: URL) -> Ask:
    known = {"username": "lookup", "query": "search"}
    for key, kind in known.items():
        if url.path == "/accounts" and key in url.query:
            return Ask("instagram", url.query[key], account=(kind, url.query[key]))
    parts = url.path.strip("/").split("/")
    said = url.path
    if parts[0] == "posts" and len(parts) == 2:
        return Ask("instagram", said, account=("post", parts[1]))
    if parts[0] == "accounts" and len(parts) in (2, 3):
        kind = parts[2] if len(parts) == 3 else "profile"
        after = url.query.get("after", "0")
        return Ask("instagram", said, account=(kind, parts[1]),
                   after=int(after) if after.isdecimal() else 0)
    return Ask("instagram", said)


def number_of(handle: str) -> str:
    return str(10**10 + _digest(handle) % 10**10)


def missing(state: str) -> Row:
    return DOWN if state == "down" else _json({"error": {"code": "not_found"}}, 404)


def accounts(found: list[tuple[str, str, Any]]) -> Row:
    return _json({"items": [{"igid": number, "username": handle,
                             "full_name": answer.get("name", "")}
                            for handle, number, answer in found]})


def _at(item: dict[str, Any]) -> datetime:
    return moment(item["posted_at"], "posted_at")


def _ends(story: dict[str, Any]) -> datetime:
    return moment(story["until"], "until") if "until" in story else _at(story) + _STORY_LASTS


def _seconds(at: datetime) -> int:
    return int(at.timestamp())


def _picture(name: str) -> str:
    return f"https://scontent.cdninstagram.com/outside/{name}"


def _code(handle: str, item: dict[str, Any]) -> str:
    """The post's code, else one made from whose it is and when."""
    return str(item.get("code") or f"P{_digest(f'{handle} {_seconds(_at(item))}') % 10**10:010}")


def has_picture(handle: str, answer: Any, path: str) -> bool:
    """Whether one of the account's posts or stories shows the picture at this path."""
    return any(URL(_picture(_code(handle, item))).path == path
               for item in (*answer.get("posts", ()), *answer.get("stories", ())))


def _posts(answer: Any, now: datetime) -> list[dict[str, Any]]:
    """What is posted by now, the newest first."""
    return sorted((item for item in answer.get("posts", ()) if _at(item) <= now),
                  key=_at, reverse=True)


def post_of(handle: str, answer: Any, code: str, now: datetime) -> dict[str, Any] | None:
    return next((item for item in _posts(answer, now) if _code(handle, item) == code), None)


def post(handle: str, item: dict[str, Any]) -> Row:
    return _json({
        "author": handle, "caption": item.get("caption"), "taken_at": _seconds(_at(item)),
        "items": [{"kind": "video" if item.get("kind") == "reel" else "image",
                   "url": _picture(_code(handle, item))}]})


def account(kind: str, handle: str, number: str, state: str, answer: Any, now: datetime,
            after: int) -> Row | None:
    """One read of one account; None where the entry does not say."""
    if state == "down":
        return DOWN
    if kind == "lookup":
        return accounts([(handle, number, answer)] if state == "ok" else [])
    if state == "nothing":
        if kind == "story":
            return _json({"found": False})
        return missing(state) if kind == "profile" else _json({"items": [], "next_cursor": None})
    stories = [story for story in answer.get("stories", ())
               if _at(story) <= now < _ends(story)]
    if kind == "profile":
        social = {key: answer[name] for key, name in (
            ("is_private", "private"), ("follower_count", "followers"), ("biography", "bio"))
            if name in answer}
        return _json({
            "username": handle, "full_name": answer.get("name", ""),
            **({"has_story": bool(stories)} if "stories" in answer else {}),
            "social_available": bool(social), "social": social})
    if kind == "items" and "posts" in answer:
        posts = _posts(answer, now)
        rest = after + _POSTS_A_PAGE
        return _json({
            "items": [{"code": _code(handle, item), "kind": item.get("kind", "post"),
                       "taken_at": _seconds(_at(item)), "caption": item.get("caption")}
                      for item in posts[after:rest]],
            "next_cursor": str(rest) if len(posts) > rest else None})
    if kind == "story" and "stories" in answer:
        if not stories:
            return _json({"found": False})
        return _json({
            "found": True, "username": handle,
            "expiring_at": max(_seconds(_ends(story)) for story in stories),
            "items": [{"kind": story.get("kind", "image"),
                       "taken_at": _seconds(_at(story)), "caption": story.get("caption"),
                       "alt_text": story.get("image_description"),
                       "url": _picture(_code(handle, story))}
                      for story in stories]})
    return None
