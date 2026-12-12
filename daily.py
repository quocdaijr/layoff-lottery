#!/usr/bin/env python3
"""Layoff Lottery daily card: pick today's meme/lesson/skill, post to Telegram, write docs/data."""
import html
import json
import os
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "docs" / "data"
FINAL = "final.json"
INDEX = "index.json"
TELEGRAM_API = "https://api.telegram.org/bot{token}/{method}"
HTTP_TIMEOUT_S = 30
IMGFLIP_API = "https://api.imgflip.com/get_memes"
IMGFLIP_IMG = "https://i.imgflip.com/"
GEMINI_API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
RECENT_DAYS = 30
GEMINI_PASSES = 2  # free tier often answers 503 "high demand" on several models at once
RETRY_WAIT_S = 20
MAX_CAPTION = 400  # meme caption; the whole card must fit one photo caption
CAPTION_LIMIT = 1024  # Telegram photo caption, in UTF-16 units after HTML is parsed
MAX_TEXT = 700
EARLIEST_SCHEDULED_HOUR = 12  # card goes out at midday; GitHub fires cron hours late, so an earlier run catches up yesterday
SHAPE = {"meme": ("vi", "en"), "lesson": ("topic", "vi", "en"), "skill": ("name", "vi", "en")}
PROMPT = """You write one daily card for "Layoff Lottery": a backend software engineer counts each day still employed and uses it to become harder to lay off.
Return only JSON with exactly this shape:
{{"meme": {{"vi": "", "en": ""}}, "lesson": {{"topic": "", "vi": "", "en": ""}}, "skill": {{"name": "", "vi": "", "en": ""}}}}
- meme: a one-line funny caption about layoffs or job hunting that fits the meme template "{template}". It is shown as text under the blank template image.
- lesson: one concrete, practical piece of knowledge (backend, system design, databases, networking, observability, work English, career). "topic" is a 1-3 word English label. 2-3 sentences.
- skill: one small action doable today in under an hour. "name" is a short English imperative. 1-2 sentences.
- "vi" is natural Vietnamese, "en" is English, same meaning. Plain text, no markdown.
Do not repeat these recent lessons: {lessons}
Do not repeat these recent skills: {skills}"""

QUESTION_VI = "Sao hôm nay chưa phải ngày cuối?"
FINAL_VI = "🎉 Đến ngày cuối rồi. Bạn đã sống sót {n} ngày. Dù kết quả thế nào, xổ số kết thúc ở đây."
FINAL_EN = "🎉 End date reached. You survived {n} days. Whatever happened, the lottery ends here."


# ---- pure ----------------------------------------------------------------

def day_index(start, today):
    return (today - start).days + 1


def pick(items, day_n):
    if not items:
        raise ValueError("list is empty; add entries to the json file")
    return items[(day_n - 1) % len(items)]


def should_ask(date_str, chance):
    return random.Random(date_str).random() < chance


def pick_template(templates, day_n, used_urls):
    fresh = [t for t in templates
             if str(t.get("url", "")).startswith(IMGFLIP_IMG) and t.get("name") and t["url"] not in used_urls]
    return pick(fresh, day_n)


def build_prompt(template_name, recent):
    return PROMPT.format(
        template=template_name,
        # dict.fromkeys: dedupe, the static lists repeat every 10 days
        lessons="; ".join(dict.fromkeys(f"{c['lesson']['topic']}: {c['lesson']['en'][:80]}" for c in recent)) or "none",
        skills="; ".join(dict.fromkeys(c["skill"]["name"] for c in recent)) or "none",
    )


def parse_generated(obj):
    """Validate model output (untrusted) into the card's meme/lesson/skill shape."""
    out = {}
    for part, fields in SHAPE.items():
        src = obj.get(part) if isinstance(obj, dict) else None
        limit = MAX_CAPTION if part == "meme" else MAX_TEXT
        out[part] = {}
        for field in fields:
            value = src.get(field) if isinstance(src, dict) else None
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"generated card is missing {part}.{field}")
            out[part][field] = value.strip()[:limit]
    return out


def phase(cfg, today, existing):
    start = date.fromisoformat(cfg["start_date"])
    end = cfg.get("end_date")
    if today < start:
        return "before"
    if end is None or today < date.fromisoformat(end):
        return "active"
    return "done" if FINAL in existing else "final"


def build_card(today, day_n, total_days, meme, lesson, skill, ask_question):
    return {
        "date": today.isoformat(), "day_n": day_n, "total_days": total_days,
        "meme": meme, "lesson": lesson, "skill": skill, "ask_question": ask_question,
    }


def counter(card, lang):
    n, m = card["day_n"], card["total_days"]
    label = "Ngày" if lang == "vi" else "Day"
    return f"{label} {n}/{m}" if m else f"{label} {n}"


def _caption(card, t, markup):
    e = html.escape if markup else str
    b = (lambda s: f"<b>{e(s)}</b>") if markup else str
    lines = [
        e(t["meme"]), "",
        f"🎟 {b(counter(card, 'vi'))} sống sót",
        f"📚 {b(t['topic'])}: {e(t['lesson'])}",
        f"🛠 {b(t['name'])}: {e(t['skill'])}",
    ]
    if card["ask_question"]:
        lines.append("❓ " + QUESTION_VI)
    return "\n".join(lines)


def _tg_len(text):
    return len(text.encode("utf-16-le")) // 2


def render_telegram(card):
    """The whole card as one Vietnamese photo caption; cut the longest text until it fits Telegram's limit."""
    t = {"meme": card["meme"]["vi"], "topic": card["lesson"]["topic"], "lesson": card["lesson"]["vi"],
         "name": card["skill"]["name"], "skill": card["skill"]["vi"]}
    while (over := _tg_len(_caption(card, t, markup=False)) - CAPTION_LIMIT) > 0:
        k = max(t, key=lambda key: _tg_len(t[key]))
        t = {**t, k: t[k][:max(len(t[k]) - over - 1, 0)] + "…"}
    return _caption(card, t, markup=True)


# ---- io ------------------------------------------------------------------

def load(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


def write_json(name, obj):
    DATA.mkdir(parents=True, exist_ok=True)
    (DATA / name).write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def telegram(token, method, **params):
    req = urllib.request.Request(
        TELEGRAM_API.format(token=token, method=method),
        data=urllib.parse.urlencode(params).encode(),
    )
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:
            body = json.load(resp)
    except urllib.error.HTTPError as err:
        raise RuntimeError(f"telegram {method} failed: {err.code} {err.read().decode(errors='replace')}") from err
    if not body.get("ok"):
        raise RuntimeError(f"telegram {method} failed: {body}")


def fetch_json(url, data=None, headers=None):
    req = urllib.request.Request(
        url, data=None if data is None else json.dumps(data).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "layoff-lottery", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as err:
        raise RuntimeError(f"{err.code} {err.read().decode(errors='replace')[:300]}") from err


def recent_cards():
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(DATA.glob("????-??-??.json"))[-RECENT_DAYS:]]


def generate(cfg, key, day_n, recent, fetch=fetch_json):
    template = pick_template(fetch(IMGFLIP_API)["data"]["memes"], day_n, {c["meme"]["url"] for c in recent})
    body = {
        "contents": [{"parts": [{"text": build_prompt(template["name"], recent)}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    for attempt in range(GEMINI_PASSES):
        if attempt:
            time.sleep(RETRY_WAIT_S)
        for model in cfg.get("gemini_models", []):
            try:
                resp = fetch(GEMINI_API.format(model=model), body, {"X-goog-api-key": key})
                out = parse_generated(json.loads(resp["candidates"][0]["content"]["parts"][0]["text"]))
            except Exception as err:  # rate cap, overload, retired model, bad output: try the next model
                print(f"gemini {model} failed: {err}", file=sys.stderr)
                continue
            print(f"content from {model}, template {template['name']}")
            return {**out, "meme": {"url": template["url"], **out["meme"]}}
    raise RuntimeError("no gemini model produced a card")


def content(cfg, key, day_n, recent, fetch=fetch_json):
    if key:
        try:
            return generate(cfg, key, day_n, recent, fetch)
        except Exception as err:  # the daily card must go out even when the internet content fails
            print(f"dynamic content failed, using static lists: {err}", file=sys.stderr)
    return {
        "meme": pick(load("docs/memes.json"), day_n),
        "lesson": pick(load("docs/lessons.json"), day_n),
        "skill": pick(load("docs/skills.json"), day_n),
    }


def dry_send(_token, method, **params):
    print(f"[dry-run] {method}:\n" + params.get("text", params.get("caption", "")) + "\n")


def send_card(send, token, chat_id, card):
    send(token, "sendPhoto", chat_id=chat_id, photo=card["meme"]["url"],
         caption=render_telegram(card), parse_mode="HTML")


def rebuild_index():
    days = sorted(p.stem for p in DATA.glob("????-??-??.json"))
    write_json(INDEX, days)


def main(argv):
    dry = "--dry-run" in argv
    cfg = load("docs/config.json")
    now = datetime.now(ZoneInfo(cfg["timezone"]))
    today = now.date()
    backfill = next((a.split("=", 1)[1] for a in argv if a.startswith("--date=")), None)
    if os.environ.get("GITHUB_EVENT_NAME") == "schedule" and backfill is None and now.hour < EARLIEST_SCHEDULED_HOUR:
        today -= timedelta(days=1)  # today's card waits for noon; send yesterday's if it is missing
        print(f"scheduled run before {EARLIEST_SCHEDULED_HOUR:02d}:00, acting for {today}")
    if backfill is not None:  # resend a day GitHub's scheduler skipped
        try:
            wanted = date.fromisoformat(backfill)
        except ValueError:
            wanted = None
        if wanted is None or wanted > today:
            print(f"--date must be YYYY-MM-DD and not after {today}, got {backfill!r}", file=sys.stderr)
            return 1
        today = wanted
    existing = {p.name for p in DATA.glob("*.json")} if DATA.exists() else set()
    ph = phase(cfg, today, existing)
    if ph in ("before", "done"):
        print(f"{today}: phase={ph}, nothing to do")
        return 0

    token, chat_id = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not dry and not (token and chat_id):
        print("missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID", file=sys.stderr)
        return 1
    send = dry_send if dry else telegram

    start = date.fromisoformat(cfg["start_date"])
    end = date.fromisoformat(cfg["end_date"]) if cfg.get("end_date") else None
    total = (end - start).days + 1 if end else None
    card_name = f"{today.isoformat()}.json"

    if ph == "active" or today == end:
        if card_name in existing and not dry:  # dry-run always previews
            print(f"{today}: card already sent")
        else:
            day_n = day_index(start, today)
            parts = content(cfg, os.environ.get("GEMINI_API_KEY"), day_n, recent_cards())
            card = build_card(
                today, day_n, total, parts["meme"], parts["lesson"], parts["skill"],
                should_ask(today.isoformat(), cfg.get("question_chance", 0.3)),
            )
            if not dry:  # write first: a failed send must not cause a double-send on rerun
                write_json(card_name, card)
                rebuild_index()
            send_card(send, token, chat_id, card)
            print(f"{today}: card sent (day {day_n})")

    if ph == "final":
        if not dry:
            write_json(FINAL, {"sent": today.isoformat(), "total_days": total})
        send(token, "sendMessage", chat_id=chat_id,
             text=FINAL_VI.format(n=total) + "\n\n" + FINAL_EN.format(n=total))
        print(f"{today}: final message sent")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
