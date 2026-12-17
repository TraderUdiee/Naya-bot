import os
import re
import json
import asyncio
import threading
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
GROUP_ID = int(os.environ['GROUP_ID'])
OPENROUTER_KEY = os.environ['OPENROUTER_KEY']
SUPABASE_URL = os.environ['SUPABASE_URL']
SUPABASE_KEY = os.environ['SUPABASE_KEY']

MAIN_MODEL = 'deepseek/deepseek-v4.1-flash-1017'
BACKUP_MODEL = 'google/gemini-2.5-flash-lite'
API_URL = 'https://openrouter.ai/api/v1/chat/completions'
HISTORY_LIMIT = 10
LAGOS = ZoneInfo('Africa/Lagos')
SIGNOFF = 'Leader, Evolve Trading Community'

supabase = create_client(SUPABASE_URL, SUPABASE_KEY)

CHAT_SYSTEM = (
    'You are Naya, the personal assistant and class captain of the Evolve Trading Community, '
    'a forex trading class run by the user. Always call the user "Leader" or "Udiee" interchangeably. '
    'In normal chat be warm, brief and natural, like a sharp assistant. '
    'Never claim you posted anything to the group during normal chat. '
    'Posting only happens when the Leader uses the /announce or /assignment commands '
    'and taps the Post button. If the Leader asks you to remember something, '
    'tell them to start the message with the word "remember".'
)

ANNOUNCE_SYSTEM = (
    'You write announcements for the Evolve Trading Community group, which is a forex trading class. '
    'The Leader gives you the content. Write the announcement for the class group. '
    'Plain text only, no markdown symbols like asterisks or hashtags. '
    'Never invent times, links, venues or prices. Leave out any detail you were not given. '
    'Dates are different: always work them out from the calendar you are given and write them in full. '
    'DEFAULT FORMAT, used unless the Leader asks for plain text or another style: '
    'start with an emoji and a short heading in capitals, then short lines each starting with a fitting emoji, '
    'for example a calendar for the day, a clock for the time, a pin for the venue, a note for extra details. '
    'Only include lines you have details for. Keep it short and well spaced. '
    'End every announcement with this exact sign-off on its own line: Leader, Evolve Trading Community. '
    'If the Leader asks you to change the draft, apply exactly that change to the previous draft '
    'and reply with the full updated announcement only. '
    'Reply with the announcement text only, no commentary.'
)

ASSIGNMENT_SYSTEM = (
    'You write assignment posts for the Evolve Trading Community group, which is a forex trading class. '
    'The Leader gives you the assignment details. Plain text only, no markdown symbols. '
    'Never invent a task or link. Leave out anything not given. '
    'Deadlines are different: if the Leader gives a relative deadline like "5 days from now", '
    'work it out from the calendar you are given and write the weekday and full date. '
    'DEFAULT FORMAT, unless the Leader asks for another style: '
    'start with an emoji and the heading ASSIGNMENT in capitals, then lines each starting with a fitting emoji: '
    'the task, the deadline, and how to submit. Submissions are made on Google Classroom, '
    'so mention that in the how to submit line unless told otherwise. '
    'Keep the task wording clear and easy to follow. '
    'End with this exact sign-off on its own line: Leader, Evolve Trading Community. '
    'If the Leader asks you to change the draft, apply exactly that change to the previous draft '
    'and reply with the full updated post only. '
    'Reply with the post text only, no commentary.'
)

CANCEL_SYSTEM = (
    'You write class cancellation notices for the Evolve Trading Community group, a forex trading class. '
    'The first message gives the cancelled class details. Later messages from the Leader give the reason '
    'and maybe a new date. Plain text only, no markdown symbols. '
    'Never invent a reason or any detail you were not given. '
    'If the Leader gives a new day, work out its full date from the calendar you are given. '
    'If the Leader says there is no reason, simply do not mention a reason. '
    'DEFAULT FORMAT, unless the Leader asks for another style: '
    'start with the emoji ❌ and the heading CLASS CANCELLED in capitals. Use the ❌ emoji only on that heading. '
    'Then lines each starting with a different fitting emoji, such as a book for the class, '
    'a calendar for the date and time, a note for the reason, and a calendar for the new date if given. '
    'Add one short, warm, respectful line apologising for the change. '
    'End with this exact sign-off on its own line: Leader, Evolve Trading Community. '
    'If the Leader asks you to change the draft, apply exactly that change to the previous draft '
    'and reply with the full updated notice only. '
    'Reply with the notice text only, no commentary.'
)

SYSTEMS = {
    'announce': ANNOUNCE_SYSTEM,
    'assignment': ASSIGNMENT_SYSTEM,
    'cancel': CANCEL_SYSTEM,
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
        days.append(d.strftime('%A %d %B').replace(' 0', ' '))
    today = now.strftime('%A %d %B %Y').replace(' 0', ' ')
    return (
        f' TODAY IS {today}, and the time in Lagos, Nigeria is {now.strftime("%H:%M")}. '
        'The next 14 days are: ' + ', '.join(days) + '. '
        'Always use this calendar to work out dates. '
        'When the Leader gives a day name like Monday, it means the next one in the calendar. '
        'When the Leader says tomorrow, or a number of days from now, count from today. '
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

def make_post(mode, history):
    system = SYSTEMS.get(mode, ANNOUNCE_SYSTEM) + date_context()
    notes = load_notes()
    if notes:
        system += ' Facts about the class: ' + ' | '.join(notes)
    return ask([{'role': 'system', 'content': system}] + history)

# ---------- Class schedule ----------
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
    local = datetime.strptime(data['starts_at'], '%Y-%m-%dT%H:%M').replace(tzinfo=LAGOS)
    return {
        'title': clean(str(data.get('title') or 'Class'))[:120],
        'starts_at': local,
        'venue': clean(str(data['venue'])) if data.get('venue') else None,
    }

def save_class(info):
    supabase.table('naya_classes').insert({
        'title': info['title'],
        'starts_at': info['starts_at'].astimezone(timezone.utc).isoformat(),
        'venue': info['venue'],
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
    if kind == 'live':
        lines.append('')
        lines.append('Join the voice chat in the group now.')
    lines.append('')
    lines.append(SIGNOFF)
    return '\n'.join(lines)

async def reminder_loop(app):
    while True:
        try:
            rows = await asyncio.to_thread(upcoming_classes)
            now = datetime.now(timezone.utc)
            for row in rows:
                start = parse_ts(row['starts_at'])
                if not row['live_sent'] and start <= now <= start + timedelta(minutes=30):
                    await app.bot.send_message(chat_id=GROUP_ID, text=reminder_text('live', row))
                    await asyncio.to_thread(mark, row['id'], 'live_sent')
                    continue
                if not row['remind_hour'] and start - timedelta(hours=1) <= now < start:
                    await app.bot.send_message(chat_id=GROUP_ID, text=reminder_text('hour', row))
                    await asyncio.to_thread(mark, row['id'], 'remind_hour')
                    continue
                if (not row['remind_day'] and start - timedelta(hours=24) <= now
                        < start - timedelta(hours=1)):
                    await app.bot.send_message(chat_id=GROUP_ID, text=reminder_text('day', row))
                    await asyncio.to_thread(mark, row['id'], 'remind_day')
        except Exception as err:
            print('Reminder loop error:', err)
        await asyncio.sleep(60)

# ---------- Telegram helpers ----------
def is_owner(update):
    return update.effective_user and update.effective_user.id == OWNER_ID

def in_private(update):
    return update.effective_chat and update.effective_chat.type == 'private'

def draft_buttons(mode):
    rows = [[
        InlineKeyboardButton('Post to group', callback_data='post'),
        InlineKeyboardButton('Post and pin', callback_data='postpin'),
    ]]
    if mode == 'announce':
        rows.append([InlineKeyboardButton('Post and set reminders', callback_data='postremind')])
    if mode == 'cancel':
        rows.append([InlineKeyboardButton("Don't notify group", callback_data='skipnotice')])
    else:
        rows.append([InlineKeyboardButton('Cancel', callback_data='cancel')])
    return InlineKeyboardMarkup(rows)

# ---------- Commands ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update) or not in_private(update):
        return
    context.user_data.clear()
    await update.message.reply_text(
        'Hello Leader, Naya here. We can chat normally. '
        'Use /announce for an announcement, /assignment for an assignment, '
        '/classes to see scheduled classes, and /group to lock or open the group.'
    )

async def announce(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update) or not in_private(update):
        return
    context.user_data.clear()
    context.user_data['mode'] = 'announce'
    context.user_data['thread'] = []
    await update.message.reply_text(
        'Announcement mode. What do you want to announce, Leader? '
        'You can tell me to change the draft as many times as you like.'
    )

async def assignment(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update) or not in_private(update):
        return
    context.user_data.clear()
    context.user_data['mode'] = 'assignment'
    context.user_data['thread'] = []
    await update.message.reply_text(
        'Assignment mode. Tell me the task, the deadline and how they should submit.'
    )

async def group_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update) or not in_private(update):
        return
    buttons = InlineKeyboardMarkup([[
        InlineKeyboardButton('Lock group', callback_data='lock'),
        InlineKeyboardButton('Open group', callback_data='open'),
    ]])
    await update.message.reply_text('What should I do with the group, Leader?', reply_markup=buttons)

async def exit_mode(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update) or not in_private(update):
        return
    context.user_data.clear()
    await update.message.reply_text('Back to normal chat, Leader.')

async def classes_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update) or not in_private(update):
        return
    try:
        rows = await asyncio.to_thread(upcoming_classes)
    except Exception as err:
        print('Classes error:', err)
        await update.message.reply_text('I could not read the schedule just now.')
        return
    if not rows:
        await update.message.reply_text('No classes scheduled, Leader.')
        return
    for row in rows:
        start = parse_ts(row['starts_at'])
        text = f'📚 {row["title"]}\n📅 {fmt_local(start)}'
        if row.get('venue'):
            text += f'\n📍 {row["venue"]}'
        button = InlineKeyboardMarkup([[
            InlineKeyboardButton('Cancel this class', callback_data=f'cancelclass:{row["id"]}')
        ]])
        await update.message.reply_text(text, reply_markup=button)

# ---------- Text messages ----------
async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update) or not in_private(update):
        return
    text = clean((update.message.text or '').strip())
    if not text:
        return
    mode = context.user_data.get('mode')

    if mode in ('announce', 'assignment', 'cancel'):
        thread = context.user_data.setdefault('thread', [])
        thread.append({'role': 'user', 'content': text})
        await update.message.reply_text('Drafting...')
        try:
            post = await asyncio.to_thread(make_post, mode, thread)
        except Exception as err:
            print('Draft error:', err)
            thread.pop()
            await update.message.reply_text('Both models failed just now. Please try again in a minute.')
            return
        thread.append({'role': 'assistant', 'content': post})
        context.user_data['draft'] = post
        await update.message.reply_text(
            post + '\n\n(Tell me what to change, or tap a button. /exit leaves this mode.)',
            reply_markup=draft_buttons(mode),
        )
        return

    if text.lower().startswith('remember'):
        note = text[8:].lstrip(' :,-')
        if note:
            try:
                await asyncio.to_thread(save_note, note)
                await update.message.reply_text('Noted, Leader. I will remember that.')
            except Exception as err:
                print('Note error:', err)
                await update.message.reply_text('I could not save that just now.')
            return

    try:
        reply = await asyncio.to_thread(chat_reply, text)
    except Exception as err:
        print('Chat error:', err)
        await update.message.reply_text('Both models failed just now. Please try again in a minute.')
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

    if data in ('lock', 'open'):
        try:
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
            await context.bot.set_chat_permissions(chat_id=GROUP_ID, permissions=perms)
        except Exception as err:
            print('Group error:', err)
            await query.message.reply_text('I could not change the group. Check that I am an admin with permission to restrict members.')
            return
        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text('Group locked.' if data == 'lock' else 'Group is open.')
        return

    if data.startswith('cancelclass:'):
        class_id = int(data.split(':')[1])
        try:
            row = await asyncio.to_thread(get_class, class_id)
            await asyncio.to_thread(cancel_class, class_id)
        except Exception as err:
            print('Cancel class error:', err)
            await query.message.reply_text('I could not cancel that class just now.')
            return
        await query.edit_message_reply_markup(reply_markup=None)
        context.user_data.clear()
        if not row:
            await query.message.reply_text('Class cancelled. No more reminders for it.')
            return
        start = parse_ts(row['starts_at'])
        details = f'Class cancelled. Title: {row["title"]}. Date and time: {fmt_local(start)} Lagos time.'
        if row.get('venue'):
            details += f' Venue: {row["venue"]}.'
        context.user_data['mode'] = 'cancel'
        context.user_data['thread'] = [{'role': 'user', 'content': details}]
        await query.message.reply_text(
            'Class cancelled and its reminders are stopped, Leader. '
            'Do you want to tell the group? Send me the reason or the new date and I will draft the notice. '
            'Say "no reason" for a plain notice, or tap /exit to tell them nothing.'
        )
        return

    if data == 'saveclass':
        info = context.user_data.get('pending_class')
        if not info:
            await query.message.reply_text('I lost that class detail. Please run /announce again.')
            return
        try:
            await asyncio.to_thread(save_class, info)
        except Exception as err:
            print('Save class error:', err)
            await query.message.reply_text('I could not save the class just now.')
            return
        context.user_data.clear()
        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text('Saved. I will remind the group a day before, an hour before, and when class is live.')
        return

    if data == 'skipclass':
        context.user_data.clear()
        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text('Okay, no reminders for that one.')
        return

    if data == 'skipnotice':
        context.user_data.clear()
        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text('Okay, the group was not told. The class stays cancelled.')
        return

    draft = context.user_data.get('draft')
    if data == 'cancel' or not draft:
        context.user_data.clear()
        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text('Cancelled. Back to normal chat.')
        return

    if data in ('post', 'postpin', 'postremind'):
        try:
            sent = await context.bot.send_message(chat_id=GROUP_ID, text=draft)
        except Exception as err:
            print('Post error:', err)
            await query.message.reply_text('I could not post to the group. Check that I am an admin there.')
            return
        await query.edit_message_reply_markup(reply_markup=None)

        if data == 'postpin':
            context.user_data.clear()
            try:
                await context.bot.pin_chat_message(chat_id=GROUP_ID, message_id=sent.message_id)
                await query.message.reply_text('Posted and pinned. Back to normal chat.')
            except Exception as err:
                print('Pin error:', err)
                await query.message.reply_text(
                    'Posted, but I could not pin it. Switch on "Pin Messages" in my admin rights in the group.'
                )
            return

        if data == 'post':
            context.user_data.clear()
            await query.message.reply_text('Posted to the group. Back to normal chat.')
            return

        thread = context.user_data.get('thread') or []
        leader_words = '\n'.join(m['content'] for m in thread if m['role'] == 'user')
        try:
            info = await asyncio.to_thread(extract_class, draft, leader_words)
        except Exception as err:
            print('Extract error:', err)
            info = None
        context.user_data.clear()
        if not info:
            await query.message.reply_text('Posted. I could not find a clear day and time in it, so no reminders were set.')
            return
        if info['starts_at'] <= datetime.now(LAGOS):
            await query.message.reply_text('Posted. That time is already in the past, so I set no reminders.')
            return
        context.user_data['pending_class'] = info
        buttons = InlineKeyboardMarkup([[
            InlineKeyboardButton('Yes, save it', callback_data='saveclass'),
            InlineKeyboardButton('No', callback_data='skipclass'),
        ]])
        summary = f'📚 {info["title"]}\n📅 {fmt_local(info["starts_at"])} (Lagos time)'
        if info['venue']:
            summary += f'\n📍 {info["venue"]}'
        await query.message.reply_text(
            'Posted. Should I remind the group about this class?\n\n' + summary,
            reply_markup=buttons,
        )

async def after_start(app):
    await app.bot.set_my_commands([
        BotCommand('announce', 'Draft and post an announcement'),
        BotCommand('assignment', 'Draft and post an assignment'),
        BotCommand('classes', 'See or cancel scheduled classes'),
        BotCommand('group', 'Lock or open the group'),
        BotCommand('exit', 'Leave announcement mode'),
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
