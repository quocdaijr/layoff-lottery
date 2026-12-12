# Layoff Lottery

Every day still employed is a lottery ticket. A GitHub Action posts a daily card
(meme + one lesson + one skill nudge) to Telegram as one photo with a Vietnamese caption,
and to a static page in vi + en.

Setup:
1. Repo secrets: `TELEGRAM_BOT_TOKEN` (from @BotFather), `TELEGRAM_CHAT_ID` (your chat with the bot).
2. Settings → Pages → branch `main`, folder `/docs`.
3. Edit `docs/config.json` (dates), `docs/memes.json`, `docs/lessons.json`, `docs/skills.json`.
4. Optional secret `GEMINI_API_KEY` (free tier works): each day's meme caption, lesson and skill are
   generated fresh on a trending imgflip template. Models in `gemini_models` are tried in order; if all
   fail, the card falls back to the static json lists.

On-time send: GitHub's cron drops most runs and runs the rest hours late, so it is only a backup
(it never posts before 12:00). For an exact time, add a free cron-job.org job at 12:00 Asia/Ho_Chi_Minh:
- `POST https://api.github.com/repos/<owner>/layoff-lottery/actions/workflows/daily.yml/dispatches`
- headers `Authorization: Bearer <token>`, `Accept: application/vnd.github+json`; body `{"ref":"main"}`
- token: a fine-grained PAT for this repo only, permission Actions: read and write. Keep it only on cron-job.org.

Missed a day (GitHub sometimes drops a scheduled run)? Run the `daily card` workflow by hand with
`date` set to that day, or `python daily.py --date=YYYY-MM-DD`.

Local: `python -m unittest` · `python daily.py --dry-run`

`test_web.py` drives `docs/index.html` in Chrome against fixture cards. It needs `pip install playwright`
and is skipped without it; CI always runs it.
