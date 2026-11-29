import unittest
from unittest import mock
from datetime import date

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


class Render(unittest.TestCase):
    def test_bilingual_with_question(self):
        card = daily.build_card(
            today=date(2026, 10, 27), day_n=27, total_days=31,
            meme={"url": "u", "vi": "mv", "en": "me"},
            lesson={"topic": "SQL", "vi": "lv", "en": "le"},
            skill={"name": "X", "vi": "sv", "en": "se"},
            ask_question=True,
        )
        text = daily.render_telegram(card)
        for needle in ("27/31", "lv", "le", "sv", "se", daily.QUESTION_VI, daily.QUESTION_EN):
            self.assertIn(needle, text)

    def test_open_ended_counter_has_no_total(self):
        card = daily.build_card(
            today=date(2026, 10, 27), day_n=27, total_days=None,
            meme={"url": "u", "vi": "mv", "en": "me"},
            lesson={"topic": "SQL", "vi": "lv", "en": "le"},
            skill={"name": "X", "vi": "sv", "en": "se"},
            ask_question=False,
        )
        text = daily.render_telegram(card)
        self.assertEqual(daily.counter(card, "vi"), "Ngày 27")
        self.assertEqual(daily.counter(card, "en"), "Day 27")
        self.assertNotIn("27/", text)
        self.assertNotIn(daily.QUESTION_EN, text)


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


if __name__ == "__main__":
    unittest.main()
