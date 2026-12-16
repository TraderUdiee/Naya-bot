import os
import json
import asyncio
import threading
import requests
from flask import Flask
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, ContextTypes, filters,
)

TOKEN = os.environ['TELEGRAM_TOKEN']
OWNER_ID = int(os.environ['OWNER_ID'])
GROUP_ID = int(os.environ['GROUP_ID'])
OPENROUTER_KEY = os.environ['OPENROUTER_KEY']

MAIN_MODEL = 'deepseek/deepseek-v4.1-flash-1017'
BACKUP_MODEL = 'google/gemini-2.5-flash-lite'
API_URL = 'https://openrouter.ai/api/v1/chat/completions'

SYSTEM = (
    'You are Naya, the personal assistant of Udiee, who runs the Evolve Trading Community, '
    'a forex trading class. When Udiee gives you an idea for an announcement, write a clear, '
    'warm, short announcement for the class group. Use plain text only, no markdown, no hashtags. '
    'Do not invent dates, times, links or prices. If a detail is missing, leave it out. '
    'Reply with the announcement text only.'
)

# ---------- Tiny web server so UptimeRobot can keep Render awake ----------
web = Flask(__name__)

@web.route('/')
def home():
    return 'Naya is awake'

def run_web():
    port = int(os.environ.get('PORT', '10000'))
    web.run(host='0.0.0.0', port=port)

# ---------- AI with automatic backup ----------
def ask_model(model, prompt):
    res = requests.post(
        API_URL,
        headers={'Authorization': f'Bearer {OPENROUTER_KEY}'},
        json={
            'model': model,
            'messages': [
                {'role': 'system', 'content': SYSTEM},
                {'role': 'user', 'content': prompt},
            ],
            'max_tokens': 600,
        },
        timeout=60,
    )
    if res.status_code != 200:
        raise RuntimeError(f'{model} failed: {res.status_code}')
    text = res.json()['choices'][0]['message']['content'].strip()
    if not text:
        raise RuntimeError(f'{model} returned nothing')
    return text

def draft(prompt):
    try:
        return ask_model(MAIN_MODEL, prompt)
    except Exception as err:
        print('Main model failed, using backup:', err)
        return ask_model(BACKUP_MODEL, prompt)

# ---------- Telegram ----------
def is_owner(update):
    return update.effective_user and update.effective_user.id == OWNER_ID

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        return
    await update.message.reply_text(
        'Hi Udiee, I am Naya. Tell me what you want to announce to the class, '
        'and I will draft it. You approve it, and I post it to the group.'
    )

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update):
        return
    prompt = (update.message.text or '').strip()
    if not prompt:
        return
    await update.message.reply_text('Drafting...')
    try:
        text = await asyncio.to_thread(draft, prompt)
    except Exception as err:
        print('Draft error:', err)
        await update.message.reply_text('Both models failed just now. Please try again in a minute.')
        return
    context.user_data['draft'] = text
    buttons = InlineKeyboardMarkup([[
        InlineKeyboardButton('Post to group', callback_data='post'),
        InlineKeyboardButton('Cancel', callback_data='cancel'),
    ]])
    await update.message.reply_text(
        text + '\n\n(To change it, just tell me what to change and I will redraft.)',
        reply_markup=buttons,
    )

async def handle_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not query.from_user or query.from_user.id != OWNER_ID:
        await query.answer()
        return
    await query.answer()
    text = context.user_data.get('draft')
    if query.data == 'cancel' or not text:
        context.user_data.pop('draft', None)
        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text('Cancelled.')
        return
    try:
        await context.bot.send_message(chat_id=GROUP_ID, text=text)
    except Exception as err:
        print('Post error:', err)
        await query.message.reply_text('I could not post to the group. Check that I am an admin there.')
        return
    context.user_data.pop('draft', None)
    await query.edit_message_reply_markup(reply_markup=None)
    await query.message.reply_text('Posted to the group.')

def main():
    threading.Thread(target=run_web, daemon=True).start()
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler('start', start))
    app.add_handler(CallbackQueryHandler(handle_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.run_polling()

if __name__ == '__main__':
    main()
