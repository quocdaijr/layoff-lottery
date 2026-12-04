# Layoff Lottery

Every day still employed is a lottery ticket. A GitHub Action posts a daily card
(meme + one lesson + one skill nudge, vi + en) to Telegram and to a static page.

Setup:
1. Repo secrets: `TELEGRAM_BOT_TOKEN` (from @BotFather), `TELEGRAM_CHAT_ID` (your chat with the bot).
2. Settings → Pages → branch `main`, folder `/docs`.
3. Edit `docs/config.json` (dates), `docs/memes.json`, `docs/lessons.json`, `docs/skills.json`.
4. Optional secret `GEMINI_API_KEY` (free tier works): each day's meme caption, lesson and skill are
   generated fresh on a trending imgflip template. Models in `gemini_models` are tried in order; if all
   fail, the card falls back to the static json lists.

Missed a day (GitHub sometimes drops a scheduled run)? Run the `daily card` workflow by hand with
`date` set to that day, or `python daily.py --date=YYYY-MM-DD`.

Local: `python -m unittest` · `python daily.py --dry-run`

`test_web.py` drives `docs/index.html` in Chrome against fixture cards. It needs `pip install playwright`
and is skipped without it; CI always runs it.
