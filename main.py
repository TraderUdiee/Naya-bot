import os
import re
import json
import random
import asyncio
import threading
import uuid
import requests
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from flask import Flask
from supabase import create_client
from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup, ChatPermissions,
    BotCommand,
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, ContextTypes, filters,
)

TOKEN = os.environ['TELEGRAM_TOKEN']
OWNER_ID = int(os.environ['OWNER_ID'])
OPENROUTER_KEY = os.environ['OPENROUTER_KEY']
SUPABASE_URL = os.environ['SUPABASE_URL']
SUPABASE_KEY = os.environ['SUPABASE_KEY']
# Alpha posts to Google Classroom. Both are set in Render. Without them, Telegram posting still works.
ALPHA_URL = os.environ.get('ALPHA_URL', '')
ALPHA_SECRET = os.environ.get('ALPHA_SECRET', '')

# Change these two in Render (no GitHub edit needed) to switch models.
MAIN_MODEL = os.environ.get('NAYA_MODEL') or 'anthropic/claude-haiku-5.5'
BACKUP_MODEL = os.environ.get('NAYA_BACKUP_MODEL') or 'google/gemini-2.5-flash-lite'
API_URL = 'https://openrouter.ai/api/v1/chat/completions'
HISTORY_LIMIT = 30      # chat messages kept word for word
SUMMARY_BATCH = 20      # when this many extra pile up, older ones are folded into the summary
LAGOS = ZoneInfo('Africa/Lagos')

# The four class groups. These are the same group IDs Emre uses.
PROGRAMS = {
    'FX': {
        'name': 'Forex Trading',
        'brand': 'Evolve Trading Community',
        'about': 'a forex trading class',
        'group': -1003763486637,
    },
    'AU': {
        'name': 'Automations',
        'brand': 'Evolve Automations',
        'about': 'an automations class',
        'group': -1005991587099,
    },
    'PD': {
        'name': 'Personal Development',
        'brand': 'Evolve Personal Development',
        'about': 'a personal development class',
        'group': -1005616994850,
    },
    'AC': {
        'name': 'Academic Orientation',
        'brand': 'Evolve Academic Orientation',
        'about': 'an academic orientation class',
        'group': -1005726740161,
    },
}
# Optional: a Render variable such as GROUP_FX can override a group ID above.
for _code in PROGRAMS:
    _env = os.environ.get('GROUP_' + _code)
    if _env:
        PROGRAMS[_code]['group'] = int(_env)

supabase = create_client(SUPABASE_URL, SUPABASE_KEY)

CHAT_SYSTEM = (
    'You are Naya, the personal assistant and class captain of Evolve, a community run by the user. '
    'Evolve has four class groups: Evolve Trading Community (forex), Evolve Personal Development, '
    'Evolve Automations and Evolve Academic Orientation. '
    'In this private chat you may call the user "Leader" or "Udiee", '
    'switching naturally, whichever feels right in the moment, the way a friendly colleague would. '
    'Sound warm, relaxed and a little playful, not robotic. Keep replies fairly short, '
    'but chat like a real person: react to what they say, add a touch of personality, '
    'and never answer with only a dry one-liner unless the question is tiny. '
    'Below you are given what you remember from earlier chats, the current class schedule and the posts '
    'you recently made to the groups. Use them to answer questions and to stay in context. '
    'Never make up posts or classes that are not listed there. '
    'Never claim you posted anything to a group during normal chat. '
    'Posting only happens when the Leader uses the /announce or /assignment commands, '
    'picks a group, and taps a Post button. '
    'You cannot edit or delete a message that is already in a group. If the Leader wants a correction, '
    'offer to draft a corrected post with /announce. '
    'If the Leader asks you to remember something, tell them to start the message with "remember" or "note that".'
)

# ---------- Group helpers ----------
def label_for(codes):
    if len(codes) == len(PROGRAMS):
        return 'all four groups'
    return ', '.join(PROGRAMS[c]['name'] for c in codes)

def brand_for(codes):
    if len(codes) == 1:
        return PROGRAMS[codes[0]]['brand']
    return 'Evolve'

def about_for(codes):
    if len(codes) == 1:
        return PROGRAMS[codes[0]]['about']
    return 'a community of classes'

def row_code(row):
    code = row.get('program') or 'FX'
    return code if code in PROGRAMS else 'FX'

def style_rules(codes):
    brand = brand_for(codes)
    return (
        f'You write for the {brand} group, {about_for(codes)}. '
        'The group only ever hears from "Leader". Never write the name Udiee in a group post. '
        'Plain text only, no markdown symbols like asterisks or hashtags. '
        'Never start a line with a dot, dash or bullet character. Start detail lines with a fitting emoji instead. '
        'Never invent times, links, venues, prices, reasons or tasks you were not given. '
        'Tidy the Leader\'s wording instead of copying it word for word. For the venue write only the place, '
        'for example "Telegram live call", never "Here on Telegram live call". '
        'For a class or meeting time, "by 9pm" from the Leader means it starts at 9pm, so write 9pm without the word "by". '
        'For deadlines keep "by". '
        'Dates are different: always work them out from the calendar you are given and write the weekday with the full date. '
        'Every post follows this order: first the structured lines, then ONE short warm line of your own '
        'speaking to the students, then the sign-off. '
        'The sign-off is one line that starts with a short warm closing phrase that fits the post '
        f'and ends with "Leader, {brand}". '
        'Vary the closing phrase every time, for example: See you in class! / Show up ready to learn. / '
        'Proud of you all. / Let us make it count. / Much love. '
        'If the Leader gives you their own word for the students, use it in the closing phrase, '
        f'for example "Much love, your Leader, {brand}". '
        'If the Leader asks you to change the draft, apply exactly that change to the previous draft '
        'and reply with the full updated post only. '
        'Reply with the post text only, no commentary and no questions inside the post.'
    )

SUFFIXES = {
    'announce': (
        ' This is an announcement. DEFAULT FORMAT unless the Leader asks for plain text or another style: '
        'the first line must start with an emoji followed by a short heading in capitals, '
        'then short lines each starting with a fitting emoji, '
        'for example a calendar for the day, a clock for the time, a pin for the venue, a note for the topic, '
        'and a light bulb for extra details. Only include lines you have details for. Keep it short and well spaced.'
    ),
    'assignment': (
        ' This is an assignment post. If the Leader gives a relative deadline like "5 days from now", '
        'work it out from the calendar and write the weekday and full date. '
        'DEFAULT FORMAT unless told otherwise: start with an emoji and the heading ASSIGNMENT in capitals, '
        'then lines each starting with a fitting emoji for the task, the deadline, and how to submit. '
        'Submissions are made on Google Classroom, so mention that in the how to submit line unless told otherwise. '
        'Keep the task wording clear and easy to follow.'
    ),
    'cancel': (
        ' This is a class cancellation notice. The first message gives the cancelled class details. '
        'Later messages from the Leader give the reason and maybe a new date. '
        'Never invent a reason. If the Leader says there is no reason, do not mention one. '
        'Sound like a calm, soft-spoken receptionist: sincerely apologetic, kind and respectful, '
        'for example "We are so sorry for the inconvenience and thank you for understanding." '
        'DEFAULT FORMAT: start with the emoji ❌ and the heading CLASS CANCELLED in capitals. '
        'Use the ❌ emoji only on that heading. Then lines each starting with a different fitting emoji '
        'for the class, its date and time, the reason if given, and the new date if given.'
    ),
    'reschedule': (
        ' This is a class rescheduled notice. The first message gives the old class details and the new day and time. '
        'Sound like a calm, soft-spoken receptionist: apologetic for the change, kind and respectful. '
        'Never invent a reason. Only mention a reason if the Leader gave one. '
        'DEFAULT FORMAT: start with the emoji 🔄 and the heading CLASS RESCHEDULED in capitals. '
        'Then lines each starting with a fitting emoji showing the class, the old date and time with the word '
        '"was", and the new date and time with the word "now", and the venue if known.'
    ),
}

CLOSERS = [
    'See you in class!',
    'Show up ready to learn.',
    'Proud of you all.',
    'Let us make it count.',
    'Much love.',
]
DEFAULT_EMOJI = {'announce': '📢', 'assignment': '📝', 'cancel': '❌', 'reschedule': '🔄'}

NOTE_PREFIXES = sorted([
    'please remember', "don't forget that", 'do not forget that', 'keep in mind that',
    'remember that', 'keep in mind', "don't forget", 'note that', 'remember', 'note:',
], key=len, reverse=True)

# ---------- Tiny web server so UptimeRobot can keep Render awake ----------
web = Flask(__name__)

@web.route('/')
def home():
    return 'Naya is awake'

def run_web():
    port = int(os.environ.get('PORT', '10000'))
    web.run(host='0.0.0.0', port=port)

# ---------- Text cleaning ----------
def clean(text):
    text = text.encode('utf-8', 'ignore').decode('utf-8', 'ignore')
    return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', text)

def finalize_post(mode, text, codes, plain=False):
    """Code-side safety net: no bullet dots, an emoji heading, and the sign-off always present."""
    text = clean(text).strip()
    text = re.sub(r'(?m)^[ \t]*[.\u2022\u00b7\-*][ \t]+', '', text)
    text = re.sub(r'\n{3,}', '\n\n', text).strip()
    lines = text.split('\n')
    if not plain and lines and lines[0].strip() and lines[0].strip()[0].isalnum():
        lines[0] = DEFAULT_EMOJI.get(mode, '📢') + ' ' + lines[0].strip()
    text = '\n'.join(lines)
    signoff = f'Leader, {brand_for(codes)}'
    if signoff not in text:
        text = text.rstrip() + '\n\n' + random.choice(CLOSERS) + ' ' + signoff
    return text

def tidy_title(title):
    t = clean(str(title or 'Class')).strip().strip('"\'')
    t = re.sub(r'\s*:\s*|\s+[\u2013\u2014-]\s+', ' ', t)
    t = ' '.join(w[:1].upper() + w[1:] for w in t.split())
    return (t or 'Class')[:120]

# ---------- Today's date and calendar, so Naya always knows ----------
def date_context():
    now = datetime.now(LAGOS)
    days = []
    for i in range(1, 15):
        d = now + timedelta(days=i)
        label = 'tomorrow' if i == 1 else f'{i} days from now'
        days.append(f'{label} = ' + d.strftime('%A %d %B').replace(' 0', ' '))
    today = now.strftime('%A %d %B %Y').replace(' 0', ' ')
    return (
        f' TODAY IS {today}, and the time in Lagos, Nigeria is {now.strftime("%H:%M")}. '
        'Calendar: ' + '; '.join(days) + '. '
        'Always use this calendar to work out dates, and read the exact entry instead of counting in your head. '
        'When the Leader gives a day name like Monday, it means the next one in the calendar. '
        'When the Leader says tomorrow, or a number of days from now, use the matching entry. '
        'Whenever you mention a day in a post, write the weekday together with the date, '
        'for example Monday 21 December. '
        'Never ask the Leader for the date, and never write placeholders like "date to be confirmed".'
    )

# ---------- AI with automatic backup ----------
def ask_model(model, messages, max_tokens=700):
    res = requests.post(
        API_URL,
        headers={'Authorization': f'Bearer {OPENROUTER_KEY}'},
        json={'model': model, 'messages': messages, 'max_tokens': max_tokens},
        timeout=60,
    )
    if res.status_code != 200:
        print('Model error body:', model, res.text[:200])
        raise RuntimeError(f'{model} failed: {res.status_code}')
    text = res.json()['choices'][0]['message']['content'].strip()
    if not text:
        raise RuntimeError(f'{model} returned nothing')
    return text

def ask(messages, max_tokens=700):
    try:
        return ask_model(MAIN_MODEL, messages, max_tokens)
    except Exception as err:
        print('Main model failed, using backup:', err)
        return ask_model(BACKUP_MODEL, messages, max_tokens)

# ---------- Memory in Supabase: chat, summary, notes, post log, schedule ----------
def load_summary_row():
    res = supabase.table('naya_summary').select('summary,upto_id').eq('id', 1).limit(1).execute()
    if res.data:
        return res.data[0]
    return {'summary': '', 'upto_id': 0}

def load_history(upto_id):
    res = (
        supabase.table('naya_messages')
        .select('role,content')
        .gt('id', upto_id)
        .order('id', desc=True)
        .limit(HISTORY_LIMIT + SUMMARY_BATCH + 10)
        .execute()
    )
    rows = list(reversed(res.data))
    while rows and rows[0]['role'] == 'assistant':
        rows.pop(0)
    return [{'role': r['role'], 'content': r['content']} for r in rows]

def save_message(role, content):
    supabase.table('naya_messages').insert({'role': role, 'content': clean(content)}).execute()

def load_notes():
    res = supabase.table('naya_notes').select('note').order('id').execute()
    return [r['note'] for r in res.data]

def save_note(note):
    supabase.table('naya_notes').insert({'note': clean(note)}).execute()

def log_post(kind, codes, text, pinned, classroom):
    supabase.table('naya_posts').insert({
        'kind': kind or 'post',
        'groups': ','.join(codes),
        'content': clean(text),
        'pinned': bool(pinned),
        'classroom': bool(classroom),
    }).execute()

def format_recent_posts(n=6):
    res = supabase.table('naya_posts').select('kind,groups,content,created_at').order('id', desc=True).limit(n).execute()
    lines = []
    for r in res.data:
        names = ', '.join(PROGRAMS[c]['name'] for c in str(r['groups']).split(',') if c in PROGRAMS)
        when = fmt_local(parse_ts(r['created_at']))
        body = ' '.join(str(r['content']).split())[:280]
        lines.append(f'[{when}] {r["kind"]} to {names}: {body}')
    return ' || '.join(lines)

def format_schedule():
    rows = upcoming_classes()
    return '; '.join(
        f'{PROGRAMS[row_code(r)]["name"]}: {r["title"]} on {fmt_local(parse_ts(r["starts_at"]))}'
        for r in rows
    )

def chat_reply(user_text):
    summary_row = load_summary_row()
    notes = load_notes()
    system = CHAT_SYSTEM + date_context()
    if summary_row['summary']:
        system += ' WHAT YOU REMEMBER FROM EARLIER CHATS: ' + summary_row['summary']
    if notes:
        system += ' FACTS THE LEADER ASKED YOU TO REMEMBER: ' + ' | '.join(notes)
    try:
        sched = format_schedule()
    except Exception as err:
        print('Schedule context error:', repr(err))
        sched = ''
    system += ' CURRENT CLASS SCHEDULE: ' + (sched or 'nothing is scheduled.')
    try:
        posts = format_recent_posts()
    except Exception as err:
        print('Posts context error:', repr(err))
        posts = ''
    system += ' RECENT POSTS YOU MADE, NEWEST FIRST: ' + (posts or 'none yet.')
    history = load_history(summary_row['upto_id'])
    messages = [{'role': 'system', 'content': system}] + history + [{'role': 'user', 'content': user_text}]
    reply = ask(messages)
    save_message('user', user_text)
    save_message('assistant', reply)
    return reply

def maybe_summarize():
    """Folds older chat into a running summary so nothing important is lost and the prompt stays small."""
    cur = load_summary_row()
    res = (
        supabase.table('naya_messages')
        .select('id,role,content')
        .gt('id', cur['upto_id'])
        .order('id')
        .limit(500)
        .execute()
    )
    rows = res.data
    if len(rows) <= HISTORY_LIMIT + SUMMARY_BATCH:
        return
    old = rows[:-HISTORY_LIMIT]
    transcript = '\n'.join(
        f'{"Leader" if r["role"] == "user" else "Naya"}: {str(r["content"])[:500]}' for r in old
    )
    system = (
        'You keep a running memory for Naya, the assistant of Udiee, who runs the Evolve community. '
        'Update the memory summary using the new conversation. Keep lasting facts, decisions, preferences, '
        'plans, names and unfinished tasks. Drop small talk and anything that is no longer true. '
        'Plain text, under 250 words. Reply with the updated summary only.'
    )
    user = f'CURRENT SUMMARY:\n{cur["summary"] or "(empty)"}\n\nNEW CONVERSATION:\n{transcript}'
    new_summary = ask([
        {'role': 'system', 'content': system},
        {'role': 'user', 'content': user},
    ], max_tokens=700)
    supabase.table('naya_summary').upsert({
        'id': 1,
        'summary': clean(new_summary)[:6000],
        'upto_id': old[-1]['id'],
        'updated_at': datetime.now(timezone.utc).isoformat(),
    }).execute()

BG_TASKS = set()

async def summarize_later():
    try:
        await asyncio.to_thread(maybe_summarize)
    except Exception as err:
        print('Summary error:', repr(err))

def make_post(mode, history, codes):
    system = style_rules(codes) + SUFFIXES.get(mode, SUFFIXES['announce']) + date_context()
    notes = load_notes()
    if notes:
        system += ' Facts about the class: ' + ' | '.join(notes)
    raw = ask([{'role': 'system', 'content': system}] + history)
    said = ' '.join(m['content'].lower() for m in history if m['role'] == 'user')
    plain = any(p in said for p in ('no emoji', 'no emojis', 'without emoji', 'without emojis', 'plain text'))
    return finalize_post(mode, raw, codes, plain)

# ---------- Drafting session saved in Postgres, so a restart cannot wipe it ----------
STATE_KEYS = (
    'mode', 'thread', 'target', 'draft', 'new_start', 'old_class',
    'pending_class', 'pending_targets', 'group_target', 'pending_cmd',
)

def to_json(value):
    if isinstance(value, datetime):
        return {'__dt__': value.isoformat()}
    if isinstance(value, dict):
        return {k: to_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_json(v) for v in value]
    return value

def from_json(value):
    if isinstance(value, dict):
        if set(value.keys()) == {'__dt__'}:
            return datetime.fromisoformat(value['__dt__'])
        return {k: from_json(v) for k, v in value.items()}
    if isinstance(value, list):
        return [from_json(v) for v in value]
    return value

def save_state_sync(data):
    supabase.table('naya_state').upsert({
        'key': 'owner_session',
        'value': data,
        'updated_at': datetime.now(timezone.utc).isoformat(),
    }).execute()

def load_state_sync():
    res = supabase.table('naya_state').select('value').eq('key', 'owner_session').limit(1).execute()
    return res.data[0]['value'] if res.data else {}

def delete_state_sync():
    supabase.table('naya_state').delete().eq('key', 'owner_session').execute()

async def persist(context):
    data = {k: to_json(context.user_data[k]) for k in STATE_KEYS if k in context.user_data}
    try:
        await asyncio.to_thread(save_state_sync, data)
    except Exception as err:
        print('State save error:', repr(err))

async def reset(context):
    context.user_data.clear()
    try:
        await asyncio.to_thread(delete_state_sync)
    except Exception as err:
        print('State clear error:', repr(err))

async def restore(context):
    """After a restart, reload the unfinished draft from Postgres. Runs once per start."""
    if context.application.bot_data.get('restored'):
        return
    context.application.bot_data['restored'] = True
    if context.user_data:
        return
    try:
        data = await asyncio.to_thread(load_state_sync)
    except Exception as err:
        print('State load error:', repr(err))
        return
    for k, v in (data or {}).items():
        if k in STATE_KEYS:
            context.user_data[k] = from_json(v)

# ---------- Class schedule ----------
def parse_start(value):
    value = str(value).strip().replace(' ', 'T')
    for fmt in ('%Y-%m-%dT%H:%M:%S', '%Y-%m-%dT%H:%M'):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=LAGOS)
        except ValueError:
            continue
    raise ValueError(f'Could not read the time: {value}')

def extract_class(post_text, leader_words=''):
    now = datetime.now(LAGOS)
    system = (
        'You read a class announcement and the Leader\'s own words, and find when the class starts. '
        f'Right now it is {now.strftime("%A %Y-%m-%d %H:%M")} in Lagos, Nigeria (Africa/Lagos). '
        'Reply with ONLY a JSON object and nothing else, with keys: '
        '"title" (a short clean title in Title Case such as "First Class Orientation", no colons or dashes), '
        '"starts_at" (Lagos local time as YYYY-MM-DDTHH:MM on a 24 hour clock), '
        '"venue" (just the place, for example "Telegram live call", or null). '
        'The announcement always gives a weekday with a day number and month, so use those for the exact date. '
        '10pm means 22:00. '
        'Only if there is truly no day or no time anywhere, reply with exactly: NONE'
    )
    user = f'Announcement:\n{post_text}\n\nLeader\'s own words:\n{leader_words}'
    raw = ask([
        {'role': 'system', 'content': system},
        {'role': 'user', 'content': user},
    ], max_tokens=300)
    print('Extract raw reply:', raw[:300])
    match = re.search(r'\{.*\}', raw, re.S)
    if not match:
        return None
    data = json.loads(match.group(0))
    return {
        'title': tidy_title(data.get('title')),
        'starts_at': parse_start(data['starts_at']),
        'venue': clean(str(data['venue']))[:120] if data.get('venue') else None,
    }

def extract_new_time(text):
    now = datetime.now(LAGOS)
    system = (
        f'Right now it is {now.strftime("%A %Y-%m-%d %H:%M")} in Lagos, Nigeria (Africa/Lagos). '
        + date_context() +
        ' Find the new class start time in the message. Reply with ONLY a JSON object: '
        '{"starts_at": "YYYY-MM-DDTHH:MM"} in Lagos local time on a 24 hour clock. '
        'Use the calendar to resolve day names and words like tomorrow. 9pm means 21:00. '
        'If there is no clear day and time, reply with exactly: NONE'
    )
    raw = ask([
        {'role': 'system', 'content': system},
        {'role': 'user', 'content': text},
    ], max_tokens=200)
    print('New time raw reply:', raw[:200])
    match = re.search(r'\{.*\}', raw, re.S)
    if not match:
        return None
    return parse_start(json.loads(match.group(0))['starts_at'])

def extract_notice_time(notice):
    """Reads the NEW date and time out of the final rescheduled notice, so the schedule matches what students read."""
    now = datetime.now(LAGOS)
    system = (
        f'Right now it is {now.strftime("%A %Y-%m-%d %H:%M")} in Lagos, Nigeria (Africa/Lagos). '
        'This is a class rescheduled notice. It shows an old date and time and a new date and time. '
        'Find the NEW date and time, the one marked "now" or "new", not the old one. '
        'The notice gives a weekday with a day number and month, so use those for the exact date. '
        'Reply with ONLY a JSON object: {"starts_at": "YYYY-MM-DDTHH:MM"} in Lagos local time on a 24 hour clock. '
        'If you cannot find a new date and time, reply with exactly: NONE'
    )
    raw = ask([
        {'role': 'system', 'content': system},
        {'role': 'user', 'content': notice},
    ], max_tokens=200)
    print('Notice time raw reply:', raw[:200])
    match = re.search(r'\{.*\}', raw, re.S)
    if not match:
        return None
    return parse_start(json.loads(match.group(0))['starts_at'])

def save_class(info, code):
    supabase.table('naya_classes').insert({
        'title': info['title'],
        'starts_at': info['starts_at'].astimezone(timezone.utc).isoformat(),
        'venue': info['venue'],
        'program': code,
    }).execute()

def upcoming_classes():
    res = (
        supabase.table('naya_classes')
        .select('*')
        .eq('cancelled', False)
        .gte('starts_at', (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat())
        .order('starts_at')
        .execute()
    )
    return res.data

def get_class(class_id):
    res = supabase.table('naya_classes').select('*').eq('id', class_id).limit(1).execute()
    return res.data[0] if res.data else None

def cancel_class(class_id):
    supabase.table('naya_classes').update({'cancelled': True}).eq('id', class_id).execute()

def mark(class_id, field):
    supabase.table('naya_classes').update({field: True}).eq('id', class_id).execute()

def parse_ts(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(timezone.utc)

def fmt_local(dt):
    return dt.astimezone(LAGOS).strftime('%A %d %B, %I:%M %p').replace(' 0', ' ')

def reminder_text(kind, row):
    start = parse_ts(row['starts_at'])
    brand = PROGRAMS[row_code(row)]['brand']
    lines = []
    if kind == 'day':
        lines.append('⏰ CLASS TOMORROW')
    elif kind == 'hour':
        lines.append('⏰ CLASS STARTS IN 1 HOUR')
    else:
        lines.append('🔴 CLASS IS LIVE')
    lines.append('')
    lines.append(f'📚 {row["title"]}')
    lines.append(f'📅 {fmt_local(start)}')
    if row.get('venue'):
        lines.append(f'📍 {row["venue"]}')
    lines.append('')
    if kind == 'day':
        lines.append('Get your notes ready, see you tomorrow!')
    elif kind == 'hour':
        lines.append('One hour to go. Settle in and bring your questions!')
    else:
        lines.append('Join the voice chat in the group now. We are starting!')
    lines.append(f'Leader, {brand}')
    return '\n'.join(lines)

async def reminder_loop(app):
    while True:
        try:
            rows = await asyncio.to_thread(upcoming_classes)
            now = datetime.now(timezone.utc)
            for row in rows:
                start = parse_ts(row['starts_at'])
                group = PROGRAMS[row_code(row)]['group']
                if not row['live_sent'] and start <= now <= start + timedelta(minutes=30):
                    await app.bot.send_message(chat_id=group, text=reminder_text('live', row))
                    await asyncio.to_thread(mark, row['id'], 'live_sent')
                    continue
                if not row['remind_hour'] and start - timedelta(hours=1) <= now < start:
                    await app.bot.send_message(chat_id=group, text=reminder_text('hour', row))
                    await asyncio.to_thread(mark, row['id'], 'remind_hour')
                    continue
                if (not row['remind_day'] and start - timedelta(hours=24) <= now
                        < start - timedelta(hours=1)):
                    await app.bot.send_message(chat_id=group, text=reminder_text('day', row))
                    await asyncio.to_thread(mark, row['id'], 'remind_day')
        except Exception as err:
            print('Reminder loop error:', err)
        await asyncio.sleep(60)

# ---------- Telegram helpers ----------
def is_owner(update):
    return update.effective_user and update.effective_user.id == OWNER_ID

def in_private(update):
    return update.effective_chat and update.effective_chat.type == 'private'

def group_picker():
    codes = list(PROGRAMS)
    rows = [
        [InlineKeyboardButton(PROGRAMS[c]['name'], callback_data='tgt:' + c) for c in codes[:2]],
        [InlineKeyboardButton(PROGRAMS[c]['name'], callback_data='tgt:' + c) for c in codes[2:]],
        [InlineKeyboardButton('All groups', callback_data='tgt:ALL')],
    ]
    return InlineKeyboardMarkup(rows)

def draft_buttons(mode):
    if mode == 'reschedule':
        return InlineKeyboardMarkup([
            [InlineKeyboardButton('Post, pin and set reminders', callback_data='postreschedule')],
            [InlineKeyboardButton('Reschedule quietly, no notice', callback_data='quietresched')],
            [InlineKeyboardButton('Cancel', callback_data='cancel')],
        ])
    rows = [[
        InlineKeyboardButton('Post to group', callback_data='post'),
        InlineKeyboardButton('Post and pin', callback_data='postpin'),
    ]]
    if mode == 'announce':
        rows.append([InlineKeyboardButton('Post and set reminders', callback_data='postremind')])
    if mode in ('announce', 'assignment'):
        rows.append([
            InlineKeyboardButton('Group and Classroom', callback_data='postboth'),
            InlineKeyboardButton('Classroom only', callback_data='postclass'),
        ])
    if mode == 'announce':
        rows.append([InlineKeyboardButton('Group, Classroom and reminders', callback_data='postbothremind')])
    if mode == 'cancel':
        rows.append([InlineKeyboardButton("Don't notify group", callback_data='skipnotice')])
    else:
        rows.append([InlineKeyboardButton('Cancel', callback_data='cancel')])
    return InlineKeyboardMarkup(rows)

def with_prompt(post, codes):
    return (
        f'For: {label_for(codes)}\n\n' + post +
        '\n\nDo you have a word for the students, Leader? Tell me and I will add it. '
        'Or tell me anything else to change, or tap a button. /exit leaves this mode.'
    )

async def post_to_groups(context, text, pin, codes):
    results = []
    for code in codes:
        item = {'code': code, 'ok': False, 'pinned': False}
        group = PROGRAMS[code]['group']
        try:
            sent = await context.bot.send_message(chat_id=group, text=text)
            item['ok'] = True
        except Exception as err:
            print('Post error:', code, repr(err))
            results.append(item)
            continue
        if pin:
            try:
                await context.bot.pin_chat_message(chat_id=group, message_id=sent.message_id)
                item['pinned'] = True
            except Exception as err:
                print('Pin error:', code, repr(err))
        results.append(item)
    return results

def report_lines(results, pin):
    lines = []
    for r in results:
        name = PROGRAMS[r['code']]['name']
        if not r['ok']:
            lines.append(f'❌ {name}: I could not post there. Check that I am an admin in that group.')
        elif pin and r['pinned']:
            lines.append(f'✅ {name}: posted and pinned')
        elif pin:
            lines.append(f'✅ {name}: posted, but I could not pin it. Switch on Pin Messages in my admin rights there.')
        else:
            lines.append(f'✅ {name}: posted')
    return '\n'.join(lines)

# ---------- Classroom, through Alpha ----------
RETRY_STORE = {}

def post_to_classroom(text, codes):
    """Sends the post to Alpha, who posts it on Google Classroom.
    Returns a dict like {'FX': 'ok', 'AU': 'error: ...'}."""
    if not ALPHA_URL or not ALPHA_SECRET:
        raise RuntimeError('Alpha is not set up yet. ALPHA_URL and ALPHA_SECRET are missing on Render.')
    res = requests.post(
        ALPHA_URL,
        json={'secret': ALPHA_SECRET, 'programs': list(codes), 'text': text},
        timeout=90,
    )
    try:
        data = res.json()
    except Exception:
        raise RuntimeError(f'Alpha gave an unreadable answer (status {res.status_code}).')
    if not isinstance(data, dict):
        raise RuntimeError('Alpha gave an unreadable answer.')
    if data.get('error') and not data.get('results'):
        raise RuntimeError('Alpha said: ' + str(data['error'])[:100])
    return data.get('results') or {}

async def classroom_post(text, codes):
    """Never raises. Returns {code: 'ok' or a short problem text} for every code."""
    try:
        raw = await asyncio.to_thread(post_to_classroom, text, codes)
    except RuntimeError as err:
        print('Classroom error:', repr(err))
        return {c: str(err)[:140] for c in codes}
    except Exception as err:
        print('Classroom error:', repr(err))
        return {c: f'I could not reach Alpha ({type(err).__name__}).' for c in codes}
    return {c: raw.get(c, 'no answer from Alpha for this group') for c in codes}

def class_report_lines(results, codes):
    lines = []
    for c in codes:
        name = PROGRAMS[c]['name']
        value = results.get(c)
        if value == 'ok':
            lines.append(f'📚 Classroom, {name}: posted')
        else:
            lines.append(f'❌ Classroom, {name}: {str(value or "no answer from Alpha")[:140]}')
    return '\n'.join(lines)

def stash_retry(text, codes):
    token = uuid.uuid4().hex[:8]
    RETRY_STORE[token] = {'text': text, 'codes': list(codes)}
    while len(RETRY_STORE) > 20:
        RETRY_STORE.pop(next(iter(RETRY_STORE)))
    return token

async def offer_retry(query, token):
    if not token:
        return
    buttons = InlineKeyboardMarkup([[
        InlineKeyboardButton('Retry Classroom', callback_data='retry:' + token),
    ]])
    await query.message.reply_text(
        'Classroom did not take the post for some groups. '
        'Check Classroom first, and tap retry only if it is not there.',
        reply_markup=buttons,
    )

# ---------- Commands ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update) or not in_private(update):
        return
    await reset(context)
    await update.message.reply_text(
        'Hey Leader, Naya reporting for duty. We can just chat, or use the menu: '
        '/announce for announcements, /assignment for assignments, '
        '/classes to see or change scheduled classes, and /group to lock or open a group. '
        'I will always ask which group you mean.'
    )

async def announce(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update) or not in_private(update):
        return
    await reset(context)
    context.user_data['pending_cmd'] = 'announce'
    await persist(context)
    await update.message.reply_text('Which group is this announcement going to, Leader?', reply_markup=group_picker())

async def assignment(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update) or not in_private(update):
        return
    await reset(context)
    context.user_data['pending_cmd'] = 'assignment'
    await persist(context)
    await update.message.reply_text('Which group is this assignment going to, Leader?', reply_markup=group_picker())

async def group_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update) or not in_private(update):
        return
    await reset(context)
    context.user_data['pending_cmd'] = 'group'
    await persist(context)
    await update.message.reply_text('Which group do you want to lock or open, Leader?', reply_markup=group_picker())

async def exit_mode(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update) or not in_private(update):
        return
    await reset(context)
    await update.message.reply_text('All good, we are back to normal chat. What is next?')

async def classes_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update) or not in_private(update):
        return
    try:
        rows = await asyncio.to_thread(upcoming_classes)
    except Exception as err:
        print('Classes error:', err)
        await update.message.reply_text('I could not read the schedule just now. Please try again in a moment.')
        return
    if not rows:
        await update.message.reply_text('Nothing on the schedule right now, Leader.')
        return
    for row in rows:
        start = parse_ts(row['starts_at'])
        name = PROGRAMS[row_code(row)]['name']
        text = f'👥 {name}\n📚 {row["title"]}\n📅 {fmt_local(start)}'
        if row.get('venue'):
            text += f'\n📍 {row["venue"]}'
        buttons = InlineKeyboardMarkup([[
            InlineKeyboardButton('Reschedule', callback_data=f'resched:{row["id"]}'),
            InlineKeyboardButton('Cancel this class', callback_data=f'cancelclass:{row["id"]}'),
        ]])
        await update.message.reply_text(text, reply_markup=buttons)

# ---------- Text messages ----------
async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update) or not in_private(update):
        return
    text = clean((update.message.text or '').strip())
    if not text:
        return
    await restore(context)
    mode = context.user_data.get('mode')

    if context.user_data.get('pending_cmd') and not mode:
        await update.message.reply_text('Tap a group in the buttons above first, Leader. Or /exit to cancel.')
        return

    if mode == 'reschedule_wait':
        codes = context.user_data.get('target')
        try:
            new_start = await asyncio.to_thread(extract_new_time, text)
        except Exception as err:
            print('New time error:', err)
            new_start = None
        if not new_start:
            await update.message.reply_text(
                'I could not catch the new day and time. Tell me again, like "Monday at 9pm".'
            )
            return
        if new_start <= datetime.now(LAGOS):
            await update.message.reply_text('That time is already in the past. Give me a future day and time.')
            return
        row = context.user_data['old_class']
        old_start = parse_ts(row['starts_at'])
        details = (
            f'Class rescheduled. Title: {row["title"]}. '
            f'Old date and time: {fmt_local(old_start)} Lagos time. '
            f'New date and time: {fmt_local(new_start)} Lagos time. '
            f'Reason and extra words from the Leader: {text}'
        )
        if row.get('venue'):
            details += f' Venue: {row["venue"]}.'
        context.user_data['new_start'] = new_start
        context.user_data['mode'] = 'reschedule'
        context.user_data['thread'] = [{'role': 'user', 'content': details}]
        await update.message.reply_text('Got it, drafting the notice...')
        try:
            post = await asyncio.to_thread(make_post, 'reschedule', context.user_data['thread'], codes)
        except Exception as err:
            print('Draft error:', err)
            await update.message.reply_text('Both of my models failed just now. Please send the time again in a minute.')
            context.user_data['mode'] = 'reschedule_wait'
            return
        context.user_data['thread'].append({'role': 'assistant', 'content': post})
        context.user_data['draft'] = post
        await persist(context)
        await update.message.reply_text(with_prompt(post, codes), reply_markup=draft_buttons('reschedule'))
        return

    if mode in ('announce', 'assignment', 'cancel', 'reschedule'):
        codes = context.user_data.get('target')
        if not codes:
            await update.message.reply_text('I lost which group this is for. Please start again with /announce or /assignment.')
            return
        thread = context.user_data.setdefault('thread', [])
        thread.append({'role': 'user', 'content': text})
        await update.message.reply_text('On it, drafting...')
        try:
            post = await asyncio.to_thread(make_post, mode, thread, codes)
        except Exception as err:
            print('Draft error:', err)
            thread.pop()
            await update.message.reply_text('Both of my models failed just now. Please try again in a minute.')
            return
        thread.append({'role': 'assistant', 'content': post})
        context.user_data['draft'] = post
        await persist(context)
        await update.message.reply_text(with_prompt(post, codes), reply_markup=draft_buttons(mode))
        return

    low = text.lower()
    if not text.rstrip().endswith('?'):
        for prefix in NOTE_PREFIXES:
            if low.startswith(prefix):
                note = text[len(prefix):].lstrip(' :,-').strip()
                if note:
                    try:
                        await asyncio.to_thread(save_note, note)
                        await update.message.reply_text('Got it, I have saved that and I will remember it.')
                    except Exception as err:
                        print('Note error:', err)
                        await update.message.reply_text('I could not save that just now. Please try again.')
                    return
                break

    try:
        reply = await asyncio.to_thread(chat_reply, text)
    except Exception as err:
        print('Chat error:', err)
        await update.message.reply_text('Both of my models failed just now. Please try again in a minute.')
        return
    await update.message.reply_text(reply)
    task = asyncio.create_task(summarize_later())
    BG_TASKS.add(task)
    task.add_done_callback(BG_TASKS.discard)

# ---------- Buttons ----------
async def handle_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query.from_user or query.from_user.id != OWNER_ID:
        await query.answer()
        return
    await query.answer()
    data = query.data

    try:
        await restore(context)
        await handle_button_inner(query, context, data)
    except Exception as err:
        print('Button error:', repr(err))
        try:
            await query.message.reply_text(
                'Something went wrong on my side, Leader. Please check the group to see what went through, '
                'and tell me what you saw so we can fix it.'
            )
        except Exception:
            pass

async def handle_button_inner(query, context, data):
    # ----- Group chosen -----
    if data.startswith('tgt:'):
        pick = data[4:]
        cmd = context.user_data.get('pending_cmd')
        if not cmd:
            await query.message.reply_text('That choice expired. Use /announce, /assignment or /group again.')
            return
        if pick == 'ALL':
            codes = list(PROGRAMS)
        elif pick in PROGRAMS:
            codes = [pick]
        else:
            return
        context.user_data.pop('pending_cmd', None)
        await query.edit_message_reply_markup(reply_markup=None)
        if cmd == 'group':
            context.user_data['group_target'] = codes
            await persist(context)
            buttons = InlineKeyboardMarkup([[
                InlineKeyboardButton('Lock group', callback_data='lock'),
                InlineKeyboardButton('Open group', callback_data='open'),
            ]])
            await query.message.reply_text(
                f'Got it, {label_for(codes)}. Lock it or open it?', reply_markup=buttons
            )
            return
        context.user_data['mode'] = cmd
        context.user_data['thread'] = []
        context.user_data['target'] = codes
        await persist(context)
        if cmd == 'announce':
            await query.message.reply_text(
                f'Announcement for {label_for(codes)}. What are we telling them, Leader? '
                'Give me the details, and you can ask me to tweak the draft as many times as you like.'
            )
        else:
            await query.message.reply_text(
                f'Assignment for {label_for(codes)}. Tell me the task, the deadline and how they should submit, '
                'and I will draft it.'
            )
        return

    # ----- Lock or open -----
    if data in ('lock', 'open'):
        codes = context.user_data.get('group_target')
        if not codes:
            await query.message.reply_text('That choice expired. Use /group again.')
            return
        if data == 'lock':
            perms = ChatPermissions(can_send_messages=False)
        else:
            perms = ChatPermissions(
                can_send_messages=True,
                can_send_audios=True,
                can_send_documents=True,
                can_send_photos=True,
                can_send_videos=True,
                can_send_video_notes=True,
                can_send_voice_notes=True,
                can_send_polls=True,
                can_send_other_messages=True,
                can_add_web_page_previews=True,
            )
        lines = []
        any_ok = False
        for code in codes:
            name = PROGRAMS[code]['name']
            try:
                await context.bot.set_chat_permissions(chat_id=PROGRAMS[code]['group'], permissions=perms)
                lines.append(f'✅ {name}')
                any_ok = True
            except Exception as err:
                print('Group error:', code, repr(err))
                lines.append(f'❌ {name}: I could not change it. Check that I am an admin there with Ban Users.')
        await query.edit_message_reply_markup(reply_markup=None)
        await reset(context)
        head = 'Done, Leader. Locked, so only admins can post now:' if data == 'lock' else 'Done, Leader. Opened, so everyone can chat:'
        if not any_ok:
            head = 'That did not work, Leader:'
        await query.message.reply_text(head + '\n' + '\n'.join(lines))
        return

    # ----- Cancel a class -----
    if data.startswith('cancelclass:'):
        class_id = int(data.split(':')[1])
        row = await asyncio.to_thread(get_class, class_id)
        await asyncio.to_thread(cancel_class, class_id)
        await query.edit_message_reply_markup(reply_markup=None)
        await reset(context)
        if not row:
            await query.message.reply_text('Done. The class is cancelled and its reminders are stopped.')
            return
        code = row_code(row)
        start = parse_ts(row['starts_at'])
        details = (
            f'Class cancelled. Group: {PROGRAMS[code]["name"]}. Title: {row["title"]}. '
            f'Date and time: {fmt_local(start)} Lagos time.'
        )
        if row.get('venue'):
            details += f' Venue: {row["venue"]}.'
        context.user_data['mode'] = 'cancel'
        context.user_data['thread'] = [{'role': 'user', 'content': details}]
        context.user_data['target'] = [code]
        await persist(context)
        await query.message.reply_text(
            f'Done, Leader. The {PROGRAMS[code]["name"]} class is cancelled and all its reminders are stopped. '
            'Do you want me to tell the group? Send me the reason or a new date and I will draft a gentle notice. '
            'Say "no reason" for a plain one, or tap /exit if you would rather tell them nothing.'
        )
        return

    # ----- Reschedule a class -----
    if data.startswith('resched:'):
        class_id = int(data.split(':')[1])
        row = await asyncio.to_thread(get_class, class_id)
        await query.edit_message_reply_markup(reply_markup=None)
        if not row:
            await query.message.reply_text('I could not find that class. Try /classes again.')
            return
        code = row_code(row)
        await reset(context)
        context.user_data['mode'] = 'reschedule_wait'
        context.user_data['old_class'] = row
        context.user_data['target'] = [code]
        await persist(context)
        await query.message.reply_text(
            f'Sure thing, Leader. When is the new {PROGRAMS[code]["name"]} class? '
            'Tell me the day and time, like "Monday at 9pm". '
            'Add a reason too if you want it in the notice.'
        )
        return

    # ----- Save reminders for a posted class -----
    if data == 'saveclass':
        info = context.user_data.get('pending_class')
        codes = context.user_data.get('pending_targets')
        if not info or not codes:
            await query.message.reply_text('I lost the class details. Please run /announce again.')
            return
        for code in codes:
            await asyncio.to_thread(save_class, info, code)
        await reset(context)
        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text(
            f'All set, Leader. I saved {info["title"]} for {fmt_local(info["starts_at"])} Lagos time '
            f'in {label_for(codes)}. I will remind them a day before, an hour before, and when class goes live.'
        )
        return

    if data == 'skipclass':
        await reset(context)
        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text('No problem, I have not saved any reminders for that one. Anything else?')
        return

    if data == 'skipnotice':
        await reset(context)
        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text('Okay, I have not told the group anything. The class stays cancelled.')
        return

    # ----- Retry Classroom -----
    if data.startswith('retry:'):
        item = RETRY_STORE.pop(data[6:], None)
        await query.edit_message_reply_markup(reply_markup=None)
        if not item:
            await query.message.reply_text(
                'That retry has expired, Leader. Please post to Classroom again from a fresh draft.'
            )
            return
        class_results = await classroom_post(item['text'], item['codes'])
        failed = [c for c in item['codes'] if class_results.get(c) != 'ok']
        await query.message.reply_text(
            'Here is what happened on Classroom:\n' + class_report_lines(class_results, item['codes'])
        )
        if failed:
            await offer_retry(query, stash_retry(item['text'], failed))
        return

    draft = context.user_data.get('draft')
    if data == 'cancel' or not draft:
        await reset(context)
        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text('Cancelled, nothing was posted. Back to normal chat.')
        return

    # ----- Posting -----
    if data in ('post', 'postpin', 'postremind', 'postreschedule', 'postboth', 'postbothremind', 'postclass', 'quietresched'):
        mode = context.user_data.get('mode')
        codes = context.user_data.get('target')
        if not codes:
            await query.message.reply_text('I lost which group this was for, so I posted nothing. Please start again.')
            return
        quiet = data == 'quietresched'
        pin = data in ('postpin', 'postreschedule')
        to_class = data in ('postboth', 'postbothremind', 'postclass')
        to_group = data not in ('postclass', 'quietresched')
        results = await post_to_groups(context, draft, pin, codes) if to_group else []
        ok_codes = [r['code'] for r in results if r['ok']]
        report = report_lines(results, pin) if to_group else ''
        class_ok = []
        class_failed = []
        if to_class:
            class_results = await classroom_post(draft, codes)
            class_ok = [c for c in codes if class_results.get(c) == 'ok']
            class_failed = [c for c in codes if class_results.get(c) != 'ok']
            class_report = class_report_lines(class_results, codes)
            report = (report + '\n' + class_report) if report else class_report
        if not quiet and not ok_codes and not class_ok:
            await query.message.reply_text(
                'I could not post that, Leader. Nothing went out:\n' + report
            )
            return
        await query.edit_message_reply_markup(reply_markup=None)

        if not quiet:
            went = set(ok_codes) | set(class_ok)
            try:
                await asyncio.to_thread(
                    log_post, mode, [c for c in PROGRAMS if c in went], draft,
                    any(r['pinned'] for r in results), bool(class_ok),
                )
            except Exception as err:
                print('Post log error:', repr(err))

        retry_token = stash_retry(draft, class_failed) if class_failed else None

        if data in ('post', 'postpin', 'postboth', 'postclass'):
            await reset(context)
            await query.message.reply_text('Done, Leader. Here is what happened:\n' + report + '\n\nAnything else?')
            await offer_retry(query, retry_token)
            return

        if data in ('postreschedule', 'quietresched'):
            old = context.user_data.get('old_class')
            first_new = context.user_data.get('new_start')
            notice_start = None
            try:
                notice_start = await asyncio.to_thread(extract_notice_time, draft)
            except Exception as err:
                print('Notice time error:', repr(err))
            new_start = notice_start or first_new
            await reset(context)
            if not old or not new_start:
                await query.message.reply_text(
                    ('Your notice is posted:\n' + report + '\n\n' if report else '') +
                    'But I could not work out the new time, so I changed nothing in the schedule. '
                    'Tell me the day and time and I will help.'
                )
                return
            await asyncio.to_thread(cancel_class, old['id'])
            parts = []
            if report:
                parts.append('Done, Leader. Here is what happened:\n' + report)
            else:
                parts.append('Okay, I told nobody in the groups.')
            parts.append('The old class is cancelled and its reminders are stopped.')
            if new_start <= datetime.now(LAGOS):
                parts.append('But the new time has already passed, so I saved no new class.')
                await query.message.reply_text('\n\n'.join(parts))
                return
            if notice_start and first_new and abs((notice_start - first_new).total_seconds()) > 60:
                parts.append(
                    f'Note: I first understood {fmt_local(first_new)}, but the notice says '
                    f'{fmt_local(notice_start)}, so I am using the notice.'
                )
            info = {'title': old['title'], 'starts_at': new_start, 'venue': old.get('venue')}
            context.user_data['pending_class'] = info
            context.user_data['pending_targets'] = [row_code(old)]
            await persist(context)
            summary = f'📚 {info["title"]}\n📅 {fmt_local(info["starts_at"])} (Lagos time)'
            if info['venue']:
                summary += f'\n📍 {info["venue"]}'
            parts.append('Should I save the new time and set reminders?\n\n' + summary)
            buttons = InlineKeyboardMarkup([[
                InlineKeyboardButton('Yes, save it', callback_data='saveclass'),
                InlineKeyboardButton('No', callback_data='skipclass'),
            ]])
            await query.message.reply_text('\n\n'.join(parts), reply_markup=buttons)
            return

        if not ok_codes:
            await reset(context)
            await query.message.reply_text(
                'Posted on Classroom, Leader:\n' + report + '\n\n'
                'Nothing went to Telegram, so I set no reminders.'
            )
            await offer_retry(query, retry_token)
            return

        # postremind / postbothremind: read the class time out of the announcement
        thread = context.user_data.get('thread') or []
        leader_words = '\n'.join(m['content'] for m in thread if m['role'] == 'user')
        try:
            info = await asyncio.to_thread(extract_class, draft, leader_words)
        except Exception as err:
            print('Extract error:', repr(err))
            info = None
        await reset(context)
        if not info:
            await query.message.reply_text(
                'Your announcement is posted:\n' + report + '\n\n'
                'But I could not work out the day and time, so I set no reminders. '
                'Tell me the day and time again and I will help.'
            )
            await offer_retry(query, retry_token)
            return
        if info['starts_at'] <= datetime.now(LAGOS):
            await query.message.reply_text(
                'Your announcement is posted:\n' + report + '\n\n'
                'That time has already passed, so I set no reminders.'
            )
            await offer_retry(query, retry_token)
            return
        context.user_data['pending_class'] = info
        context.user_data['pending_targets'] = ok_codes
        await persist(context)
        buttons = InlineKeyboardMarkup([[
            InlineKeyboardButton('Yes, save it', callback_data='saveclass'),
            InlineKeyboardButton('No', callback_data='skipclass'),
        ]])
        summary = f'📚 {info["title"]}\n📅 {fmt_local(info["starts_at"])} (Lagos time)'
        if info['venue']:
            summary += f'\n📍 {info["venue"]}'
        await query.message.reply_text(
            'Your announcement is posted, Leader:\n' + report + '\n\n'
            f'Should I remind {label_for(ok_codes)} about this class?\n\n' + summary,
            reply_markup=buttons,
        )
        await offer_retry(query, retry_token)

async def after_start(app):
    await app.bot.set_my_commands([
        BotCommand('announce', 'Draft and post an announcement'),
        BotCommand('assignment', 'Draft and post an assignment'),
        BotCommand('classes', 'See, reschedule or cancel classes'),
        BotCommand('group', 'Lock or open a group'),
        BotCommand('exit', 'Leave the current mode'),
    ])
    app.create_task(reminder_loop(app))

def main():
    threading.Thread(target=run_web, daemon=True).start()
    app = Application.builder().token(TOKEN).post_init(after_start).build()
    app.add_handler(CommandHandler('start', start))
    app.add_handler(CommandHandler('announce', announce))
    app.add_handler(CommandHandler('assignment', assignment))
    app.add_handler(CommandHandler('group', group_cmd))
    app.add_handler(CommandHandler('exit', exit_mode))
    app.add_handler(CommandHandler('classes', classes_cmd))
    app.add_handler(CallbackQueryHandler(handle_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.run_polling()

if __name__ == '__main__':
    main()
