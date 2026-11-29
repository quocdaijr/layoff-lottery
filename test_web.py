"""Browser tests for docs/index.html against fixture data. Needs: pip install playwright (uses installed Chrome)."""
import functools
import http.server
import json
import shutil
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # keeps plain `python -m unittest` working without the browser dependency
    sync_playwright = None

DOCS = Path(__file__).resolve().parent / "docs"
TODAY = datetime(2026, 11, 29, 12)
PIXEL = "data:image/gif;base64,R0lGODlhAQABAAAAACH5BAEKAAEALAAAAAABAAEAAAICTAEAOw=="
XSS = '<img src=x onerror="window.hacked=1">'
GUEST = {"ll.mode": "guest", "ll.dates": {"start": "2026-11-27", "end": "2026-12-31"}}
OWNER = {"ll.mode": "owner"}

CONFIG = {
    "start_date": "2026-11-01", "end_date": None,
    "owner": {
        "name": "Owner Name", "role": "Senior Backend Software Engineer", "avatar": "avatar.jpg", "site": "https://example.com/",
        "quote": {"vi": "Giải quyết vấn đề trước, rồi mới viết code.", "en": "Solve the problem first, then write the code."},
        "links": {name: "https://example.com/" + name for name in ("GitHub", "LinkedIn", "Telegram", "Facebook", "Discord")},
    },
}
# Static lists: only used to re-key ticks saved by position ("l0").
LESSONS = [{"topic": "A", "vi": "a-vi", "en": "a-en"}, {"topic": "B", "vi": "b-vi", "en": "b-en"}]
SKILLS = [{"name": "S1", "vi": "s1-vi", "en": "s1-en"}]
# (date, lesson topic, skill name): lesson A repeats on the 25th and 27th, the 29th carries markup.
DAYS = [("2026-11-25", "A", "S1"), ("2026-11-26", "B", "S2"), ("2026-11-27", "A", "S3"),
        ("2026-11-28", "C", "S4"), ("2026-11-29", XSS, "S5")]


def card(day, topic, skill, n):
    low = "x" if topic == XSS else topic.lower()
    return {
        "date": day, "day_n": n, "total_days": None, "ask_question": True,
        "meme": {"url": PIXEL, "vi": "meme-vi", "en": "meme-en"},
        "lesson": {"topic": topic, "vi": f"{low}-vi", "en": f"{low}-en"},
        "skill": {"name": skill, "vi": f"{skill.lower()}-vi", "en": f"{skill.lower()}-en"},
    }


def build_site(root):
    shutil.copy(DOCS / "index.html", root)
    shutil.copy(DOCS / "avatar.jpg", root)
    (root / "data").mkdir()
    files = {"config.json": CONFIG, "lessons.json": LESSONS, "skills.json": SKILLS,
             "data/index.json": [d for d, _, _ in DAYS]}
    files.update({f"data/{d}.json": card(d, t, s, 25 + i) for i, (d, t, s) in enumerate(DAYS)})
    for name, obj in files.items():
        (root / name).write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class QuietServer(http.server.ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # a closing browser resets requests still in flight; anything else is a real server error
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


@unittest.skipUnless(sync_playwright, "playwright not installed")
class WebTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        build_site(Path(cls.tmp.name))
        cls.server = QuietServer(("127.0.0.1", 0), functools.partial(QuietHandler, directory=cls.tmp.name))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/index.html"
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(channel="chrome")

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def open(self, storage=None, width=390):
        """Load the page on a fixed date with localStorage pre-filled; storage=None is a first visit."""
        context = self.browser.new_context(viewport={"width": width, "height": 844}, timezone_id="Asia/Ho_Chi_Minh")
        self.addCleanup(context.close)
        page = context.new_page()
        page.clock.set_fixed_time(TODAY)
        page.goto(self.url)
        if storage is None:
            page.wait_for_selector("dialog[open]")
            return page
        page.evaluate("s => Object.entries(s).forEach(([k, v]) => localStorage.setItem(k, JSON.stringify(v)))", storage)
        page.reload()
        page.wait_for_selector("#lessonList li")
        return page

    def close_dialog(self, page, button):
        page.get_by_role("button", name=button).click()
        # the page saves in the dialog's close event, which fires after the click returns
        page.wait_for_function("localStorage.getItem('ll.mode') !== null")

    def stored(self, page, key):
        return page.evaluate("k => JSON.parse(localStorage.getItem(k))", key)

    def topics(self, page, list_id):
        return page.locator(f"#{list_id} li b").all_text_contents()

    def test_first_visit_asks_owner_or_guest_and_cancel_means_owner(self):
        page = self.open()
        self.close_dialog(page, "Hủy")
        self.assertEqual(self.stored(page, "ll.mode"), "owner")
        self.assertEqual(page.locator("#counter").text_content(), "Ngày 29")

    def test_owner_sees_profile_history_and_every_card_once_newest_first(self):
        page = self.open(OWNER)
        self.assertTrue(page.locator("#ownerCard").is_visible())
        self.assertTrue(page.locator("#bot").is_visible())
        self.assertGreater(page.locator("#ownerCard img").evaluate("i => i.naturalWidth"), 0)
        self.assertEqual(self.topics(page, "lessonList"), [XSS, "C", "A", "B"])
        self.assertEqual(self.topics(page, "skillList"), ["S5", "S4", "S3", "S2", "S1"])
        self.assertEqual(page.locator("#sLessons").text_content(), "4")
        self.assertEqual(page.locator("#sSkills").text_content(), "5")

    def test_guest_sees_only_cards_inside_their_dates_and_no_owner_parts(self):
        page = self.open(GUEST)
        self.assertEqual(page.locator("#counter").text_content(), "Ngày 3/35")
        self.assertEqual(self.topics(page, "lessonList"), [XSS, "C", "A"])
        self.assertEqual(page.locator("#lessonList li .note").all_text_contents(), ["2026-11-29", "2026-11-28", "2026-11-27"])
        self.assertEqual(page.locator("#sDays").text_content(), "3")
        self.assertFalse(page.locator("#ownerCard").is_visible())
        self.assertFalse(page.locator("#bot").is_visible())

    def test_guest_dates_entered_in_the_dialog_are_saved_and_applied(self):
        page = self.open()
        page.get_by_label("Khách").check()
        page.locator("#start").fill("2026-11-28")
        page.locator("#end").fill("2026-11-01")  # before the start date: must be dropped
        self.close_dialog(page, "Lưu")
        self.assertEqual(self.stored(page, "ll.dates"), {"start": "2026-11-28", "end": ""})
        self.assertEqual(page.locator("#counter").text_content(), "Ngày 2")
        self.assertEqual(self.topics(page, "lessonList"), [XSS, "C"])

    def test_tapping_a_row_ticks_it_and_the_tick_survives_reload(self):
        page = self.open(OWNER)
        page.locator("#lessonList li", has_text="c-vi").locator("b").click()
        page.reload()
        page.wait_for_selector("#lessonList li")
        self.assertEqual(page.locator("#lessonList li.done b").all_text_contents(), ["C"])
        self.assertEqual(self.stored(page, "ll.done"), {"l:c-en": True})

    def test_ticks_saved_by_position_are_rekeyed_by_text(self):
        page = self.open({**OWNER, "ll.done": {"l0": True, "s0": True, "l99": True}})
        self.assertEqual(self.stored(page, "ll.done"), {"l:a-en": True, "s:s1-en": True, "l99": True})
        self.assertEqual(page.locator("#lessonList li.done b").all_text_contents(), ["A"])
        self.assertEqual(page.locator("#skillList li.done b").all_text_contents(), ["S1"])

    def test_card_text_is_shown_as_text_not_run_as_markup(self):
        page = self.open(OWNER)
        self.assertEqual(page.locator("#lessonList img, #card .row img").count(), 0)
        self.assertIsNone(page.evaluate("window.hacked ?? null"))

    def test_language_switch_translates_and_is_remembered(self):
        page = self.open(OWNER)
        page.locator("#lang").click()
        self.assertEqual(page.locator("#counter").text_content(), "Day 29")
        self.assertIn("c-en", page.locator("#lessonList").text_content())
        page.reload()
        page.wait_for_selector("#lessonList li")
        self.assertEqual(page.locator("#counter").text_content(), "Day 29")

    def test_phone_widths_have_no_sideways_overflow(self):
        for width in (320, 390):
            for storage in (OWNER, GUEST):
                with self.subTest(width=width, mode=storage["ll.mode"]):
                    page = self.open(storage, width)
                    overflowing = page.evaluate("""() => {
                        const vw = document.documentElement.clientWidth;
                        return [...document.querySelectorAll("main *")]
                            .filter(e => e.offsetParent && e.getBoundingClientRect().right > vw + 1)
                            .map(e => e.tagName + "#" + e.id);
                    }""")
                    self.assertEqual(overflowing, [])
                    self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"), width)

    def test_profile_links_stay_inside_the_card_on_a_phone(self):
        page = self.open(OWNER, 320)
        inside = page.evaluate("""() => {
            const card = document.getElementById("ownerCard").getBoundingClientRect();
            return [...document.querySelectorAll("#ownerCard a")].every(a => a.getBoundingClientRect().right <= card.right);
        }""")
        self.assertTrue(inside)


if __name__ == "__main__":
    unittest.main()
