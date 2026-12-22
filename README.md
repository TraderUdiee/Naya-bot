# Naya

Naya is a private Telegram assistant bot that lets one leader run a multi-group learning community from a single chat. She was built for [Evolve](https://real-evolve-legit.netlify.app), a free community in Nigeria with four class groups: Forex Trading, Automations, Personal Development and Academic Orientation.

The leader talks to Naya like a secretary. She drafts in the leader's voice, the leader approves, and only then does anything go out. Students only ever hear from "Leader".

## What Naya does

- **Announcements, assignments and follow-ups:** drafts them from a rough brief, revises on request, and posts to one group or all four, with optional pinning. Follow-ups go out as replies to an earlier post.
- **Google Classroom:** posts announcements to the Stream and assignments to Classwork (with title and due date) through a companion webhook service called Alpha.
- **Class schedule and reminders:** reads the class day and time out of an announcement, then reminds the group 24 hours before, 1 hour before and when class goes live.
- **Cancel and reschedule:** drafts a gentle notice, updates the schedule and stops old reminders.
- **Group control:** locks or opens any group's chat.
- **Memory:** keeps a running summary of past chats, saves facts the leader asks her to remember, logs every post she makes, and restores an unfinished session after a restart.
- **Owner-only:** every command and button is locked to one Telegram user ID.
- **Model fallback:** if the main model fails, a backup model takes over automatically.

## Tech stack

- Python and [python-telegram-bot](https://python-telegram-bot.org) (v21+)
- Supabase (Postgres) for memory, post log, class schedule and session state
- OpenRouter for the language models (Claude Haiku as the main model, Gemini Flash Lite as backup)
- Flask for a tiny keep-alive endpoint so an uptime monitor can ping the service
- Hosted on Render

## Configuration

Set these as environment variables. Never commit them.

| Variable | Purpose |
|---|---|
| `TELEGRAM_TOKEN` | Bot token from @BotFather |
| `OWNER_ID` | Telegram user ID of the only person Naya obeys |
| `OPENROUTER_KEY` | OpenRouter API key |
| `SUPABASE_URL`, `SUPABASE_KEY` | Supabase project credentials |
| `ALPHA_URL`, `ALPHA_SECRET` | Optional. Enables Google Classroom posting |
| `NAYA_MODEL`, `NAYA_BACKUP_MODEL` | Optional. Override the default models |
| `GROUP_FX`, `GROUP_AU`, `GROUP_PD`, `GROUP_AC` | Optional. Override the group chat IDs in the code |

Supabase tables used: `naya_messages`, `naya_summary`, `naya_notes`, `naya_posts`, `naya_state`, `naya_classes`.

## Run it

```
pip install -r requirements.txt
python main.py
```

To adapt Naya for your own community, edit the `PROGRAMS` block at the top of the file with your own groups and brand names.

## Roadmap

Naya is one of three planned bots for Evolve: a group moderator and a paid AI study assistant come next. Planned for Naya: a 1-on-1 booking flow and attendance reports.

## Status

Pre-launch. Live on Telegram and ready for the first cohort.

## License

MIT. See [LICENSE](LICENSE).
