import contextlib
import html
import io
import json
import os
import re
import tempfile
import unittest
import urllib.error
from datetime import date, datetime
from pathlib import Path
from unittest import mock

import daily

CFG = {"start_date": "2026-10-01", "end_date": "2026-10-31"}
OPEN = {"start_date": "2026-10-01", "end_date": None}


class DayIndex(unittest.TestCase):
    def test_start_day_is_one(self):
        self.assertEqual(daily.day_index(date(2026, 10, 1), date(2026, 10, 1)), 1)

    def test_counts_inclusive(self):
        self.assertEqual(daily.day_index(date(2026, 10, 1), date(2026, 10, 27)), 27)


class Pick(unittest.TestCase):
    def test_cycles_by_day(self):
        items = ["a", "b", "c"]
        self.assertEqual(daily.pick(items, 1), "a")
        self.assertEqual(daily.pick(items, 3), "c")
        self.assertEqual(daily.pick(items, 4), "a")

    def test_empty_raises(self):
        with self.assertRaises(ValueError):
            daily.pick([], 1)


class ShouldAsk(unittest.TestCase):
    def test_deterministic_for_same_date(self):
        self.assertEqual(daily.should_ask("2026-10-27", 0.3), daily.should_ask("2026-10-27", 0.3))

    def test_chance_bounds(self):
        self.assertFalse(daily.should_ask("2026-10-27", 0.0))
        self.assertTrue(daily.should_ask("2026-10-27", 1.0))


class Phase(unittest.TestCase):
    def test_before_start(self):
        self.assertEqual(daily.phase(CFG, date(2026, 9, 30), set()), "before")

    def test_active(self):
        self.assertEqual(daily.phase(CFG, date(2026, 10, 15), set()), "active")

    def test_final_on_end_date(self):
        self.assertEqual(daily.phase(CFG, date(2026, 10, 31), set()), "final")

    def test_final_still_pending_after_missed_day(self):
        self.assertEqual(daily.phase(CFG, date(2026, 11, 3), set()), "final")

    def test_done_once_final_sent(self):
        self.assertEqual(daily.phase(CFG, date(2026, 11, 3), {"final.json"}), "done")

    def test_open_ended_never_final(self):
        self.assertEqual(daily.phase(OPEN, date(2027, 5, 1), set()), "active")


def make_card(lesson_vi="lv", skill_vi="sv", ask=True, total=31):
    return daily.build_card(
        today=date(2026, 10, 27), day_n=27, total_days=total,
        meme={"url": "u", "vi": "mv", "en": "me"},
        lesson={"topic": "SQL", "vi": lesson_vi, "en": "le"},
        skill={"name": "X", "vi": skill_vi, "en": "se"},
        ask_question=ask,
    )


def tg_len(text):
    """Visible length as Telegram counts it: UTF-16 units after HTML is parsed."""
    return len(html.unescape(re.sub(r"<[^>]+>", "", text)).encode("utf-16-le")) // 2


class Render(unittest.TestCase):
    def test_one_vietnamese_caption_with_meme_lesson_skill_and_question(self):
        text = daily.render_telegram(make_card())
        for needle in ("mv", "27/31", "SQL", "lv", "sv", daily.QUESTION_VI):
            self.assertIn(needle, text)
        for english in ("me", "le", "se", "survived"):
            self.assertNotIn(english, text)

    def test_open_ended_counter_has_no_total(self):
        card = make_card(ask=False, total=None)
        text = daily.render_telegram(card)
        self.assertEqual(daily.counter(card, "vi"), "Ngày 27")
        self.assertNotIn("27/", text)
        self.assertNotIn(daily.QUESTION_VI, text)

    def test_model_text_is_html_escaped(self):
        self.assertIn("a &lt;b&gt; &amp; c", daily.render_telegram(make_card(lesson_vi="a <b> & c")))

    def test_long_texts_are_cut_to_fit_the_photo_caption(self):
        text = daily.render_telegram(make_card(lesson_vi="Đ" * 700, skill_vi="🙂" * 700))
        self.assertLessEqual(tg_len(text), daily.CAPTION_LIMIT)
        self.assertIn("SQL", text)
        self.assertIn("…", text)


GOOD = {
    "meme": {"vi": "mv", "en": "me"},
    "lesson": {"topic": "SQL", "vi": "lv", "en": "le"},
    "skill": {"name": "X", "vi": "sv", "en": "se"},
}
TEMPLATES = [
    {"name": "Used", "url": "https://i.imgflip.com/used.jpg"},
    {"name": "Evil", "url": "https://evil.example/x.jpg"},
    {"name": "Fresh", "url": "https://i.imgflip.com/fresh.jpg"},
]
RECENT = [{"meme": {"url": "https://i.imgflip.com/used.jpg"}, "lesson": {"topic": "Cache", "en": "old"}, "skill": {"name": "Old skill"}}]
MODELS = {"gemini_models": ["first", "second"]}


def fake_fetch(failing=(), fail_first=0):
    """Stand-in for fetch_json: serves imgflip templates, fails the listed gemini models or the first N gemini calls."""
    calls = []

    def fetch(url, data=None, headers=None):
        calls.append(url)
        if url == daily.IMGFLIP_API:
            return {"data": {"memes": TEMPLATES}}
        if any(f"/{m}:" in url for m in failing) or len(calls) - 1 <= fail_first:
            raise RuntimeError("429 quota")
        return {"candidates": [{"content": {"parts": [{"text": daily.json.dumps(GOOD)}]}}]}

    fetch.calls = calls
    return fetch


class ParseGenerated(unittest.TestCase):
    def test_valid_passes_through(self):
        self.assertEqual(daily.parse_generated(GOOD), GOOD)

    def test_missing_field_raises(self):
        with self.assertRaises(ValueError):
            daily.parse_generated({**GOOD, "skill": {"name": "X", "vi": "sv"}})

    def test_blank_or_non_string_raises(self):
        for bad in ("  ", 5, None):
            with self.assertRaises(ValueError):
                daily.parse_generated({**GOOD, "lesson": {**GOOD["lesson"], "en": bad}})

    def test_non_object_raises(self):
        with self.assertRaises(ValueError):
            daily.parse_generated(["not", "a", "card"])

    def test_long_text_is_cut(self):
        out = daily.parse_generated({**GOOD, "meme": {"vi": "x" * 5000, "en": "me"}})
        self.assertEqual(len(out["meme"]["vi"]), daily.MAX_CAPTION)


class PickTemplate(unittest.TestCase):
    def test_skips_used_and_foreign_hosts(self):
        used = {"https://i.imgflip.com/used.jpg"}
        for day_n in (1, 2, 3):
            self.assertEqual(daily.pick_template(TEMPLATES, day_n, used)["name"], "Fresh")


@mock.patch.object(daily.time, "sleep")
class Content(unittest.TestCase):
    def test_prompt_lists_recent_lessons_and_skills(self, sleep):
        prompt = daily.build_prompt("Drake", RECENT)
        for needle in ("Drake", "Cache", "Old skill"):
            self.assertIn(needle, prompt)

    def test_generated_card_uses_imgflip_url(self, sleep):
        parts = daily.content(MODELS, "key", 1, RECENT, fake_fetch())
        self.assertEqual(parts["meme"], {"url": "https://i.imgflip.com/fresh.jpg", "vi": "mv", "en": "me"})
        self.assertEqual(parts["lesson"], GOOD["lesson"])

    def test_switches_to_next_model_when_first_fails(self, sleep):
        fetch = fake_fetch(failing=("first",))
        parts = daily.content(MODELS, "key", 1, RECENT, fetch)
        self.assertEqual(parts["skill"], GOOD["skill"])
        self.assertIn("/second:", fetch.calls[-1])

    def test_falls_back_to_static_when_all_models_fail(self, sleep):
        parts = daily.content(MODELS, "key", 1, RECENT, fake_fetch(failing=("first", "second")))
        self.assertEqual(parts["meme"], daily.pick(daily.load("docs/memes.json"), 1))

    def test_retries_the_list_once_after_a_pause(self, sleep):
        fetch = fake_fetch(fail_first=2)  # both models fail on the first pass
        parts = daily.content(MODELS, "key", 1, RECENT, fetch)
        self.assertEqual(parts["lesson"], GOOD["lesson"])
        sleep.assert_called_once_with(daily.RETRY_WAIT_S)

    def test_no_key_never_calls_the_network(self, sleep):
        fetch = fake_fetch()
        parts = daily.content(MODELS, None, 2, RECENT, fetch)
        self.assertEqual(fetch.calls, [])
        self.assertEqual(parts["lesson"], daily.pick(daily.load("docs/lessons.json"), 2))


STATIC = {
    "docs/memes.json": [{"url": "u", "vi": "mv", "en": "me"}],
    "docs/lessons.json": [GOOD["lesson"]],
    "docs/skills.json": [GOOD["skill"]],
}


class Main(unittest.TestCase):
    """main() end to end in a temp project dir, with Telegram replaced by a recorder."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = self.root / "docs" / "data"
        (self.root / "docs").mkdir()
        for name, obj in STATIC.items():
            (self.root / name).write_text(json.dumps(obj), encoding="utf-8")
        self.sent = []
        self.telegram = mock.Mock(side_effect=lambda token, method, **params: self.sent.append(method))
        for patcher in (
            mock.patch.object(daily, "ROOT", self.root),
            mock.patch.object(daily, "DATA", self.data),
            mock.patch.object(daily, "telegram", self.telegram),
            mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "c"}, clear=True),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_main(self, today, *argv, end=None):
        cfg = {"start_date": "2026-10-01", "end_date": end, "timezone": "Asia/Ho_Chi_Minh"}
        (self.root / "docs" / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        with mock.patch.object(daily, "datetime") as clock, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            clock.now.return_value = datetime.fromisoformat(today)
            return daily.main(list(argv))

    def files(self):
        return sorted(p.name for p in self.data.glob("*.json")) if self.data.exists() else []

    def test_active_day_saves_the_card_and_sends_one_photo(self):
        self.assertEqual(self.run_main("2026-10-03"), 0)
        self.assertEqual(self.sent, ["sendPhoto"])
        self.assertEqual(self.files(), ["2026-10-03.json", "index.json"])
        card = json.loads((self.data / "2026-10-03.json").read_text(encoding="utf-8"))
        self.assertEqual((card["day_n"], card["total_days"], card["lesson"]), (3, None, GOOD["lesson"]))
        self.assertEqual(json.loads((self.data / "index.json").read_text(encoding="utf-8")), ["2026-10-03"])

    def test_index_lists_only_card_dates_in_order(self):
        for today in ("2026-10-03", "2026-10-04"):
            self.run_main(today)
        self.assertEqual(json.loads((self.data / "index.json").read_text(encoding="utf-8")), ["2026-10-03", "2026-10-04"])

    def test_second_run_on_the_same_day_sends_nothing(self):
        self.run_main("2026-10-03")
        self.sent.clear()
        self.assertEqual(self.run_main("2026-10-03"), 0)
        self.assertEqual(self.sent, [])

    def test_failed_send_is_not_repeated_on_rerun(self):
        self.telegram.side_effect = RuntimeError("telegram down")
        with self.assertRaises(RuntimeError):
            self.run_main("2026-10-03")
        self.assertIn("2026-10-03.json", self.files())  # saved before sending
        self.telegram.side_effect = lambda token, method, **params: self.sent.append(method)
        self.run_main("2026-10-03")
        self.assertEqual(self.sent, [])

    def test_date_flag_backfills_a_missed_day(self):
        self.run_main("2026-10-04")
        self.sent.clear()
        self.assertEqual(self.run_main("2026-10-05", "--date=2026-10-03"), 0)
        self.assertEqual(self.sent, ["sendPhoto"])
        self.assertEqual(json.loads((self.data / "2026-10-03.json").read_text(encoding="utf-8"))["day_n"], 3)
        self.assertEqual(json.loads((self.data / "index.json").read_text(encoding="utf-8")), ["2026-10-03", "2026-10-04"])

    def test_date_flag_rejects_future_and_malformed_dates(self):
        for bad in ("2026-10-06", "02/10/2026", ""):
            self.assertEqual(self.run_main("2026-10-05", f"--date={bad}"), 1)
        self.assertEqual((self.sent, self.files()), ([], []))

    def test_scheduled_run_before_noon_sends_yesterdays_missing_card(self):
        os.environ["GITHUB_EVENT_NAME"] = "schedule"
        self.assertEqual(self.run_main("2026-10-04T03:00"), 0)
        self.assertEqual(self.sent, ["sendPhoto", "sendMessage"])
        self.assertEqual(self.files(), ["2026-10-03.json", "index.json"])
        self.assertEqual(json.loads((self.data / "2026-10-03.json").read_text(encoding="utf-8"))["day_n"], 3)

    def test_scheduled_run_before_noon_sends_nothing_when_yesterday_was_sent(self):
        self.run_main("2026-10-03T12:00")
        self.sent.clear()
        os.environ["GITHUB_EVENT_NAME"] = "schedule"
        self.assertEqual(self.run_main("2026-10-04T11:59"), 0)
        self.assertEqual((self.sent, self.files()), ([], ["2026-10-03.json", "index.json"]))

    def test_scheduled_run_after_noon_and_dispatch_at_night_send_the_card(self):
        os.environ["GITHUB_EVENT_NAME"] = "schedule"
        self.run_main("2026-10-03T12:00")
        os.environ["GITHUB_EVENT_NAME"] = "workflow_dispatch"
        self.run_main("2026-10-04T03:00")
        self.assertEqual(self.sent, ["sendPhoto"] * 2)

    def test_before_the_start_date_does_nothing(self):
        self.assertEqual(self.run_main("2026-09-30"), 0)
        self.assertEqual((self.sent, self.files()), ([], []))

    def test_missing_telegram_secrets_fails_without_saving(self):
        del os.environ["TELEGRAM_CHAT_ID"]
        self.assertEqual(self.run_main("2026-10-03"), 1)
        self.assertEqual((self.sent, self.files()), ([], []))

    def test_dry_run_sends_and_saves_nothing_and_needs_no_secrets(self):
        os.environ.clear()
        self.assertEqual(self.run_main("2026-10-03", "--dry-run"), 0)
        self.assertEqual((self.sent, self.files()), ([], []))

    def test_dry_run_previews_even_when_the_card_exists(self):
        self.run_main("2026-10-03")
        with mock.patch.object(daily, "dry_send") as preview:
            self.run_main("2026-10-03", "--dry-run")
        self.assertEqual([call.args[1] for call in preview.call_args_list], ["sendPhoto"])

    def test_end_date_sends_the_last_card_and_the_final_message_once(self):
        self.assertEqual(self.run_main("2026-10-05", end="2026-10-05"), 0)
        self.assertEqual(self.sent, ["sendPhoto", "sendMessage"])
        self.assertEqual(self.files(), ["2026-10-05.json", "final.json", "index.json"])
        self.assertEqual(json.loads((self.data / "2026-10-05.json").read_text(encoding="utf-8"))["total_days"], 5)
        self.sent.clear()
        self.run_main("2026-10-06", end="2026-10-05")
        self.assertEqual(self.sent, [])

    def test_missed_end_date_sends_only_the_final_message(self):
        self.run_main("2026-10-07", end="2026-10-05")
        self.assertEqual(self.sent, ["sendMessage"])
        self.assertEqual(self.files(), ["final.json"])


class Io(unittest.TestCase):
    def urlopen(self, body=b"{}", error=None):
        reply = error or io.BytesIO(body)
        return mock.patch.object(daily.urllib.request, "urlopen", side_effect=[reply])

    def http_error(self, code):
        return urllib.error.HTTPError("https://x", code, "bad", {}, io.BytesIO(b"quota exceeded"))

    def test_telegram_posts_form_fields_to_the_bot_url(self):
        with self.urlopen(b'{"ok": true}') as urlopen:
            daily.telegram("TOKEN", "sendMessage", chat_id="1", text="hi")
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.telegram.org/botTOKEN/sendMessage")
        self.assertEqual(request.data, b"chat_id=1&text=hi")

    def test_telegram_raises_when_the_api_says_not_ok(self):
        with self.urlopen(b'{"ok": false, "description": "chat not found"}'), self.assertRaisesRegex(RuntimeError, "chat not found"):
            daily.telegram("TOKEN", "sendMessage")

    def test_telegram_raises_with_the_http_status(self):
        with self.urlopen(error=self.http_error(403)), self.assertRaisesRegex(RuntimeError, "403"):
            daily.telegram("TOKEN", "sendMessage")

    def test_fetch_json_sends_json_body_and_headers(self):
        with self.urlopen(b'{"a": 1}') as urlopen:
            self.assertEqual(daily.fetch_json("https://x", {"q": 1}, {"X-goog-api-key": "k"}), {"a": 1})
        request = urlopen.call_args.args[0]
        self.assertEqual(request.data, b'{"q": 1}')
        self.assertEqual(request.get_header("X-goog-api-key"), "k")

    def test_fetch_json_raises_with_status_and_body(self):
        with self.urlopen(error=self.http_error(429)), self.assertRaisesRegex(RuntimeError, "429 quota exceeded"):
            daily.fetch_json("https://x")

    def test_recent_cards_returns_the_newest_ones_oldest_first(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(daily, "DATA", Path(tmp)), \
                mock.patch.object(daily, "RECENT_DAYS", 2):
            for day in ("2026-10-01", "2026-10-03", "2026-10-02"):
                daily.write_json(f"{day}.json", {"date": day})
            daily.rebuild_index()  # index.json must not be read as a card
            self.assertEqual([c["date"] for c in daily.recent_cards()], ["2026-10-02", "2026-10-03"])


if __name__ == "__main__":
    unittest.main()
