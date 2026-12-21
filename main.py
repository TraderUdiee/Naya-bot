import os
import re
import json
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

MAIN_MODEL = 'anthropic/claude-haiku-5.5'
BACKUP_MODEL = 'google/gemini-2.5-flash-lite'
API_URL = 'https://openrouter.ai/api/v1/chat/completions'
HISTORY_LIMIT = 10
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
    'Never claim you posted anything to a group during normal chat. '
    'Posting only happens when the Leader uses the /announce or /assignment commands, '
    'picks a group, and taps a Post button. If the Leader asks you to remember something, '
    'tell them to start the message with the word "remember".'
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

# ---------- Memory in Supabase ----------
def load_history():
    res = (
        supabase.table('naya_messages')
        .select('role,content')
        .order('id', desc=True)
        .limit(HISTORY_LIMIT)
        .execute()
    )
    rows = list(reversed(res.data))
    return [{'role': r['role'], 'content': r['content']} for r in rows]

def save_message(role, content):
    supabase.table('naya_messages').insert({'role': role, 'content': clean(content)}).execute()

def load_notes():
    res = supabase.table('naya_notes').select('note').order('id').execute()
    return [r['note'] for r in res.data]

def save_note(note):
    supabase.table('naya_notes').insert({'note': clean(note)}).execute()

def chat_reply(user_text):
    notes = load_notes()
    system = CHAT_SYSTEM + date_context()
    if notes:
        system += ' Facts the Leader asked you to remember: ' + ' | '.join(notes)
    history = load_history()
    messages = [{'role': 'system', 'content': system}] + history + [{'role': 'user', 'content': user_text}]
    reply = ask(messages)
    save_message('user', user_text)
    save_message('assistant', reply)
    return reply

def make_post(mode, history, codes):
    system = style_rules(codes) + SUFFIXES.get(mode, SUFFIXES['announce']) + date_context()
    notes = load_notes()
    if notes:
        system += ' Facts about the class: ' + ' | '.join(notes)
    return ask([{'role': 'system', 'content': system}] + history)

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
        '"title" (short text), "starts_at" (Lagos local time as YYYY-MM-DDTHH:MM on a 24 hour clock), '
        '"venue" (text or null). '
        'Resolve day names like Thursday or words like tomorrow to the NEXT matching date counted from now. '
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
        'title': clean(str(data.get('title') or 'Class'))[:120],
        'starts_at': parse_start(data['starts_at']),
        'venue': clean(str(data['venue'])) if data.get('venue') else None,
    }

def extract_new_time(text):
    now = datetime.now(LAGOS)
    system = (
        f'Right now it is {now.strftime("%A %Y-%m-%d %H:%M")} in Lagos, Nigeria (Africa/Lagos). '
        'Find the new class start time in the message. Reply with ONLY a JSON object: '
        '{"starts_at": "YYYY-MM-DDTHH:MM"} in Lagos local time on a 24 hour clock. '
        'Resolve day names to the NEXT matching date counted from now. 9pm means 21:00. '
        'If there is no clear day and time, reply with exactly: NONE'
    )
    raw = ask([
        {'role': 'system', 'content': system},
        {'role': 'user', 'content': text},
    ], max_tokens=100)
    print('New time raw reply:', raw[:200])
    match = re.search(r'\{.*\}', raw, re.S)
    if not match:
        return None
    return parse_start(json.loads(match.group(0))['starts_at'])

def extract_assignment(post_text, leader_words=''):
    now = datetime.now(LAGOS)
    system = (
        'You read an assignment post and the Leader\'s own words, and find its title and its deadline. '
        f'Right now it is {now.strftime("%A %Y-%m-%d %H:%M")} in Lagos, Nigeria (Africa/Lagos). '
        'Reply with ONLY a JSON object and nothing else, with keys: '
        '"title" (a short plain title of under 80 characters, no emoji, no quotation marks), '
        '"due_at" (the deadline in Lagos local time as YYYY-MM-DDTHH:MM on a 24 hour clock, or null if there is no deadline). '
        'Resolve day names and words like tomorrow to the NEXT matching date counted from now. '
        'If a deadline has a day but no time, use 23:59. 9pm means 21:00.'
    )
    user = f'Assignment post:\n{post_text}\n\nLeader\'s own words:\n{leader_words}'
    raw = ask([
        {'role': 'system', 'content': system},
        {'role': 'user', 'content': user},
    ], max_tokens=300)
    print('Assignment raw reply:', raw[:300])
    match = re.search(r'\{.*\}', raw, re.S)
    if not match:
        return None
    data = json.loads(match.group(0))
    title = clean(str(data.get('title') or '')).strip()[:100] or 'Assignment'
    due = None
    if data.get('due_at'):
        try:
            due = parse_start(data['due_at'])
        except ValueError:
            due = None
    return {'title': title, 'due': due}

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
    rows = [[
        InlineKeyboardButton('Post to group', callback_data='post'),
        InlineKeyboardButton('Post and pin', callback_data='postpin'),
    ]]
    if mode == 'announce':
        rows.append([InlineKeyboardButton('Post and set reminders', callback_data='postremind')])
    if mode in ('announce', 'assignment'):
        place = 'Classwork' if mode == 'assignment' else 'Classroom'
        rows.append([
            InlineKeyboardButton(f'Group and {place}', callback_data='postboth'),
            InlineKeyboardButton(f'{place} only', callback_data='postclass'),
        ])
    if mode == 'announce':
        rows.append([InlineKeyboardButton('Group, Classroom and reminders', callback_data='postbothremind')])
    if mode == 'reschedule':
        rows.append([InlineKeyboardButton('Post, pin and set reminders', callback_data='postreschedule')])
    if mode in ('cancel', 'reschedule'):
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

def post_to_classroom(text, codes, kind='announcement', title=None, due=None):
    """Sends the post to Alpha, who posts it on Google Classroom.
    kind 'announcement' goes to the Stream, kind 'assignment' goes to Classwork.
    Returns a dict like {'FX': 'ok', 'AU': 'error: ...'}."""
    if not ALPHA_URL or not ALPHA_SECRET:
        raise RuntimeError('Alpha is not set up yet. ALPHA_URL and ALPHA_SECRET are missing on Render.')
    payload = {'secret': ALPHA_SECRET, 'programs': list(codes), 'text': text}
    if kind == 'assignment':
        payload['type'] = 'assignment'
        payload['title'] = title or 'Assignment'
        if due:
            payload['dueUtc'] = due.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M')
    res = requests.post(ALPHA_URL, json=payload, timeout=90)
    try:
        data = res.json()
    except Exception:
        raise RuntimeError(f'Alpha gave an unreadable answer (status {res.status_code}).')
    if not isinstance(data, dict):
        raise RuntimeError('Alpha gave an unreadable answer.')
    if data.get('error') and not data.get('results'):
        raise RuntimeError('Alpha said: ' + str(data['error'])[:100])
    return data.get('results') or {}

async def classroom_post(text, codes, kind='announcement', title=None, due=None):
    """Never raises. Returns {code: 'ok' or a short problem text} for every code."""
    try:
        raw = await asyncio.to_thread(post_to_classroom, text, codes, kind, title, due)
    except RuntimeError as err:
        print('Classroom error:', repr(err))
        return {c: str(err)[:140] for c in codes}
    except Exception as err:
        print('Classroom error:', repr(err))
        return {c: f'I could not reach Alpha ({type(err).__name__}).' for c in codes}
    return {c: raw.get(c, 'no answer from Alpha for this group') for c in codes}

def class_report_lines(results, codes, label='Classroom'):
    lines = []
    for c in codes:
        name = PROGRAMS[c]['name']
        value = results.get(c)
        if value == 'ok':
            lines.append(f'📚 {label}, {name}: posted')
        else:
            lines.append(f'❌ {label}, {name}: {str(value or "no answer from Alpha")[:140]}')
    return '\n'.join(lines)

def stash_retry(text, codes, kind='announcement', title=None, due=None):
    token = uuid.uuid4().hex[:8]
    RETRY_STORE[token] = {'text': text, 'codes': list(codes), 'kind': kind, 'title': title, 'due': due}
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

# ---------- Classwork assignment confirm card ----------
def cw_card_text(pending, codes):
    if pending['due']:
        due = fmt_local(pending['due']) + ' (Lagos time)'
        if pending['due'] <= datetime.now(LAGOS):
            due += '\n⚠️ That time has already passed. Tap Change due date if it is wrong.'
    else:
        due = 'No due date'
    where = 'Telegram groups and Classroom Classwork' if pending['to_group'] else 'Classroom Classwork only'
    return (
        'Here is what I will create on Classroom, Leader:\n\n'
        f'📝 Title: {pending["title"]}\n'
        f'⏰ Due: {due}\n'
        f'👥 For: {label_for(codes)}\n'
        f'📌 Where: {where}\n'
        '📎 Students get a Turn in button. Marked out of 100 points.\n\n'
        'Should I go ahead?'
    )

def cw_buttons():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton('Confirm and post', callback_data='cwgo')],
        [
            InlineKeyboardButton('Change due date', callback_data='cwdue'),
            InlineKeyboardButton('Cancel', callback_data='cwno'),
        ],
    ])

async def send_cw_card(message, context):
    pending = context.user_data.get('pending_cw')
    codes = context.user_data.get('target')
    await message.reply_text(cw_card_text(pending, codes), reply_markup=cw_buttons())

# ---------- Commands ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update) or not in_private(update):
        return
    context.user_data.clear()
    await update.message.reply_text(
        'Hey Leader, Naya reporting for duty. We can just chat, or use the menu: '
        '/announce for announcements, /assignment for assignments, '
        '/classes to see or change scheduled classes, and /group to lock or open a group. '
        'I will always ask which group you mean.'
    )

async def announce(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update) or not in_private(update):
        return
    context.user_data.clear()
    context.user_data['pending_cmd'] = 'announce'
    await update.message.reply_text('Which group is this announcement going to, Leader?', reply_markup=group_picker())

async def assignment(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update) or not in_private(update):
        return
    context.user_data.clear()
    context.user_data['pending_cmd'] = 'assignment'
    await update.message.reply_text('Which group is this assignment going to, Leader?', reply_markup=group_picker())

async def group_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update) or not in_private(update):
        return
    context.user_data.clear()
    context.user_data['pending_cmd'] = 'group'
    await update.message.reply_text('Which group do you want to lock or open, Leader?', reply_markup=group_picker())

async def exit_mode(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update) or not in_private(update):
        return
    context.user_data.clear()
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
    mode = context.user_data.get('mode')

    if context.user_data.get('awaiting_due') and context.user_data.get('pending_cw'):
        if text.lower().strip(' .!') in ('no due date', 'none', 'no deadline', 'no'):
            context.user_data['pending_cw']['due'] = None
            context.user_data.pop('awaiting_due', None)
            await send_cw_card(update.message, context)
            return
        try:
            new_due = await asyncio.to_thread(extract_new_time, text)
        except Exception as err:
            print('Due date error:', err)
            new_due = None
        if not new_due:
            await update.message.reply_text(
                'I could not catch that. Tell me the day and time again, like "Sunday at 8pm", or say "no due date".'
            )
            return
        if new_due <= datetime.now(LAGOS):
            await update.message.reply_text('That time is already in the past. Give me a future day and time.')
            return
        context.user_data['pending_cw']['due'] = new_due
        context.user_data.pop('awaiting_due', None)
        await send_cw_card(update.message, context)
        return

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
            f'New date and time: {fmt_local(new_start)} Lagos time.'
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
        await update.message.reply_text(with_prompt(post, codes), reply_markup=draft_buttons(mode))
        return

    if text.lower().startswith('remember'):
        note = text[8:].lstrip(' :,-')
        if note:
            try:
                await asyncio.to_thread(save_note, note)
                await update.message.reply_text('Got it, I have saved that and I will remember it.')
            except Exception as err:
                print('Note error:', err)
                await update.message.reply_text('I could not save that just now. Please try again.')
            return

    try:
        reply = await asyncio.to_thread(chat_reply, text)
    except Exception as err:
        print('Chat error:', err)
        await update.message.reply_text('Both of my models failed just now. Please try again in a minute.')
        return
    await update.message.reply_text(reply)

# ---------- Buttons ----------
async def handle_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query.from_user or query.from_user.id != OWNER_ID:
        await query.answer()
        return
    await query.answer()
    data = query.data

    try:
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
        context.user_data.pop('group_target', None)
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
        context.user_data.clear()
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
        context.user_data.clear()
        context.user_data['mode'] = 'reschedule_wait'
        context.user_data['old_class'] = row
        context.user_data['target'] = [code]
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
        context.user_data.clear()
        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text(
            f'All set, Leader. I saved {info["title"]} for {fmt_local(info["starts_at"])} Lagos time '
            f'in {label_for(codes)}. I will remind them a day before, an hour before, and when class goes live.'
        )
        return

    if data == 'skipclass':
        context.user_data.clear()
        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text('No problem, no reminders for that one. Anything else?')
        return

    if data == 'skipnotice':
        context.user_data.clear()
        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text('Okay, I have not told the group anything. The old class stays cancelled.')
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
        kind = item.get('kind', 'announcement')
        label = 'Classwork' if kind == 'assignment' else 'Classroom'
        class_results = await classroom_post(
            item['text'], item['codes'], kind, item.get('title'), item.get('due')
        )
        failed = [c for c in item['codes'] if class_results.get(c) != 'ok']
        await query.message.reply_text(
            'Here is what happened on Classroom:\n' + class_report_lines(class_results, item['codes'], label)
        )
        if failed:
            await offer_retry(query, stash_retry(item['text'], failed, kind, item.get('title'), item.get('due')))
        return

    draft = context.user_data.get('draft')
    if data == 'cancel' or not draft:
        context.user_data.clear()
        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text('Cancelled, nothing was posted. Back to normal chat.')
        return

    # ----- Classwork assignment: read the details and ask to confirm -----
    if data in ('postboth', 'postclass') and context.user_data.get('mode') == 'assignment':
        codes = context.user_data.get('target')
        if not codes:
            await query.message.reply_text('I lost which group this was for, so I posted nothing. Please start again.')
            return
        thread = context.user_data.get('thread') or []
        leader_words = '\n'.join(m['content'] for m in thread if m['role'] == 'user')
        try:
            info = await asyncio.to_thread(extract_assignment, draft, leader_words)
        except Exception as err:
            print('Assignment extract error:', repr(err))
            info = None
        if not info:
            info = {'title': 'Assignment', 'due': None}
        await query.edit_message_reply_markup(reply_markup=None)
        context.user_data['pending_cw'] = {
            'title': info['title'], 'due': info['due'], 'to_group': data == 'postboth',
        }
        context.user_data.pop('awaiting_due', None)
        await send_cw_card(query.message, context)
        return

    if data == 'cwdue':
        if not context.user_data.get('pending_cw'):
            await query.message.reply_text('I lost those details. Please tap the assignment button again.')
            return
        await query.edit_message_reply_markup(reply_markup=None)
        context.user_data['awaiting_due'] = True
        await query.message.reply_text(
            'Sure, Leader. Tell me the new due day and time, like "Sunday at 8pm". Or say "no due date".'
        )
        return

    if data == 'cwno':
        context.user_data.pop('pending_cw', None)
        context.user_data.pop('awaiting_due', None)
        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text(
            'Okay, nothing was posted. Tell me what to change in the draft, or /exit to leave this mode.'
        )
        return

    if data == 'cwgo':
        pending = context.user_data.get('pending_cw')
        codes = context.user_data.get('target')
        if not pending or not codes:
            await query.message.reply_text('I lost those details. Please tap the assignment button again.')
            return
        await query.edit_message_reply_markup(reply_markup=None)
        report = ''
        ok_codes = []
        if pending['to_group']:
            results = await post_to_groups(context, draft, False, codes)
            ok_codes = [r['code'] for r in results if r['ok']]
            report = report_lines(results, False)
        class_results = await classroom_post(
            draft, codes, 'assignment', pending['title'], pending['due']
        )
        class_ok = [c for c in codes if class_results.get(c) == 'ok']
        class_failed = [c for c in codes if class_results.get(c) != 'ok']
        class_report = class_report_lines(class_results, codes, 'Classwork')
        report = (report + '\n' + class_report) if report else class_report
        if not ok_codes and not class_ok:
            await query.message.reply_text('I could not post that, Leader. Nothing went out:\n' + report)
            await send_cw_card(query.message, context)
            return
        retry_token = (
            stash_retry(draft, class_failed, 'assignment', pending['title'], pending['due'])
            if class_failed else None
        )
        context.user_data.clear()
        await query.message.reply_text('Done, Leader. Here is what happened:\n' + report + '\n\nAnything else?')
        await offer_retry(query, retry_token)
        return

    # ----- Posting -----
    if data in ('post', 'postpin', 'postremind', 'postreschedule', 'postboth', 'postbothremind', 'postclass'):
        codes = context.user_data.get('target')
        if not codes:
            await query.message.reply_text('I lost which group this was for, so I posted nothing. Please start again.')
            return
        pin = data in ('postpin', 'postreschedule')
        to_class = data in ('postboth', 'postbothremind', 'postclass')
        to_group = data != 'postclass'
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
        if not ok_codes and not class_ok:
            await query.message.reply_text(
                'I could not post that, Leader. Nothing went out:\n' + report
            )
            return
        await query.edit_message_reply_markup(reply_markup=None)
        retry_token = stash_retry(draft, class_failed) if class_failed else None

        if data in ('post', 'postpin', 'postboth', 'postclass'):
            context.user_data.clear()
            await query.message.reply_text('Done, Leader. Here is what happened:\n' + report + '\n\nAnything else?')
            await offer_retry(query, retry_token)
            return

        if data == 'postreschedule':
            new_start = context.user_data.get('new_start')
            old = context.user_data.get('old_class')
            context.user_data.clear()
            if not new_start or not old:
                await query.message.reply_text(
                    'The notice is posted, but I lost the new time, so no reminders were set.\n' + report
                )
                return
            await asyncio.to_thread(cancel_class, old['id'])
            await asyncio.to_thread(save_class, {
                'title': old['title'],
                'starts_at': new_start,
                'venue': old.get('venue'),
            }, row_code(old))
            await query.message.reply_text(
                'Done, Leader. Here is what happened:\n' + report + '\n\n'
                f'The old class is cancelled, and I saved the new one for {fmt_local(new_start)} Lagos time. '
                'I will remind everyone a day before, an hour before, and when class goes live.'
            )
            return

        if not ok_codes:
            context.user_data.clear()
            await query.message.reply_text(
                'Posted on Classroom, Leader:\n' + report + '\n\n'
                'Nothing went to Telegram, so I set no reminders.'
            )
            await offer_retry(query, retry_token)
            return

        # postremind: read the class time out of the announcement
        thread = context.user_data.get('thread') or []
        leader_words = '\n'.join(m['content'] for m in thread if m['role'] == 'user')
        try:
            info = await asyncio.to_thread(extract_class, draft, leader_words)
        except Exception as err:
            print('Extract error:', repr(err))
            info = None
        context.user_data.clear()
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
