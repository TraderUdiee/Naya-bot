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
    BotCommand, ReplyParameters,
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

SESSION_MODES = ('announce', 'assignment', 'cancel', 'reschedule', 'followup')

CLOSERS = [
    'See you in class!',
    'Show up ready to learn.',
    'Proud of you all.',
    'Let us make it count.',
    'Much love.',
]
SOFT_CLOSERS = [
    'Thank you for understanding.',
    'We appreciate your patience.',
    'Thank you, as always.',
]

NOTE_PREFIXES = sorted([
    'please remember', "don't forget that", 'do not forget that', 'keep in mind that',
    'remember that', 'keep in mind', "don't forget", 'note that', 'remember', 'note:',
], key=len, reverse=True)

ACTION_RE = re.compile(r'\[\[ACTION\|(announce|assignment|followup)\|([^|\]]*)\|(.*?)\]\]', re.S)

CHAT_SYSTEM = (
    'You are Naya, the personal assistant and class captain of Evolve, a community run by the user. '
    'Evolve has four class groups: Evolve Trading Community (forex, code FX), Evolve Automations (AU), '
    'Evolve Personal Development (PD) and Evolve Academic Orientation (AC). '
    'In this private chat you may call the user "Leader" or "Udiee", '
    'switching naturally, whichever feels right in the moment, the way a friendly colleague would. '
    'Sound warm, relaxed and a little playful, like a real person and not a robot. Keep replies fairly short, '
    'react to what they say and add a touch of personality, '
    'and never answer with only a dry one-liner unless the question is tiny. '
    'Below you are given what you remember from earlier chats, the class schedule and the posts you recently made. '
    'Use them to answer questions and to stay in context. Never invent posts or classes that are not listed there. '
    'Nothing is ever posted to a group during normal chat. '
    'If the Leader clearly asks you to send something to a group (an announcement, an assignment, or a follow-up '
    'to an earlier post), answer in one short natural sentence, for example that you are on it, '
    'and then add as the very last line a tag in exactly this form: [[ACTION|kind|groups|details]]. '
    'kind is announce, assignment or followup. groups is a comma list of FX, AU, PD, AC, or ALL, '
    'or ? if the Leader did not say which group. details is the Leader\'s request in one line, '
    'with every fact they gave. Do not add the tag for questions or ordinary chat, '
    'and never say that anything has been posted. '
    'You cannot edit or delete a message that is already in a group. If the Leader wants a correction, '
    'offer to draft a corrected post. '
    'If the Leader asks you to remember something, tell them they can start the message with "remember" or "note that".'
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

# ---------- Secretary instructions ----------
def secretary_core(codes):
    brand = brand_for(codes)
    return (
        'You are Naya, the personal secretary of the Leader (Udiee), who runs Evolve, a community with four class groups. '
        f'You are helping the Leader prepare a message for {label_for(codes)} ({about_for(codes)}). '
        'The message goes out in the Leader\'s own voice. The students only ever hear from "Leader", '
        'so never write the name Udiee in it. '
        'Talk to the Leader like a sharp, warm, human secretary: relaxed, natural and brief, never like a form or a machine. '
        'HOW TO REPLY. The very first line of every reply is either MODE: DRAFT or MODE: SAY. '
        'MODE: DRAFT means you are writing or rewriting the message. After it write an optional line starting with NOTE: '
        'holding one or two short, natural sentences to the Leader (what you did, what you assumed, or one question). '
        'Then write a line that says POST: and after it the full message and nothing else. '
        'MODE: SAY means you are only talking to the Leader: answering a question, asking for a missing detail, '
        'or replying to something that is not a change request. After it just write what you would say. '
        'WHAT COUNTS AS WHAT. When the Leader gives details or asks for a change, reply with MODE: DRAFT and change only '
        'what was asked, keeping everything else exactly as it was. '
        'A question or doubt such as "what is this?", a quoted message, a single emoji or a short sigh of frustration '
        'is NOT a change request: reply with MODE: SAY, answer simply and kindly, and ask what to fix. '
        'If the Leader quotes one of your earlier messages, that is what they are talking about. '
        'If something essential is missing (for example the task of an assignment), ask for it with MODE: SAY '
        'instead of guessing. Ask at most one question per reply. '
        'EMOJIS. Write the first draft in clean plain text with no emojis, unless the Leader has already said to use emojis '
        '(in this chat or in a remembered fact), in which case use them. '
        'In the NOTE of that first plain draft, ask whether the Leader wants emojis on this one. '
        'If the Leader says yes, rewrite the same message exactly, adding emojis only where they help carry the information, '
        'for example one on the heading and one on each detail line such as the day, time and place. '
        'If no, keep it plain. Never ask about emojis twice. '
        'After emojis are settled, if the Leader has not given a word for the students, you may ask once whether they have one. '
        'STYLE. Plain text only: no asterisks, hashtags or markdown. Never start a line with a dot, dash or bullet. '
        'Never invent times, links, venues, prices, reasons or tasks you were not given. '
        'Tidy the Leader\'s wording instead of copying it: for a venue write only the place, for example '
        '"Telegram live call", never "Here on Telegram live call". '
        'For a class or meeting time, "by 9pm" means it starts at 9pm. For deadlines keep "by". '
        'Dates are different: work them out from the calendar below and write the weekday with the full date. '
        'Unless the Leader asks for another style, a message has a short heading in capitals, short labelled lines '
        'for the details you have (for example Day, Time, Venue, Topic), then one short warm line of your own to the students, '
        'then the sign-off. The Leader can ask for any other style, length or tone and you follow it. '
        'A simple message such as holiday wishes can just be a short natural message. '
        f'The last line is the sign-off: a short warm closing phrase that fits, then Leader, {brand}. '
        f'For example "See you in class! Leader, {brand}". Vary the closing phrase. '
        'If the Leader gives a word for the students, such as Much love, use it in the closing phrase. '
    )

SUFFIXES = {
    'announce': (
        ' KIND: an announcement. It can be a class notice, a holiday message, a general notice, anything the '
        'Leader wants to tell the group.'
    ),
    'assignment': (
        ' KIND: an assignment. It needs the task, the deadline and how to submit. '
        'If the Leader gives a relative deadline such as "5 days from now", work it out from the calendar and write '
        'the weekday and full date. Submissions are on Google Classroom unless told otherwise, so say so in the '
        'how to submit line. If the task itself is missing, ask for it. Keep the task wording clear and easy to follow.'
    ),
    'cancel': (
        ' KIND: a class cancellation notice. The first message gives the cancelled class details. '
        'Later messages from the Leader give the reason and maybe a new date. '
        'Never invent a reason. If the Leader says there is no reason, do not mention one. '
        'Sound like a calm, soft-spoken receptionist: sincerely apologetic, kind and respectful, '
        'for example "We are so sorry for the inconvenience and thank you for understanding." '
        'Default layout: the heading CLASS CANCELLED in capitals, then labelled lines for the class, its date and time, '
        'the reason if given, and the new date if given. When emojis are on, use the cross emoji only on the heading.'
    ),
    'reschedule': (
        ' KIND: a class rescheduled notice. The first message gives the old class details and the new day and time. '
        'Sound like a calm, soft-spoken receptionist: apologetic for the change, kind and respectful. '
        'Never invent a reason. Only mention a reason if the Leader gave one. '
        'Default layout: the heading CLASS RESCHEDULED in capitals, then labelled lines for the class, '
        'the old date and time marked Was, the new date and time marked Now, and the venue if known.'
    ),
    'followup': (
        ' KIND: a short follow-up about an earlier post. It will be posted as a reply to that post in the group, '
        'so do not repeat the whole post and do not write a big heading. Keep it short, warm, and in the Leader\'s voice, '
        'ending with the sign-off.'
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

def finalize_post(text, codes, mode):
    """Code-side safety net: no bullet dots, no markdown, and the sign-off is always present."""
    text = clean(text).strip()
    text = re.sub(r'(?m)^[ \t]*[.\u2022\u00b7\-*][ \t]+', '', text)
    text = re.sub(r'\*\*|__|`', '', text)
    text = re.sub(r'\n{3,}', '\n\n', text).strip()
    signoff = f'Leader, {brand_for(codes)}'
    if signoff not in text:
        pool = SOFT_CLOSERS if mode in ('cancel', 'reschedule') else CLOSERS
        text = text + '\n\n' + random.choice(pool) + ' ' + signoff
    return text

def tidy_title(title):
    t = clean(str(title or 'Class')).strip().strip('"\'')
    t = re.sub(r'\s*:\s*|\s+[\u2013\u2014-]\s+', ' ', t)
    t = ' '.join(w[:1].upper() + w[1:] for w in t.split())
    return (t or 'Class')[:120]

def first_line(text, n=40):
    for line in str(text).split('\n'):
        s = line.strip()
        if s:
            return s[:n] + ('...' if len(s) > n else '')
    return 'Post'

def with_quote(message, text):
    q = getattr(message, 'reply_to_message', None)
    if q:
        quoted = (q.text or q.caption or '').strip()
        if quoted:
            return '[The Leader is replying to this earlier message: "' + quoted[:700] + '"]\n' + text
    return text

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
def ask_model(model, messages, max_tokens):
    res = requests.post(
        API_URL,
        headers={'Authorization': f'Bearer {OPENROUTER_KEY}'},
        json={'model': model, 'messages': messages, 'max_tokens': max_tokens},
        timeout=90,
    )
    if res.status_code != 200:
        print('Model error:', model, res.status_code, res.text[:200])
        raise RuntimeError(f'{model} failed: {res.status_code}')
    choice = res.json()['choices'][0]
    text = (choice['message'].get('content') or '').strip()
    if not text:
        raise RuntimeError(f'{model} returned nothing')
    return text, choice.get('finish_reason')

def ask_one(model, messages, max_tokens):
    text, finish = ask_model(model, messages, max_tokens)
    if finish == 'length' and max_tokens < 4000:
        print('Reply was cut off, retrying with more room:', model)
        text, finish = ask_model(model, messages, max_tokens * 2)
    return text

def ask(messages, max_tokens=1500):
    try:
        return ask_one(MAIN_MODEL, messages, max_tokens)
    except Exception as err:
        print('Main model failed, using backup:', repr(err))
        return ask_one(BACKUP_MODEL, messages, max_tokens)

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

def log_post(kind, codes, text, pinned, classroom, message_ids=None):
    row = {
        'kind': kind or 'post',
        'groups': ','.join(codes),
        'content': clean(text),
        'pinned': bool(pinned),
        'classroom': bool(classroom),
    }
    if message_ids:
        row['message_ids'] = message_ids
    try:
        supabase.table('naya_posts').insert(row).execute()
    except Exception as err:
        if 'message_ids' in row:
            print('Post log with message ids failed, retrying without:', repr(err))
            row.pop('message_ids')
            supabase.table('naya_posts').insert(row).execute()
        else:
            raise

async def log_posted(kind, text, results, class_codes=()):
    ok = [r for r in results if r.get('ok')]
    went = {r['code'] for r in ok} | set(class_codes)
    if not went:
        return
    mids = {r['code']: r['message_id'] for r in ok if r.get('message_id')}
    try:
        await asyncio.to_thread(
            log_post, kind, [c for c in PROGRAMS if c in went], text,
            any(r.get('pinned') for r in ok), bool(class_codes), mids,
        )
    except Exception as err:
        print('Post log error:', repr(err))

def recent_posts_for(code, limit=10):
    res = (
        supabase.table('naya_posts')
        .select('id,kind,groups,content,message_ids,created_at')
        .in_('kind', ['announce', 'assignment'])
        .order('id', desc=True)
        .limit(80)
        .execute()
    )
    out = []
    for r in res.data:
        mids = r.get('message_ids') or {}
        if mids.get(code):
            out.append(r)
        if len(out) >= limit:
            break
    return out

def get_post_sync(post_id):
    res = supabase.table('naya_posts').select('*').eq('id', post_id).limit(1).execute()
    return res.data[0] if res.data else None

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

def build_context(summary_row=None):
    parts = []
    try:
        if summary_row is None:
            summary_row = load_summary_row()
        if summary_row['summary']:
            parts.append(' WHAT YOU REMEMBER FROM EARLIER CHATS: ' + summary_row['summary'])
    except Exception as err:
        print('Summary context error:', repr(err))
    try:
        notes = load_notes()
        if notes:
            parts.append(' FACTS THE LEADER ASKED YOU TO REMEMBER: ' + ' | '.join(notes))
    except Exception as err:
        print('Notes context error:', repr(err))
    try:
        sched = format_schedule()
    except Exception as err:
        print('Schedule context error:', repr(err))
        sched = ''
    parts.append(' CURRENT CLASS SCHEDULE: ' + (sched or 'nothing is scheduled.'))
    try:
        posts = format_recent_posts()
    except Exception as err:
        print('Posts context error:', repr(err))
        posts = ''
    parts.append(' RECENT POSTS YOU MADE, NEWEST FIRST: ' + (posts or 'none yet.'))
    return ''.join(parts)

def parse_action(raw):
    m = ACTION_RE.search(raw)
    if not m:
        return None
    kind = m.group(1)
    groups = m.group(2).upper().replace(' ', '')
    if 'ALL' in groups:
        codes = list(PROGRAMS)
    else:
        codes = [c for c in groups.split(',') if c in PROGRAMS]
    details = m.group(3).strip() or 'The Leader wants to send something out. Ask what it should say.'
    return kind, codes, details

def chat_reply(user_text):
    summary_row = load_summary_row()
    system = CHAT_SYSTEM + date_context() + build_context(summary_row)
    history = load_history(summary_row['upto_id'])
    messages = [{'role': 'system', 'content': system}] + history + [{'role': 'user', 'content': user_text}]
    raw = ask(messages, max_tokens=900)
    action = parse_action(raw)
    reply = ACTION_RE.sub('', raw).strip()
    save_message('user', user_text)
    save_message('assistant', reply or raw)
    return reply, action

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
    ], max_tokens=900)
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

# ---------- Secretary drafting ----------
def trim_thread(thread, n=16):
    msgs = thread[-n:]
    while msgs and msgs[0]['role'] != 'user':
        msgs = msgs[1:]
    return msgs

def secretary_reply(mode, codes, thread, reply_to=None):
    system = secretary_core(codes) + SUFFIXES.get(mode, SUFFIXES['announce']) + date_context() + build_context()
    if mode == 'followup' and reply_to:
        system += (
            ' THE ORIGINAL POST YOU ARE FOLLOWING UP ON (the students have already read it): '
            + str(reply_to.get('content', ''))[:1500]
        )
    msgs = [{'role': 'system', 'content': system}] + trim_thread(thread)
    return ask(msgs, max_tokens=1500)

def parse_secretary(raw):
    text = (raw or '').strip()
    m = re.match(r'(?is)^\W*MODE:\s*(DRAFT|SAY)\b[ \t]*\n?(.*)$', text)
    if not m:
        if 'Leader, Evolve' in text:
            return 'DRAFT', '', text
        return 'SAY', text, ''
    kind = m.group(1).upper()
    body = m.group(2).strip()
    if kind == 'SAY':
        return 'SAY', body, ''
    pm = re.search(r'(?im)^[ \t]*POST:[ \t]*', body)
    if pm:
        head = body[:pm.start()]
        post = body[pm.end():].strip()
    else:
        if re.match(r'(?is)^\s*NOTE:', body):
            return 'SAY', re.sub(r'(?is)^\s*NOTE:\s*', '', body).strip(), ''
        head = ''
        post = body
    note = re.sub(r'(?is)^\s*NOTE:\s*', '', head).strip()
    return 'DRAFT', note, post

# ---------- Session and settings saved in Postgres, so a restart cannot wipe them ----------
STATE_KEYS = (
    'mode', 'thread', 'target', 'draft', 'draft_msg_id', 'new_start', 'old_class',
    'pending_class', 'pending_targets', 'group_target', 'pending_cmd', 'pending_details',
    'pending_cw', 'awaiting_due', 'reply_to',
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

def load_settings_sync():
    res = supabase.table('naya_state').select('value').eq('key', 'settings').limit(1).execute()
    return res.data[0]['value'] if res.data else {}

def save_settings_sync(data):
    supabase.table('naya_state').upsert({
        'key': 'settings',
        'value': data,
        'updated_at': datetime.now(timezone.utc).isoformat(),
    }).execute()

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
    """After a restart, reload the unfinished session from Postgres. Runs once per start."""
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

async def get_settings(context):
    app_data = context.application.bot_data
    if 'settings' not in app_data:
        try:
            app_data['settings'] = await asyncio.to_thread(load_settings_sync) or {}
        except Exception as err:
            print('Settings load error:', repr(err))
            app_data['settings'] = {}
    return app_data['settings']

async def set_setting(context, key, value):
    settings = await get_settings(context)
    settings[key] = value
    try:
        await asyncio.to_thread(save_settings_sync, settings)
    except Exception as err:
        print('Settings save error:', repr(err))

def react_toggle(text):
    low = text.lower()
    if any(p in low for p in ("stop reacting", "don't react", "do not react", "no more reactions", "stop the reactions")):
        return False
    if 'react' in low and any(p in low for p in ('when you get', 'when you understand', 'when you got', 'my point', 'once you get')):
        return True
    return None

async def maybe_react(message, context):
    """Optional thumbs-up on the Leader's message when an errand is taken. Off unless the Leader turned it on."""
    try:
        settings = await get_settings(context)
        if not settings.get('react') or context.user_data.get('reacted'):
            return
        await message.set_reaction('👍')
        context.user_data['reacted'] = True
    except Exception as err:
        print('Reaction error:', repr(err))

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
        'The announcement gives a weekday with a day number and month, so use those for the exact date. '
        '10pm means 22:00. '
        'Only if there is truly no day or no time anywhere, reply with exactly: NONE'
    )
    user = f'Announcement:\n{post_text}\n\nLeader\'s own words:\n{leader_words}'
    raw = ask([
        {'role': 'system', 'content': system},
        {'role': 'user', 'content': user},
    ], max_tokens=600)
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
        ' Find the new time in the message. Reply with ONLY a JSON object: '
        '{"starts_at": "YYYY-MM-DDTHH:MM"} in Lagos local time on a 24 hour clock. '
        'Use the calendar to resolve day names and words like tomorrow. 9pm means 21:00. '
        'If there is no clear day and time, reply with exactly: NONE'
    )
    raw = ask([
        {'role': 'system', 'content': system},
        {'role': 'user', 'content': text},
    ], max_tokens=500)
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
    ], max_tokens=500)
    print('Notice time raw reply:', raw[:200])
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
        'The post gives a weekday with a day number and month, so use those for the exact date. '
        'If a deadline has a day but no time, use 23:59. 9pm means 21:00.'
    )
    user = f'Assignment post:\n{post_text}\n\nLeader\'s own words:\n{leader_words}'
    raw = ask([
        {'role': 'system', 'content': system},
        {'role': 'user', 'content': user},
    ], max_tokens=600)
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

async def strip(query):
    try:
        await query.edit_message_reply_markup(reply_markup=None)
    except Exception:
        pass

def group_picker(allow_all=True):
    codes = list(PROGRAMS)
    rows = [
        [InlineKeyboardButton(PROGRAMS[c]['name'], callback_data='tgt:' + c) for c in codes[:2]],
        [InlineKeyboardButton(PROGRAMS[c]['name'], callback_data='tgt:' + c) for c in codes[2:]],
    ]
    if allow_all:
        rows.append([InlineKeyboardButton('All groups', callback_data='tgt:ALL')])
    return InlineKeyboardMarkup(rows)

def draft_buttons(mode):
    if mode == 'followup':
        return InlineKeyboardMarkup([
            [InlineKeyboardButton('Post as reply', callback_data='postreply')],
            [InlineKeyboardButton('Cancel', callback_data='cancel')],
        ])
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
        place = 'Classwork' if mode == 'assignment' else 'Classroom'
        rows.append([
            InlineKeyboardButton(f'Group and {place}', callback_data='postboth'),
            InlineKeyboardButton(f'{place} only', callback_data='postclass'),
        ])
    if mode == 'announce':
        rows.append([InlineKeyboardButton('Group, Classroom and reminders', callback_data='postbothremind')])
    if mode == 'cancel':
        rows.append([InlineKeyboardButton("Don't notify group", callback_data='skipnotice')])
    else:
        rows.append([InlineKeyboardButton('Cancel', callback_data='cancel')])
    return InlineKeyboardMarkup(rows)

async def post_to_groups(context, text, pin, codes):
    results = []
    for code in codes:
        item = {'code': code, 'ok': False, 'pinned': False, 'message_id': None}
        group = PROGRAMS[code]['group']
        try:
            sent = await context.bot.send_message(chat_id=group, text=text)
            item['ok'] = True
            item['message_id'] = sent.message_id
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

# ---------- Drafting turn: she either talks back or drafts ----------
async def draft_turn(message, context, user_text, react_to=None):
    mode = context.user_data.get('mode')
    codes = context.user_data.get('target')
    thread = context.user_data.setdefault('thread', [])
    appended = False
    if user_text is not None:
        thread.append({'role': 'user', 'content': user_text})
        appended = True
    try:
        await context.bot.send_chat_action(chat_id=message.chat_id, action='typing')
    except Exception:
        pass
    try:
        raw = await asyncio.to_thread(
            secretary_reply, mode, codes, thread, context.user_data.get('reply_to')
        )
    except Exception as err:
        print('Draft error:', repr(err))
        if appended:
            thread.pop()
        await message.reply_text('I hit a snag and could not draft that, Leader. Please send it again in a minute.')
        return False
    kind, say, post = parse_secretary(raw)
    if kind == 'SAY' or not post:
        said = say or 'Sorry, Leader, could you say that again?'
        thread.append({'role': 'assistant', 'content': 'MODE: SAY\n' + said})
        await persist(context)
        await message.reply_text(said)
        return True
    post = finalize_post(post, codes, mode)
    thread.append({'role': 'assistant', 'content': f'MODE: DRAFT\nNOTE: {say}\nPOST:\n{post}'})
    context.user_data['draft'] = post
    old_id = context.user_data.get('draft_msg_id')
    if old_id:
        try:
            await context.bot.edit_message_reply_markup(
                chat_id=message.chat_id, message_id=old_id, reply_markup=None
            )
        except Exception:
            pass
    if say:
        await message.reply_text(say)
    sent = await message.reply_text(
        f'For: {label_for(codes)}\n\n{post}', reply_markup=draft_buttons(mode)
    )
    context.user_data['draft_msg_id'] = sent.message_id
    await persist(context)
    if react_to is not None and len([m for m in thread if m['role'] == 'assistant']) == 1:
        await maybe_react(react_to, context)
    return True

async def show_followup_list(message, context, code):
    try:
        rows = await asyncio.to_thread(recent_posts_for, code)
    except Exception as err:
        print('Follow-up list error:', repr(err))
        await message.reply_text(
            'I could not read my saved posts just now, Leader. If it keeps happening, '
            'the small database update may not have been run.'
        )
        return
    name = PROGRAMS[code]['name']
    if not rows:
        await message.reply_text(
            f'I do not have any saved {name} posts I can reply to yet, Leader. '
            'Posts I make from now on will show up here.'
        )
        return
    buttons = []
    for r in rows:
        icon = '📝' if r['kind'] == 'assignment' else '📢'
        when = parse_ts(r['created_at']).astimezone(LAGOS).strftime('%d %b')
        label = f'{icon} {first_line(r["content"], 34)} · {when}'
        buttons.append([InlineKeyboardButton(label[:60], callback_data=f'fup:{r["id"]}:{code}')])
    await message.reply_text(
        f'Here are my latest {name} posts, Leader. Which one should I reply to?',
        reply_markup=InlineKeyboardMarkup(buttons),
    )

async def run_action(message, context, action):
    kind, codes, details = action
    await reset(context)
    if kind in ('announce', 'assignment'):
        if codes:
            context.user_data['mode'] = kind
            context.user_data['thread'] = []
            context.user_data['target'] = codes
            await persist(context)
            await maybe_react(message, context)
            await draft_turn(message, context, details, react_to=None)
        else:
            context.user_data['pending_cmd'] = kind
            context.user_data['pending_details'] = details
            await persist(context)
            await message.reply_text('Which group is this for, Leader?', reply_markup=group_picker())
        return
    # follow-up to an earlier post
    context.user_data['pending_details'] = details
    if len(codes) == 1:
        await persist(context)
        await maybe_react(message, context)
        await show_followup_list(message, context, codes[0])
    else:
        context.user_data['pending_cmd'] = 'followup'
        await persist(context)
        await message.reply_text(
            'Which group is the original post in, Leader?', reply_markup=group_picker(allow_all=False)
        )

# ---------- Commands ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update) or not in_private(update):
        return
    await reset(context)
    await update.message.reply_text(
        'Hey Leader, Naya reporting for duty. We can just chat, or use the menu: '
        '/announce for announcements, /assignment for assignments, /followup to reply to an earlier post, '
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

async def followup_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update) or not in_private(update):
        return
    await reset(context)
    context.user_data['pending_cmd'] = 'followup'
    await persist(context)
    await update.message.reply_text(
        'Which group is the original post in, Leader?', reply_markup=group_picker(allow_all=False)
    )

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
    await update.message.reply_text('Alright, Leader, back to normal chat. What is next?')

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
    raw_text = clean((update.message.text or '').strip())
    if not raw_text:
        return
    await restore(context)
    text = with_quote(update.message, raw_text)
    mode = context.user_data.get('mode')

    if context.user_data.get('awaiting_due') and context.user_data.get('pending_cw'):
        if raw_text.lower().strip(' .!') in ('no due date', 'none', 'no deadline', 'no'):
            context.user_data['pending_cw']['due'] = None
            context.user_data.pop('awaiting_due', None)
            await persist(context)
            await send_cw_card(update.message, context)
            return
        try:
            new_due = await asyncio.to_thread(extract_new_time, raw_text)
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
        await persist(context)
        await send_cw_card(update.message, context)
        return

    if context.user_data.get('pending_cmd') and not mode:
        await update.message.reply_text('Tap a group in the buttons above first, Leader. Or /exit to cancel.')
        return

    if mode == 'reschedule_wait':
        codes = context.user_data.get('target')
        try:
            new_start = await asyncio.to_thread(extract_new_time, raw_text)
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
            f'The Leader said: "{raw_text}". Only use a reason if the Leader gave one.'
        )
        if row.get('venue'):
            details += f' Venue: {row["venue"]}.'
        context.user_data['new_start'] = new_start
        context.user_data['mode'] = 'reschedule'
        context.user_data['thread'] = [{'role': 'user', 'content': details}]
        await persist(context)
        ok = await draft_turn(update.message, context, None, react_to=update.message)
        if not ok:
            context.user_data['mode'] = 'reschedule_wait'
            await persist(context)
        return

    if mode in SESSION_MODES:
        codes = context.user_data.get('target')
        if not codes:
            await update.message.reply_text(
                'I lost which group this is for. Please start again with /announce or /assignment.'
            )
            return
        await draft_turn(update.message, context, text, react_to=update.message)
        return

    toggle = react_toggle(raw_text)
    if toggle is not None:
        await set_setting(context, 'react', toggle)
        if toggle:
            await update.message.reply_text(
                'Okay, Leader. I will give your message a quick thumbs-up when I take on an errand.'
            )
        else:
            await update.message.reply_text('Done, Leader. No more reactions from me.')
        return

    low = raw_text.lower()
    if not raw_text.rstrip().endswith('?'):
        for prefix in NOTE_PREFIXES:
            if low.startswith(prefix):
                note = raw_text[len(prefix):].lstrip(' :,-').strip()
                if note:
                    try:
                        await asyncio.to_thread(save_note, note)
                        await maybe_react(update.message, context)
                        await update.message.reply_text('Got it, I have saved that and I will remember it.')
                    except Exception as err:
                        print('Note error:', err)
                        await update.message.reply_text('I could not save that just now. Please try again.')
                    return
                break

    try:
        await context.bot.send_chat_action(chat_id=update.message.chat_id, action='typing')
    except Exception:
        pass
    try:
        reply, action = await asyncio.to_thread(chat_reply, text)
    except Exception as err:
        print('Chat error:', repr(err))
        await update.message.reply_text('Both of my models failed just now. Please try again in a minute.')
        return
    await update.message.reply_text(reply or 'On it, Leader.')
    task = asyncio.create_task(summarize_later())
    BG_TASKS.add(task)
    task.add_done_callback(BG_TASKS.discard)
    if action:
        try:
            await run_action(update.message, context, action)
        except Exception as err:
            print('Action error:', repr(err))
            await update.message.reply_text(
                'I could not start that one, Leader. Please use /announce, /assignment or /followup.'
            )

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
            if cmd == 'followup':
                await query.message.reply_text('Pick one group for a follow-up, Leader.')
                return
            codes = list(PROGRAMS)
        elif pick in PROGRAMS:
            codes = [pick]
        else:
            return
        context.user_data.pop('pending_cmd', None)
        await strip(query)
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
        if cmd == 'followup':
            await persist(context)
            await show_followup_list(query.message, context, codes[0])
            return
        details = context.user_data.pop('pending_details', None)
        context.user_data['mode'] = cmd
        context.user_data['thread'] = []
        context.user_data['target'] = codes
        await persist(context)
        if details:
            await draft_turn(query.message, context, details)
            return
        if cmd == 'announce':
            await query.message.reply_text(
                f'Sure, {label_for(codes)}. What are we telling them, Leader? Give me the details and I will draft it.'
            )
        else:
            await query.message.reply_text(
                f'Sure, {label_for(codes)}. Tell me the task, the deadline and how they should submit, and I will draft it.'
            )
        return

    # ----- Pick an earlier post to reply to -----
    if data.startswith('fup:'):
        parts = data.split(':')
        pid, code = int(parts[1]), parts[2]
        await strip(query)
        details = context.user_data.get('pending_details')
        try:
            row = await asyncio.to_thread(get_post_sync, pid)
        except Exception as err:
            print('Post lookup error:', repr(err))
            row = None
        mid = (row.get('message_ids') or {}).get(code) if row else None
        if not row or not mid:
            await query.message.reply_text('I could not find that post, Leader. Try /followup again.')
            return
        await reset(context)
        preview = first_line(row['content'], 50)
        context.user_data['mode'] = 'followup'
        context.user_data['thread'] = []
        context.user_data['target'] = [code]
        context.user_data['reply_to'] = {
            'code': code,
            'message_id': int(mid),
            'post_id': pid,
            'preview': preview,
            'content': row['content'],
        }
        await persist(context)
        if details:
            await draft_turn(query.message, context, details)
            return
        await query.message.reply_text(
            f'Got it, I will reply to "{preview}" in {PROGRAMS[code]["name"]}. What do you want to tell them, Leader?'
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
        await strip(query)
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
        await strip(query)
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
        await strip(query)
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
        await strip(query)
        await query.message.reply_text(
            f'All set, Leader. I saved {info["title"]} for {fmt_local(info["starts_at"])} Lagos time '
            f'in {label_for(codes)}. I will remind them a day before, an hour before, and when class goes live.'
        )
        return

    if data == 'skipclass':
        await reset(context)
        await strip(query)
        await query.message.reply_text('No problem, I have not saved any reminders for that one. Anything else?')
        return

    if data == 'skipnotice':
        await reset(context)
        await strip(query)
        await query.message.reply_text('Okay, I have not told the group anything. The class stays cancelled.')
        return

    # ----- Retry Classroom -----
    if data.startswith('retry:'):
        item = RETRY_STORE.pop(data[6:], None)
        await strip(query)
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
        await reset(context)
        await strip(query)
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
        await strip(query)
        context.user_data['pending_cw'] = {
            'title': info['title'], 'due': info['due'], 'to_group': data == 'postboth',
        }
        context.user_data.pop('awaiting_due', None)
        await persist(context)
        await send_cw_card(query.message, context)
        return

    if data == 'cwdue':
        if not context.user_data.get('pending_cw'):
            await query.message.reply_text('I lost those details. Please tap the assignment button again.')
            return
        await strip(query)
        context.user_data['awaiting_due'] = True
        await persist(context)
        await query.message.reply_text(
            'Sure, Leader. Tell me the new due day and time, like "Sunday at 8pm". Or say "no due date".'
        )
        return

    if data == 'cwno':
        context.user_data.pop('pending_cw', None)
        context.user_data.pop('awaiting_due', None)
        await persist(context)
        await strip(query)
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
        await strip(query)
        report = ''
        ok_codes = []
        results = []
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
        await log_posted('assignment', draft, results, class_ok)
        retry_token = (
            stash_retry(draft, class_failed, 'assignment', pending['title'], pending['due'])
            if class_failed else None
        )
        await reset(context)
        await query.message.reply_text('Done, Leader.\n\n' + report + '\n\nAnything else?')
        await offer_retry(query, retry_token)
        return

    # ----- Follow-up posted as a reply -----
    if data == 'postreply':
        rt = context.user_data.get('reply_to')
        if not rt:
            await query.message.reply_text('I lost which post this was a reply to. Please start again with /followup.')
            return
        code = rt['code']
        group = PROGRAMS[code]['group']
        quoted = True
        try:
            sent = await context.bot.send_message(
                chat_id=group, text=draft,
                reply_parameters=ReplyParameters(message_id=rt['message_id'], allow_sending_without_reply=True),
            )
        except Exception as err:
            print('Reply post error:', repr(err))
            quoted = False
            try:
                sent = await context.bot.send_message(chat_id=group, text=draft)
            except Exception as err2:
                print('Plain post error:', repr(err2))
                await query.message.reply_text(
                    'I could not post that, Leader. Please check that I am still an admin in that group.'
                )
                return
        await strip(query)
        await log_posted('followup', draft, [{
            'code': code, 'ok': True, 'pinned': False, 'message_id': sent.message_id,
        }])
        await reset(context)
        if quoted:
            await query.message.reply_text(
                f'Done, Leader. I replied to "{rt["preview"]}" in {PROGRAMS[code]["name"]}. Anything else?'
            )
        else:
            await query.message.reply_text(
                'It is up in the group, Leader, but I could not attach it as a reply to the old post, '
                'so it went out as a normal message.'
            )
        return

    # ----- Posting -----
    if data in ('post', 'postpin', 'postremind', 'postboth', 'postbothremind', 'postclass',
                'postreschedule', 'quietresched'):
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
        await strip(query)
        if not quiet:
            await log_posted(mode, draft, results, class_ok)
        retry_token = stash_retry(draft, class_failed) if class_failed else None

        if data in ('post', 'postpin', 'postboth', 'postclass'):
            await reset(context)
            await query.message.reply_text('Done, Leader.\n\n' + report + '\n\nAnything else?')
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
                parts.append('Done, Leader.\n\n' + report)
            else:
                parts.append('Okay, I told nobody in the group.')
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
        BotCommand('followup', 'Reply to an earlier post'),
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
    app.add_handler(CommandHandler('followup', followup_cmd))
    app.add_handler(CommandHandler('group', group_cmd))
    app.add_handler(CommandHandler('exit', exit_mode))
    app.add_handler(CommandHandler('classes', classes_cmd))
    app.add_handler(CallbackQueryHandler(handle_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.run_polling()

if __name__ == '__main__':
    main()
