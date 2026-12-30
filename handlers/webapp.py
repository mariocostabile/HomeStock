"""Il bot al servizio della web app: accesso, verifica di chi fa parte dei gruppi, liste da inviare"""
import asyncio
import logging
import time

from telegram import Chat, ChatMember, CopyTextButton, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest, Forbidden, TelegramError
from telegram.ext import ContextTypes

import accounts
import config
from handlers import products

logger = logging.getLogger(__name__)


async def webapp(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message, chat = update.effective_message, update.effective_chat
    if chat.type != Chat.PRIVATE:
        me = await context.bot.get_chat_member(chat.id, context.bot.id)
        if me.status != ChatMember.ADMINISTRATOR:
            await message.reply_text(
                "🌐 Per aprire questo inventario sul web devo essere amministratore del gruppo: solo così Telegram mi "
                "dice con certezza chi ne fa parte. Puoi togliermi tutti i permessi.\n\nPoi riscrivi /webapp.")
            return
        accounts.save_group(chat.id, chat.title)
        # Questo link lo vedono tutti: indica il gruppo, ma per entrare servono ID, password e farne parte
        await message.reply_text(
            "🌐 L'inventario del gruppo sul web\n\nEntra con il tuo ID e la tua password. "
            "Se non li hai ancora, scrivimi /webapp in privato e poi torna qui.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("📋 Apri l'inventario", url=f"{config.WEB_URL}#/group/{chat.id}")]]))
        return

    user_id = update.effective_user.id
    copy = InlineKeyboardButton("📋 Copia il tuo ID", copy_text=CopyTextButton(str(user_id)), style="primary")
    link = f"{config.WEB_URL}#{user_id}.{accounts.create_link(user_id)}"
    if accounts.has_account(user_id):
        buttons = [[copy],
                   [InlineKeyboardButton("🌐 Apri HomeStock", url=config.WEB_URL)],
                   [InlineKeyboardButton("🔑 Cambia password", url=link)]]
        expiry = "Il bottone per cambiare password vale"
    else:
        buttons = [[copy], [InlineKeyboardButton("🔑 Scegli la password", url=link)]]
        expiry = "Il bottone vale"
    await message.reply_text(
        f"🌐 HomeStock sul web\n\nIl tuo ID: <code>{user_id}</code>\nUsalo per entrare, insieme alla password.\n\n"
        f"{expiry} 10 minuti e una volta sola. Non inoltrare questo messaggio.\n\n"
        "Per l'inventario di un gruppo scrivi /webapp nel gruppo.",
        reply_markup=InlineKeyboardMarkup(buttons), parse_mode='HTML')


# --- GRUPPI ---

def is_in_group(member):
    if member.status == ChatMember.RESTRICTED:
        return member.is_member
    return member.status in (ChatMember.OWNER, ChatMember.ADMINISTRATOR, ChatMember.MEMBER)


async def member_changed(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Qualcuno è entrato o uscito: vale subito anche sul web"""
    change = update.chat_member
    accounts.set_member(change.chat.id, change.new_chat_member.user.id, is_in_group(change.new_chat_member),
                        int(change.date.timestamp()))


async def bot_changed(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Se il bot non è più amministratore non può più verificare nessuno: il gruppo si chiude sul web"""
    change = update.my_chat_member
    if change.new_chat_member.status == ChatMember.ADMINISTRATOR or not accounts.has_group(change.chat.id):
        return
    accounts.delete_group(change.chat.id)
    if is_in_group(change.new_chat_member):
        await context.bot.send_message(
            change.chat.id, "🌐 Non sono più amministratore, quindi l'inventario del gruppo non è più aperto sul web. "
            "Qui su Telegram funziona tutto come prima.\n\nPer riaprirlo rendimi amministratore e riscrivi /webapp.")


async def check_member(bot, chat_id, user_id):
    seen = int(time.time())
    try:
        member = is_in_group(await bot.get_chat_member(chat_id, user_id))
    except (BadRequest, Forbidden):
        member = False
    except TelegramError as e:
        logger.error(f"Appartenenza a un gruppo non verificata: {e}")
        return  # nel dubbio non si scrive nulla, e senza risposta non si entra
    accounts.set_member(chat_id, user_id, member, seen)


# --- RICHIESTE DELLA WEB APP ---

async def send_list(bot, chat_id, name):
    try:
        await products.send_list(bot, chat_id, name == "shopping")
    except TelegramError as e:
        logger.error(f"Lista chiesta dalla web app non inviata: {e}")


async def serve_requests(bot):
    lists = set()  # senza un riferimento Python può eliminare un invio a metà
    while True:
        try:
            # Le liste in sottofondo: una lunga non fa aspettare chi sta aprendo un gruppo
            for request in accounts.take_requests():
                task = asyncio.create_task(send_list(bot, *request))
                lists.add(task)
                task.add_done_callback(lists.discard)
            await asyncio.gather(*(check_member(bot, *check) for check in accounts.take_checks()))
        except Exception:
            logger.exception("Errore nelle richieste della web app")
        await asyncio.sleep(1)
