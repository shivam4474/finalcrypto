import re
import os
import logging
import sys
import time
import secrets
import string
import io
import json
import asyncio
from datetime import datetime, timedelta
from functools import wraps
from collections import defaultdict
from typing import Dict, Any, Optional, Tuple, List, DefaultDict, Union
import html
import pandas as pd
import pytz
from openpyxl.utils import get_column_letter
from copy import deepcopy
import motor.motor_asyncio
from pymongo.errors import ConnectionFailure

from telegram import Update, ReplyKeyboardMarkup, KeyboardButton, CallbackQuery, User, InlineKeyboardButton, InlineKeyboardMarkup, Message
from telegram.ext import (
    Application, CommandHandler, MessageHandler, filters, ContextTypes, CallbackQueryHandler, BasePersistence, PersistenceInput
)
from telegram.error import BadRequest, Forbidden
from telegram.constants import ParseMode, ChatAction

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "8284699769:AAFEX-SOVAi2YPEW0x_ymN99u8FchliXhik")
MONGO_URI = os.getenv("MONGO_URI", "mongodb+srv://Crypto778:Def88863gha@cluster0.e4qosgb.mongodb.net/?retryWrites=true&w=majority&appName=Cluster0")
MONGO_DB_NAME = os.getenv("MONGO_DB_NAME", "EscrowBotDB")
OWNER_ID = int(os.getenv("OWNER_ID", 1195631736))
DEVELOPER_ID = int(os.getenv("DEVELOPER_ID", 7998795678)) 
ALLOWED_ADMIN_GROUPS = [int(gid) for gid in os.getenv("ALLOWED_ADMIN_GROUPS",  "-1002872333185, -4937549684").split(',') if gid]
BLACKLIST_ADMIN_IDS = [int(bid) for bid in os.getenv("BLACKLIST_ADMIN_IDS", "230401283").split(',') if bid]
PVT_RCVD_LOG_CHANNEL_ID = int(os.getenv("PVT_RCVD_LOG_CHANNEL_ID", 1002637329793))
PVT_RELEASE_LOG_CHANNEL_ID = int(os.getenv("PVT_RELEASE_LOG_CHANNEL_ID", 1002637329793))
PUBLIC_LOG_CHANNEL_ID = int(os.getenv("PUBLIC_LOG_CHANNEL_ID",-1002373119654))
ADMIN_CACHE_DURATION = 900  
CHAT_ADMIN_CACHE_DURATION = 300 

logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)
logger = logging.getLogger(__name__)


class MongoPersistence(BasePersistence):
    """
    A persistence class that stores data in a MongoDB database.
    - `bot_data` stores small, global settings in a 'settings' collection.
    - `user_data` and `chat_data` are stored in their own collections.
    """
    def __init__(self, mongo_uri: str, db_name: str):
        super().__init__(store_data=PersistenceInput(bot_data=True, chat_data=True, user_data=True, callback_data=False))
        self.db_name = db_name
        self.client = motor.motor_asyncio.AsyncIOMotorClient(mongo_uri)
        self.db = self.client[db_name]
        self.settings_coll = self.db["settings"]
        self.user_data_coll = self.db["user_data"]
        self.chat_data_coll = self.db["chat_data"]
        self._bot_data: Optional[Dict] = None

    async def initialize(self) -> None:
        """Initialize collections and create necessary indexes."""
        try:
            await self.client.admin.command('ismaster')
            logger.info(f"✅ Successfully connected to MongoDB: {self.db_name}")
        except ConnectionFailure as e:
            logger.critical(f"❌ Could not connect to MongoDB. Please check your MONGO_URI. Error: {e}")
            sys.exit(1)

        await self.db.transactions.create_index("user_id")
        await self.db.transactions.create_index("status")
        await self.db.users.create_index("username")
        logger.info("MongoDB indexes checked/created.")

    async def get_bot_data(self) -> Dict[Any, Any]:
        if self._bot_data is None:
            doc = await self.settings_coll.find_one({"_id": "bot_settings"})
            self._bot_data = doc.get("data", {}) if doc else {}
        return self._bot_data

    async def update_bot_data(self, data: Dict) -> None:
        self._bot_data = data
        await self.settings_coll.update_one(
            {"_id": "bot_settings"},
            {"$set": {"data": data}},
            upsert=True
        )

    async def get_user_data(self) -> DefaultDict[int, Dict[Any, Any]]:
        user_data = defaultdict(dict)
        async for doc in self.user_data_coll.find({}):
            user_data[doc["_id"]] = doc.get("data", {})
        return user_data

    async def update_user_data(self, user_id: int, data: Dict) -> None:
        if data:
            await self.user_data_coll.update_one(
                {"_id": user_id},
                {"$set": {"data": data}},
                upsert=True
            )
        else:
            await self.user_data_coll.delete_one({"_id": user_id})

    async def get_chat_data(self) -> DefaultDict[int, Dict[Any, Any]]:
        chat_data = defaultdict(dict)
        async for doc in self.chat_data_coll.find({}):
            chat_data[doc["_id"]] = doc.get("data", {})
        return chat_data

    async def update_chat_data(self, chat_id: int, data: Dict) -> None:
        if data:
            await self.chat_data_coll.update_one(
                {"_id": chat_id},
                {"$set": {"data": data}},
                upsert=True
            )
        else:
            await self.chat_data_coll.delete_one({"_id": chat_id})

    async def flush(self) -> None: pass
    async def shutdown(self) -> None: self.client.close(); logger.info("MongoDB connection closed.")
    async def get_callback_data(self) -> Optional[Any]: return None
    async def update_callback_data(self, data: Any) -> None: pass
    async def get_conversations(self, name: str) -> Dict: return {}
    async def update_conversation(self, name: str, key: Tuple[int, ...], new_state: Optional[object]) -> None: pass
    async def refresh_bot_data(self, bot_data: Dict) -> None: await self.update_bot_data(bot_data)
    async def refresh_chat_data(self, chat_id: int, chat_data: Dict) -> None: await self.update_chat_data(chat_id, chat_data)
    async def refresh_user_data(self, user_id: int, user_data: Dict) -> None: await self.update_user_data(user_id, user_data)
    async def drop_chat_data(self, chat_id: int) -> None: await self.chat_data_coll.delete_one({"_id": chat_id})
    async def drop_user_data(self, user_id: int) -> None: await self.user_data_coll.delete_one({"_id": user_id})



BTN_MY_HOLDING, BTN_MY_VOLUME, BTN_MY_PENDING, BTN_MY_FEES, BTN_BACK = "📊 My Holding", "📈 My Volume", "⏳ My Pending Deals", "💰 My Fees", "◀️ Back"
BTN_VOLUME_TODAY, BTN_VOLUME_WEEKLY, BTN_VOLUME_MONTHLY, BTN_VOLUME_ALL_TIME = "Today's Volume", "This Week's Volume", "This Month's Volume", "All-Time Volume"
BTN_FEES_TODAY, BTN_FEES_WEEKLY, BTN_FEES_MONTHLY, BTN_FEES_ALL_TIME = "Today's Fees", "This Week's Fees", "This Month's Fees", "All-Time Fees"
BTN_OWNER_LIST_USERS, BTN_OWNER_GLOBAL_STATS, BTN_OWNER_ALL_ADMIN_STATS, BTN_OWNER_EXPORT_EXCEL, BTN_OWNER_BACK_TO_MAIN = "👥 List All Admins", "🌐 Global Stats", "🏆 All Admin Stats", "📄 Export to Excel", "◀️ Back to Main Panel"
BTN_OWNER_EXPORT_MENU, BTN_OWNER_EXPORT_CSV = "💾 Export Menu", "📄 Export to CSV"
BTN_OWNER_HOLDINGS_DASHBOARD, BTN_OWNER_DATA_EDITOR = "🏦 All Holdings", "⚙️ Data Editor"
BTN_OWNER_BROADCAST, BTN_OWNER_DELETE_DEAL = "🚀 Broadcast Message", "🗑️ Delete a Deal"
BTN_PARTICIPANT_STATS, BTN_PARTICIPANT_HISTORY = "📊 My Stats", "📜 My Deal History"
BTN_BLACKLIST_MENU, BTN_BLACKLIST_ADD, BTN_BLACKLIST_REMOVE, BTN_BLACKLIST_VIEW = "🚫 Blacklist Menu", "/blacklist <address> [reason]", "/unblacklist <address>", "/viewblacklist"
USER_BUTTON_PREFIX, DASH_ADMIN_PREFIX, DASH_DEAL_PREFIX = "👤 ", "👤 ", "🆔 "
BTN_DASH_BACK_TO_ADMINS, BTN_DASH_BACK_TO_DEALS, BTN_DASH_FORCE_RELEASE = "◀️ Back to Admins", "◀️ Back to Deals", "🚨 Force Release"
BTN_BC_SELECT_GROUP, BTN_BC_ADMIN_DMS, BTN_BC_USER_DMS, BTN_BC_ALL_DMS, BTN_BC_CANCEL = "🏢 Select a Group", "📣 Admin DMs", "👤 User DMs", "🌐 All User DMs", "◀️ Cancel Broadcast"
BTN_BC_CONFIRM_YES, BTN_BC_CONFIRM_NO = "✅ Yes, Send It", "❌ No, Cancel"
BTN_OWNER_BACK_TO_LIST = "◀️ Back to User List"
BTN_OWNER_VIEW_USER = "👁️ View a User"
BTN_VIEW_DEALS_PREFIX = "📜 View"
BTN_SEND_DM_PREFIX = "✉️ Send DM to"
BTN_BACK_TO_VIEW_PANEL = "◀️ Back to View Panel"

ADMIN_KEYBOARD = ReplyKeyboardMarkup([[BTN_MY_HOLDING, BTN_MY_VOLUME], [BTN_MY_PENDING, BTN_MY_FEES]], resize_keyboard=True)
PARTICIPANT_KEYBOARD = ReplyKeyboardMarkup([[BTN_PARTICIPANT_STATS], [BTN_PARTICIPANT_HISTORY]], resize_keyboard=True)
OWNER_VIEWING_KEYBOARD = ReplyKeyboardMarkup([[BTN_MY_HOLDING, BTN_MY_VOLUME], [BTN_MY_PENDING, BTN_MY_FEES], [BTN_OWNER_BACK_TO_LIST]], resize_keyboard=True)
PRIVILEGED_MAIN_KEYBOARD = ReplyKeyboardMarkup([
    [BTN_OWNER_LIST_USERS, BTN_OWNER_GLOBAL_STATS],
    [BTN_OWNER_ALL_ADMIN_STATS, BTN_OWNER_EXPORT_MENU],
    [BTN_OWNER_HOLDINGS_DASHBOARD, BTN_BLACKLIST_MENU],
    [BTN_OWNER_BROADCAST, BTN_OWNER_DELETE_DEAL],
    [BTN_OWNER_DATA_EDITOR, BTN_OWNER_VIEW_USER]
], resize_keyboard=True)
EXPORT_KEYBOARD = ReplyKeyboardMarkup([[BTN_OWNER_EXPORT_EXCEL, BTN_OWNER_EXPORT_CSV], [BTN_OWNER_BACK_TO_MAIN]], resize_keyboard=True)
BROADCAST_KEYBOARD = ReplyKeyboardMarkup([[BTN_BC_SELECT_GROUP], [BTN_BC_ADMIN_DMS, BTN_BC_USER_DMS], [BTN_BC_ALL_DMS], [BTN_BC_CANCEL]], resize_keyboard=True)
BLACKLIST_KEYBOARD = ReplyKeyboardMarkup([[BTN_BLACKLIST_ADD], [BTN_BLACKLIST_REMOVE], [BTN_BLACKLIST_VIEW], [BTN_OWNER_BACK_TO_MAIN]], resize_keyboard=True)
CONFIRM_BROADCAST_KEYBOARD = ReplyKeyboardMarkup([[BTN_BC_CONFIRM_YES, BTN_BC_CONFIRM_NO]], resize_keyboard=True, one_time_keyboard=True)

PRIVILEGED_USERS = list(set([uid for uid in [OWNER_ID, DEVELOPER_ID] if uid != 0]))
BLACKLIST_MANAGERS = list(set(PRIVILEGED_USERS + BLACKLIST_ADMIN_IDS))
IST = pytz.timezone('Asia/Kolkata')


def parse_shorthand_amount(amount_str: str) -> float:
    if not isinstance(amount_str, str): raise ValueError("Input must be a string.")
    clean_str = re.sub(r'[^\d.k]', '', str(amount_str).strip().lower())
    if not clean_str: raise ValueError(f"Invalid number format: {amount_str}")
    if clean_str.endswith('k'):
        numeric_part = clean_str[:-1];
        if not numeric_part: raise ValueError("Invalid format: 'k' without a number.")
        try: return float(numeric_part) * 1000.0
        except ValueError: raise ValueError(f"Invalid number format with 'k': {amount_str}")
    else:
        try: return float(clean_str)
        except ValueError: raise ValueError(f"Invalid number format: {amount_str}")

async def safe_reply_text(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str, **kwargs):
    if not update.message: return
    try: await update.message.reply_text(text, **kwargs)
    except BadRequest as e:
        if "Message to be replied not found" in str(e): await context.bot.send_message(chat_id=update.effective_chat.id, text=text, **kwargs)
        else: logger.error(f"A BadRequest error occurred during reply: {e}", exc_info=True)

async def get_settings_doc(context: ContextTypes.DEFAULT_TYPE) -> dict:
    """Fetches the main settings document from MongoDB."""
    db = context.application.persistence.db
    settings = await db.settings.find_one({"_id": "global_settings"})
    return settings if settings else {}

async def update_settings_doc(context: ContextTypes.DEFAULT_TYPE, update_data: dict):
    """Updates fields in the main settings document."""
    db = context.application.persistence.db
    await db.settings.update_one({"_id": "global_settings"}, update_data, upsert=True)

def escape_markdown_v1(text: str) -> str: return re.sub(f'([{re.escape(r"_*`[")}])', r'\\\1', str(text)) if isinstance(text, str) else ""

def obfuscate_username(username: Optional[str]) -> str:
    if not username or len(username) < 2: return "N/A"
    return f"@{username[0]}****{username[-1]}"

def extract_deal_participants(message: Message) -> Tuple[str, str]:
    """
    Extracts buyer and seller usernames from a message, prioritizing message entities
    for accuracy with user mentions, and falling back to regex for plain text.
    """
    text = message.text or message.caption or ""
    if not text:
        return "", ""

    entities = message.entities or message.caption_entities or []

    b_user: Optional[str] = None
    s_user: Optional[str] = None

    
    buyer_match = re.search(r"buyer\s*[:=]\s*@(\w+)", text, re.I)
    seller_match = re.search(r"seller\s*[:=]\s*@(\w+)", text, re.I)
    if buyer_match:
        b_user = buyer_match.group(1)
    if seller_match:
        s_user = seller_match.group(1)

    
    if not b_user or not s_user:
        lines = text.lower().split('\n')
        buyer_line_idx = -1
        seller_line_idx = -1

        for i, line in enumerate(lines):
            if 'buyer' in line:
                buyer_line_idx = i
            if 'seller' in line:
                seller_line_idx = i

        for entity in entities:
            username = None
            if entity.type == 'text_mention' and hasattr(entity.user, 'username'):
                username = entity.user.username
            elif entity.type == 'mention':
                username = text[entity.offset + 1: entity.offset + entity.length]

            if not username:
                continue

            entity_line_idx = text[:entity.offset].count('\n')

            if not b_user and entity_line_idx == buyer_line_idx:
                b_user = username
            if not s_user and entity_line_idx == seller_line_idx:
                s_user = username

    return b_user or "", s_user or ""

async def _scan_message_for_blacklist(message: Message, context: ContextTypes.DEFAULT_TYPE) -> Tuple[Optional[str], Optional[str]]:
    """
    Scans a message's text content for a blacklisted item from MongoDB.
    Returns (item, reason) if found, otherwise (None, None).
    """
    if not (message and message.text): return None, None
    settings = await get_settings_doc(context)
    blacklist = settings.get("blacklist", {})
    if not blacklist: return None, None

    for item, data in blacklist.items():
        if item in message.text:
            return item, data.get('reason', 'N/A')
    return None, None

def _generate_deal_message_text(deal: dict) -> str:
    release_amount = deal.get('received_amount', 0) - deal.get('fee', 0)
    buyer, seller = f"@{deal.get('buyer_username', 'N/A')}", f"@{deal.get('seller_username', 'N/A')}"
    escrowed_by = deal.get('escrowed_by_username', 'N/A')
    return (f"<b>💰 Deal Amount</b>: ${deal.get('deal_amount', 0):,.2f}\n"
            f"<b>📥 Received Amount</b>: ${deal.get('received_amount', 0):,.2f}\n"
            f"<b>📤 Release/Refund Amount</b>: ${release_amount:,.2f}\n"
            f"<b>🆔 Trade ID</b>: {deal['_id']}\n\n"
            f"<b>Continue the Deal</b>\nBuyer: {buyer}\nSeller: {seller}\n\n🛡 Escrowed By: {escrowed_by}")

def _generate_pvt_rcvd_log_text(deal: dict, escrower_name: str) -> str:
    deal_info_link = "Not available"
    if deal.get('chat_id') and deal.get('original_message_id'):
        chat_id_for_url = str(deal['chat_id']).replace('-100', '')
        message_id = deal['original_message_id']
        message_url = f"https://t.me/c/{chat_id_for_url}/{message_id}"
        deal_info_link = f'<a href="{message_url}">DEAL INFO</a>'

    return (f"✅ Deal Confirmed ✅\n\n"
            f"🆔 Trade ID: {deal['_id']}\n"
            f"👤 BUYER: @{deal.get('buyer_username', 'N/A')}\n"
            f"🔗 SELLER: @{deal.get('seller_username', 'N/A')}\n"
            f"💼 DEAL AMOUNT: ${deal.get('deal_amount', 0):,.2f}\n"
            f"💰 RECEIVED AMOUNT: ${deal.get('received_amount', 0):,.2f}\n"
            f"🛡️ ESCROWED BY: {escrower_name} | ID: {deal.get('user_id')}\n"
            f"{datetime.now(IST).strftime('%d-%m-%Y %I:%M:%S %p')}\n\n"
            f"⛓️‍💥 {deal_info_link}")

def _generate_pvt_release_log_text(deal: dict, released_amount: float, releaser_name: str, releaser_id: int) -> str:
    deal_info_link = "Not available"
    if deal.get('chat_id') and deal.get('original_message_id'):
        chat_id_for_url = str(deal['chat_id']).replace('-100', '')
        message_id = deal['original_message_id']
        message_url = f"https://t.me/c/{chat_id_for_url}/{message_id}"
        deal_info_link = f'<a href="{message_url}">DEAL INFO</a>'

    return (f"✅ Amount Released ✅\n\n"
            f"🆔 Trade ID: {deal['_id']}\n"
            f"👤 BUYER: @{deal.get('buyer_username', 'N/A')}\n"
            f"🔗 SELLER: @{deal.get('seller_username', 'N/A')}\n"
            f"💸 RELEASED AMOUNT: ${released_amount:,.2f}\n"
            f"🛡️ RELEASED BY: {releaser_name} | ID: {releaser_id}\n"
            f"{datetime.now(IST).strftime('%d-%m-%Y %I:%M:%S %p')}\n\n"
            f"⛓️‍💥 {deal_info_link}")

def _generate_public_log_text(deal: dict, released_amount: float, releaser_name: str, releaser_id: int) -> str:
    return (f"✅ ESCROW DONE ✅\n"
            f"👤 BUYER: {obfuscate_username(deal.get('buyer_username'))}\n"
            f"🔗 SELLER: {obfuscate_username(deal.get('seller_username'))}\n"
            f"💰 RELEASED AMOUNT: ${released_amount:,.2f}\n"
            f"🛡️ RELEASED BY: {releaser_name} | ID: {releaser_id}\n"
            f"{datetime.now(IST).strftime('%d-%m-%Y %I:%M:%S %p')}")

async def get_all_authorized_admin_ids(context_or_app: Union[ContextTypes.DEFAULT_TYPE, Application]) -> set:
    """A centralized, cached function to get all admin IDs from all sources."""
    
    if isinstance(context_or_app, Application):
        app = context_or_app
        bot = app.bot
        bot_data = app.bot_data
        db = app.persistence.db
    else:  
        app = context_or_app.application
        bot = context_or_app.bot
        bot_data = context_or_app.bot_data
        db = app.persistence.db

    cache_key = "all_authorized_admins_cache"
    cached_data = bot_data.get(cache_key)

    if cached_data and time.time() - cached_data.get('timestamp', 0) < ADMIN_CACHE_DURATION:
        return set(cached_data['ids'])

    all_admin_ids = set()
    all_admin_ids.update(PRIVILEGED_USERS)
    
    
    settings_doc = await db.settings.find_one({"_id": "global_settings"})
    settings = settings_doc if settings_doc else {}
    all_admin_ids.update(settings.get("manual_admins", []))

    if ALLOWED_ADMIN_GROUPS:
        tasks = [bot.get_chat_administrators(group_id) for group_id in ALLOWED_ADMIN_GROUPS]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for result in results:
            if isinstance(result, Exception):
                logger.warning(f"Could not fetch admin list during cache refresh: {result}")
                continue
            for admin in result:
                all_admin_ids.add(admin.user.id)

    bot_data[cache_key] = {'ids': list(all_admin_ids), 'timestamp': time.time()}
    logger.info(f"Refreshed admin cache. Found {len(all_admin_ids)} total authorized admins.")
    return all_admin_ids

async def is_group_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Checks if a user is an admin in the specific chat of the update."""
    user_id, chat_id = update.effective_user.id, update.effective_chat.id
    if user_id in PRIVILEGED_USERS:
        return True

    cache_key = f"chat_admin_cache_{chat_id}"
    cached_data = context.bot_data.get(cache_key)

    if cached_data and time.time() - cached_data.get('timestamp', 0) < CHAT_ADMIN_CACHE_DURATION:
        return user_id in cached_data['ids']

    try:
        admins = await context.bot.get_chat_administrators(chat_id)
        admin_ids = {admin.user.id for admin in admins}
        context.bot_data[cache_key] = {'ids': list(admin_ids), 'timestamp': time.time()}
        return user_id in admin_ids
    except Exception as e:
        logger.error(f"Could not get admin list for chat {chat_id}: {e}")
        return False

async def is_authorized_admin(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Checks if a user is authorized to use admin panels, using the fast central cache."""
    all_admins = await get_all_authorized_admin_ids(context)
    return user_id in all_admins

def admin_only(func):
    @wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE, *args, **kwargs):
        if not await is_group_admin(update, context):
            await safe_reply_text(update, context, "This command can only be used by group admins.")
            return
        return await func(update, context, *args, **kwargs)
    return wrapper

def privileged_only(func):
    @wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE, *args, **kwargs):
        if update.effective_user.id not in PRIVILEGED_USERS: await safe_reply_text(update, context, "⛔️ Access Denied."); return
        return await func(update, context, *args, **kwargs)
    return wrapper

def blacklist_manager_only(func):
    @wraps(func)
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE, *args, **kwargs):
        if update.effective_user.id not in BLACKLIST_MANAGERS: await safe_reply_text(update, context, "⛔️ You do not have permission to manage the blacklist."); return
        return await func(update, context, *args, **kwargs)
    return wrapper

async def register_user(source: Union[Update, CallbackQuery, User], context: ContextTypes.DEFAULT_TYPE):
    user = source if isinstance(source, User) else getattr(source, 'from_user', None) or getattr(source, 'effective_user', None)
    if user:
        db = context.application.persistence.db
        await db.users.update_one(
            {"_id": user.id},
            {"$set": {'first_name': user.first_name, 'username': user.username}},
            upsert=True
        )
        logger.info(f"Registered/updated user: {user.first_name} (ID: {user.id})")

def generate_trade_id(): return '#TID' + ''.join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(5))
def get_time_range(period: str) -> tuple[datetime, datetime]:
    now_utc = datetime.now(pytz.utc)
    if period == "today": return now_utc.replace(hour=0, minute=0, second=0, microsecond=0), now_utc
    if period == "weekly": return (now_utc - timedelta(days=now_utc.weekday())).replace(hour=0, minute=0, second=0, microsecond=0), now_utc
    if period == "monthly": return now_utc.replace(day=1, hour=0, minute=0, second=0, microsecond=0), now_utc
    return datetime.min.replace(tzinfo=pytz.utc), now_utc

async def _get_holding_text(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> str:
    db = context.application.persistence.db
    cursor = db.transactions.find({'user_id': user_id, 'status': 'holding'})
    holding = 0
    async for t in cursor:
        holding += t['received_amount'] - t['fee'] - t['amount_released']
    return f"📊 Total Holding\n\nThis user is currently holding ${holding:,.2f} in active escrow deals."

async def _get_pending_text(user_id: int, context: ContextTypes.DEFAULT_TYPE) -> str:
    db = context.application.persistence.db
    cursor = db.transactions.find({'user_id': user_id, 'status': 'holding'}).sort('received_date')
    pending_deals = await cursor.to_list(length=100) # Limit to 100 for display
    if not pending_deals: return "✅ This user has no pending deals."
    text = f"⏳ Pending Deals ({len(pending_deals)})\n"
    for deal in pending_deals:
        text += f"\n- ID: {deal['_id']}\n  Holding: ${(deal['received_amount'] - deal['fee']) - deal['amount_released']:,.2f}"
    return text

async def get_stats_text(user_id: int, context: ContextTypes.DEFAULT_TYPE, stat_type: str, period: str) -> str:
    start_date, end_date = get_time_range(period)
    db = context.application.persistence.db
    query = {'user_id': user_id, 'received_date': {'$gte': start_date.isoformat(), '$lte': end_date.isoformat()}}

    pipeline = [
        {'$match': query},
        {'$group': {'_id': None, 'total': {'$sum': f'${stat_type}'}}}
    ]
    result = await db.transactions.aggregate(pipeline).to_list(length=1)
    total = result[0]['total'] if result else 0

    title_period, title_stat = period.replace("_", " ").title(), "Volume" if stat_type == "received_amount" else "Fees"
    icon = "📈" if stat_type == "received_amount" else "💰"
    return f"{icon} Total {title_stat} ({title_period})\n\nThis user's total {title_stat.lower()} is ${total:,.2f}."

async def _get_global_stats_text(context: ContextTypes.DEFAULT_TYPE) -> str:
    HISTORICAL_VOLUME, HISTORICAL_DEAL_COUNT = 1349626.23, 7346
    db = context.application.persistence.db
    start_today_utc, _ = get_time_range("today")

    pipeline = [
        {'$facet': {
            'total_stats': [
                {'$group': {'_id': None, 'total_volume': {'$sum': '$deal_amount'}, 'deal_count': {'$sum': 1}}}
            ],
            'today_stats': [
                {'$match': {'received_date': {'$gte': start_today_utc.isoformat()}}},
                {'$group': {'_id': None, 'todays_volume': {'$sum': '$deal_amount'}}}
            ]
        }}
    ]
    result = await db.transactions.aggregate(pipeline).to_list(length=1)

    bot_total_volume = result[0]['total_stats'][0]['total_volume'] if result and result[0]['total_stats'] else 0
    bot_deal_count = result[0]['total_stats'][0]['deal_count'] if result and result[0]['total_stats'] else 0
    todays_volume = result[0]['today_stats'][0]['todays_volume'] if result and result[0]['today_stats'] else 0

    final_total_volume = HISTORICAL_VOLUME + bot_total_volume
    final_deal_count = HISTORICAL_DEAL_COUNT + bot_deal_count
    return (f"📊 (CRYPTO) Escrow Stats of P.A.G.A.L Escrow\n\n"
            f"💰 Total Escrowed Amount:\n {final_total_volume:.2f}$\n\n"
            f"📅 Today's Escrowed Amount:\n {todays_volume:.2f}$\n\n"
            f"🔢 Total Escrows Done Till Now:\n {final_deal_count}\n\n"
            "📊 Always use @Escrow_Pagal for safer transactions!\n"
            "📊 Data Recorded from 19 March 2025")

async def _get_participant_stats_text(target_user: User, context: ContextTypes.DEFAULT_TYPE) -> str:
    if not (username := target_user.username): return f"📊 Participant Stats for {target_user.first_name}\n\nThis user needs a public @username to view full stats."

    db = context.application.persistence.db
    username_lower = username.lower()

    pipeline = [
        {'$facet': {
            'by_buyer': [{'$group': {'_id': '$buyer_username', 'volume': {'$sum': '$deal_amount'}}}],
            'by_seller': [{'$group': {'_id': '$seller_username', 'volume': {'$sum': '$deal_amount'}}}]
        }}
    ]
    results = await db.transactions.aggregate(pipeline).to_list(length=1)

    participant_volumes = defaultdict(float)
    if results:
        for deal in results[0]['by_buyer']:
            if deal['_id']: participant_volumes[deal['_id'].lower()] += deal['volume']
        for deal in results[0]['by_seller']:
            if deal['_id']: participant_volumes[deal['_id'].lower()] += deal['volume']

    user_deals_cursor = db.transactions.find({'$or': [{'buyer_username': username}, {'seller_username': username}]})
    user_deals = await user_deals_cursor.to_list(length=None)

    if not user_deals: return f"@{username} have not done any deal in Crypto!"

    p_volume = participant_volumes.get(username_lower, 0.0)
    sorted_participants = sorted(participant_volumes.items(), key=lambda item: item[1], reverse=True)
    user_rank = "Unranked"
    for i, (p_user, _) in enumerate(sorted_participants):
        if p_user == username_lower: user_rank = f"#{i + 1}"; break

    highest_deal = max(t.get('deal_amount', 0) for t in user_deals) if user_deals else 0.0
    return (f"📊 Participant Stats for @{username}\n\n👑 Ranking: {user_rank}\n📈 Total Volume: $ {p_volume:,.2f}\n"
            f"🔢 Total Deals: {len(user_deals)}\n🕜 Ongoing Deals: {sum(1 for t in user_deals if t.get('status') == 'holding')}\n"
            f"⚡️ Highest Deal - $ {highest_deal:,.2f}\n\n📊 Always use @Escrow_Pagal for safer transactions!")

async def _get_user_deal_history_text(username: str, context: ContextTypes.DEFAULT_TYPE) -> str:
    """Generates the deal history text for a given username."""
    db = context.application.persistence.db
    username_lower = username.lower()
    # Case-insensitive search
    regex = re.compile(f'^{re.escape(username)}$', re.IGNORECASE)
    deals_cursor = db.transactions.find({'$or': [{'buyer_username': regex}, {'seller_username': regex}]}).sort([("completed_date", -1), ("received_date", -1)]).limit(20)
    deals = await deals_cursor.to_list(length=20)

    if not deals:
        return f"User @{username} have not done any deal in Crypto."

    text = f"📜 Deal History for @{username}\n(Showing up to 20 most recent)\n"
    for deal in deals:
        role = "Buyer" if (deal.get('buyer_username') or '').lower() == username_lower else "Seller"
        other_party = deal.get('seller_username' if role == "Buyer" else 'buyer_username')
        date_str = deal.get('completed_date', deal['received_date'])
        date = datetime.fromisoformat(date_str).strftime('%d %b %Y')
        status_icon = "✅" if deal['status'] == 'completed' else "⏳"
        text += f"\n{status_icon} {deal['_id']} ({date})\n  - Role: {role}, Other: @{other_party}, Amt: ${deal.get('deal_amount', 0):,.2f}"
    return text

def clear_user_states(context: ContextTypes.DEFAULT_TYPE):
    keys_to_clear = [
        'dashboard_level', 'dashboard_admin_id', 'dashboard_trade_id', 'state',
        'editing_trade_id', 'editing_field', 'broadcast_target', 'broadcast_target_list',
        'delete_trade_id', 'broadcast_from_chat_id', 'broadcast_message_id',
        'reset_challenge_code', 'reset_challenge_deadline', 
        'viewing_target_user_id', 'viewing_target_username' 
    ]
    for key in keys_to_clear: context.user_data.pop(key, None)

async def send_group_selection_keyboard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    buttons = []
    for group_id in ALLOWED_ADMIN_GROUPS:
        try: chat = await context.bot.get_chat(group_id); buttons.append([KeyboardButton(f"{chat.title} ({group_id})")])
        except Exception as e: logger.warning(f"Could not fetch info for group {group_id} for broadcast list: {e}"); buttons.append([KeyboardButton(f"Error fetching group {group_id}")])
    if not buttons: await update.message.reply_text("Could not find any configured groups to broadcast to.", reply_markup=PRIVILEGED_MAIN_KEYBOARD); clear_user_states(context); return
    buttons.append([KeyboardButton(BTN_BC_CANCEL)])
    keyboard = ReplyKeyboardMarkup(buttons, resize_keyboard=True, one_time_keyboard=True)
    await update.message.reply_text("Please select the group you wish to broadcast a message to:", reply_markup=keyboard)

def _generate_excel_sync(transactions: List[dict], users: List[dict], timezone: pytz.BaseTzInfo) -> io.BytesIO:
    users_map = {user['_id']: user for user in users}
    export_data, s_no, total_volume, total_fees, completed_deals, pending_deals = [], 1, 0, 0, 0, 0
    for tx in sorted(transactions, key=lambda x: x['received_date']):
        deal_amount, received_amount, fee = tx.get('deal_amount', 0), tx.get('received_amount', 0), tx.get('fee', 0)
        if tx.get('status') == 'completed': total_volume += deal_amount; total_fees += fee; completed_deals += 1
        else: pending_deals += 1
        created_utc, completed_utc = (datetime.fromisoformat(tx['received_date']) if tx.get('received_date') else None), (datetime.fromisoformat(tx['completed_date']) if tx.get('completed_date') else None)
        admin_info = users_map.get(tx.get('user_id'), {})
        row = {'S.No.': s_no, 'Date (IST)': created_utc.astimezone(timezone).strftime('%d-%m-%Y') if created_utc else 'N/A', 'Time (IST)': created_utc.astimezone(timezone).strftime('%I:%M:%S %p') if created_utc else 'N/A', 'Admin Name': admin_info.get('first_name', f"ID: {tx.get('user_id')}"), 'Deal Amount ($)': deal_amount, 'Received Amount ($)': received_amount, 'Fee ($)': fee, 'Amount Released ($)': tx.get('amount_released', 0), 'Amount Remaining ($)': (received_amount - fee) - tx.get('amount_released', 0), 'Status': tx.get('status', 'N/A').capitalize(), 'Buyer': f"@{tx.get('buyer_username')}" if tx.get('buyer_username') else 'N/A', 'Seller': f"@{tx.get('seller_username')}" if tx.get('seller_username') else 'N/A', 'Trade ID': tx.get('_id'), 'Completed Date (IST)': completed_utc.astimezone(timezone).strftime('%d-%m-%Y') if completed_utc else 'N/A', 'Completed Time (IST)': completed_utc.astimezone(timezone).strftime('%I:%M:%S %p') if completed_utc else 'N/A',}
        export_data.append(row); s_no += 1
    df, summary_df = pd.DataFrame(export_data), pd.DataFrame({'Metric': ['Total Volume (Completed)', 'Total Fees Collected', 'Completed Deals', 'Pending Deals'], 'Value': [f"${total_volume:,.2f}", f"${total_fees:,.2f}", completed_deals, "N/A"]}) # Pending deals from this export only, not all time.
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        summary_df.to_excel(writer, sheet_name='Summary', index=False); df.to_excel(writer, sheet_name='All Transactions', index=False)
        for ws in writer.sheets.values():
            for i, col in enumerate(ws.columns): ws.column_dimensions[get_column_letter(i + 1)].width = max((len(str(cell.value)) for cell in col if cell.value), default=0) + 2
    output.seek(0)
    return output

def _generate_csv_sync(transactions: List[dict], users: List[dict]) -> io.BytesIO:
    users_map = {user['_id']: user for user in users}
    df = pd.DataFrame(transactions)
    if not df.empty:
        df['admin_name'] = df['user_id'].apply(lambda x: users_map.get(x, {}).get('first_name', f'ID: {x}'))
    output = io.StringIO()
    df.to_csv(output, index=False)
    output.seek(0)
    file_bytes = io.BytesIO(output.read().encode('utf-8'))
    file_bytes.seek(0)
    return file_bytes


@privileged_only
async def panel_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    clear_user_states(context); context.user_data.pop('viewing_user_id', None);
    await update.message.reply_text("Welcome, Owner!", reply_markup=PRIVILEGED_MAIN_KEYBOARD)

@privileged_only
async def owner_list_users(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_chat_action(ChatAction.TYPING)
    db = context.application.persistence.db
    all_admin_ids = await get_all_authorized_admin_ids(context)

    other_admin_ids = [uid for uid in all_admin_ids if uid not in PRIVILEGED_USERS]

    if not other_admin_ids:
        await update.message.reply_text("No other admins have interacted with the bot yet.", reply_markup=PRIVILEGED_MAIN_KEYBOARD)
        return

    users_cursor = db.users.find({'_id': {'$in': other_admin_ids}})
    other_admins = await users_cursor.to_list(length=None)

    if not other_admins:
        await update.message.reply_text("No other admin data found in DB, though IDs exist.", reply_markup=PRIVILEGED_MAIN_KEYBOARD)
        return

    buttons = [[KeyboardButton(f"{USER_BUTTON_PREFIX}{udata.get('first_name', udata['_id'])} ({udata['_id']})")] for udata in other_admins]
    buttons.append([KeyboardButton(BTN_OWNER_BACK_TO_MAIN)])
    await update.message.reply_text("Select an admin to view their dashboard:", reply_markup=ReplyKeyboardMarkup(buttons, resize_keyboard=True))

@privileged_only
async def export_menu_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("💾 Export Menu\n\nSelect the format for the data export.", reply_markup=EXPORT_KEYBOARD)

@privileged_only
async def owner_export_data_excel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db = context.application.persistence.db
    await update.message.reply_chat_action(ChatAction.UPLOAD_DOCUMENT)
    await safe_reply_text(update, context, "Fetching data from database...")
    transactions = await db.transactions.find({}).to_list(length=None)
    users = await db.users.find({}).to_list(length=None)

    if not transactions: await safe_reply_text(update, context, "There are no transactions to export."); return

    await safe_reply_text(update, context, "Generating professional Excel report... this may take a moment.")
    try:
        excel_bio = await asyncio.to_thread(_generate_excel_sync, transactions, users, IST)
        await update.message.reply_document(document=excel_bio, filename=f"escrow-report-{datetime.now().strftime('%Y-%m-%d')}.xlsx", caption="Here is your professional data report.")
    except Exception as e: logger.error(f"Failed to export Excel data: {e}", exc_info=True); await safe_reply_text(update, context, f"An error occurred during Excel export: {e}")

@privileged_only
async def owner_export_data_csv(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db = context.application.persistence.db
    await update.message.reply_chat_action(ChatAction.UPLOAD_DOCUMENT)
    await safe_reply_text(update, context, "Fetching data from database...")
    transactions = await db.transactions.find({}).to_list(length=None)
    users = await db.users.find({}).to_list(length=None)

    if not transactions: await safe_reply_text(update, context, "There are no transactions to export."); return

    await safe_reply_text(update, context, "Generating CSV report...")
    try:
        csv_bio = await asyncio.to_thread(_generate_csv_sync, transactions, users)
        await update.message.reply_document(document=csv_bio, filename=f"escrow-report-{datetime.now().strftime('%Y-%m-%d')}.csv", caption="Here is your CSV data report.")
    except Exception as e: logger.error(f"Failed to export CSV data: {e}", exc_info=True); await safe_reply_text(update, context, f"An error occurred during CSV export: {e}")

@privileged_only
async def broadcast_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['state'] = 'awaiting_broadcast_target'
    await update.message.reply_text("🚀 Broadcast Menu\n\nWho should receive this message?", reply_markup=BROADCAST_KEYBOARD)

@privileged_only
async def delete_deal_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['state'] = 'awaiting_trade_id_for_delete'
    await update.message.reply_text("🗑️ Please send the Trade ID of the deal you want to permanently delete.\n\n⚠️ *This action is irreversible.*", parse_mode=ParseMode.MARKDOWN)

async def _run_broadcast(context: ContextTypes.DEFAULT_TYPE, owner_id: int, target_list: List[int], from_chat_id: int, message_id: int):
    success, blocked, fail, total = 0, 0, 0, len(target_list)
    await context.bot.send_message(owner_id, f"🚀 Starting broadcast to {total} targets...")
    for target_id in target_list:
        try: await context.bot.copy_message(chat_id=target_id, from_chat_id=from_chat_id, message_id=message_id); success += 1
        except Forbidden: blocked += 1
        except BadRequest as e: fail += 1; logger.warning(f"Broadcast failed for target {target_id} due to BadRequest: {e}")
        except Exception as e: fail += 1; logger.error(f"Broadcast failed for target {target_id}: {e}")
        await asyncio.sleep(0.1)
    report = f"✅ Broadcast Complete!\n\n📤 Sent: {success}\n🚫 Blocked/Left: {blocked}\n❌ Failed: {fail}\nTotal: {total}"
    await context.bot.send_message(owner_id, report)

async def owner_all_admin_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_chat_action(ChatAction.TYPING)
    db = context.application.persistence.db

    pipeline = [
        {'$match': {'status': 'completed'}},
        {'$group': {
            '_id': '$user_id',
            'volume': {'$sum': '$deal_amount'},
            'fees': {'$sum': '$fee'},
            'count': {'$sum': 1}
        }},
        {'$sort': {'volume': -1}}
    ]
    admin_stats_list = await db.transactions.aggregate(pipeline).to_list(length=None)

    if not admin_stats_list: await safe_reply_text(update, context, "No completed deals found to generate admin stats."); return

    admin_ids = [stat['_id'] for stat in admin_stats_list]
    users_cursor = db.users.find({'_id': {'$in': admin_ids}})
    users_map = {user['_id']: user for user in await users_cursor.to_list(length=None)}

    text = "🏆 All-Time Admin Leaderboard (Completed Deals)\n"
    for stats in admin_stats_list:
        admin_id = stats['_id']
        name = users_map.get(admin_id, {}).get('first_name', f"ID {admin_id}")
        text += f"\n- {name}:\n  📈 Vol: ${stats['volume']:,.2f} | 💰 Fees: ${stats['fees']:,.2f} | 🔢 Deals: {stats['count']}"
    await update.message.reply_text(text)

async def show_participant_stats(update: Update, context: ContextTypes.DEFAULT_TYPE): await update.message.reply_text(await _get_participant_stats_text(update.effective_user, context))

async def show_participant_history(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not (username := update.effective_user.username):
        await safe_reply_text(update, context, "Please set a Telegram username to view your deal history.")
        return
    history_text = await _get_user_deal_history_text(username, context)
    await safe_reply_text(update, context, history_text)

@blacklist_manager_only
async def blacklist_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args: await safe_reply_text(update, context, "Usage: /blacklist <address> [reason]"); return
    item = context.args[0]; reason = " ".join(context.args[1:]) or "No reason provided."

    settings = await get_settings_doc(context)
    if item in settings.get("blacklist", {}):
        await safe_reply_text(update, context, f"Identifier `{item}` is already blacklisted."); return

    update_payload = {
        "$set": {
            f"blacklist.{item}": {"reason": reason, "added_by": update.effective_user.id, "date_added": datetime.now(pytz.utc).isoformat()}
        }
    }
    await update_settings_doc(context, update_payload)

    await safe_reply_text(update, context, f"✅ Identifier `{item}` has been blacklisted.", parse_mode=ParseMode.MARKDOWN)
    admin_user = update.effective_user; alert_text = (f"🚨 **New Blacklist Entry** 🚨\n\n" f"👤 **Added by:** {admin_user.mention_html()} (`{admin_user.id}`)\n" f"📝 **Address/ID:** `{html.escape(item)}`\n" f"🚫 **Reason:** {html.escape(reason)}")
    for manager_id in BLACKLIST_MANAGERS:
        try: await context.bot.send_message(manager_id, alert_text, parse_mode=ParseMode.HTML)
        except Exception as e: logger.error(f"Failed to send new blacklist entry alert to manager {manager_id}: {e}")

@blacklist_manager_only
async def unblacklist_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args: await safe_reply_text(update, context, "Usage: /unblacklist <address>"); return
    item = context.args[0]

    settings = await get_settings_doc(context)
    if item in settings.get("blacklist", {}):
        await update_settings_doc(context, {"$unset": {f"blacklist.{item}": ""}})
        await safe_reply_text(update, context, f"✅ Identifier `{item}` has been unblacklisted.", parse_mode=ParseMode.MARKDOWN)
    else:
        await safe_reply_text(update, context, f"Identifier `{item}` was not found in the blacklist.", parse_mode=ParseMode.MARKDOWN)

@blacklist_manager_only
async def view_blacklist_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    settings = await get_settings_doc(context)
    blacklist = settings.get("blacklist", {})
    if not blacklist: await safe_reply_text(update, context, "The blacklist is empty."); return

    user_ids = {data.get('added_by') for data in blacklist.values() if data.get('added_by')}
    db = context.application.persistence.db
    users_cursor = db.users.find({'_id': {'$in': list(user_ids)}})
    users_map = {user['_id']: user for user in await users_cursor.to_list(length=None)}

    text = "🚫 **Blacklist**\n\n"
    for item, data in blacklist.items():
        admin_id = data.get('added_by')
        admin_name = users_map.get(admin_id, {}).get('first_name', f"ID {admin_id}")
        text += f"- `{item}`\n  Reason: {escape_markdown_v1(data.get('reason'))}\n  Added by: {escape_markdown_v1(admin_name)}\n"
    await safe_reply_text(update, context, text, parse_mode=ParseMode.MARKDOWN)

async def scan_for_blacklisted_addresses(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not (update.message and update.message.text):
        return

    blacklisted_item, reason = await _scan_message_for_blacklist(update.message, context)

    if blacklisted_item:
        user, chat = update.effective_user, update.effective_chat
        alert_text = (
            f"🚨 **BLACKLIST ALERT** 🚨\n\n"
            f"A blacklisted crypto address was just posted.\n\n"
            f"👤 **User:** {user.mention_html()}\n"
            f"🔗 **Username:** @{user.username or 'N/A'}\n"
            f"🏢 **Group:** {html.escape(chat.title or 'Unknown')}\n"
            f"📝 **Address:** `{html.escape(blacklisted_item)}`\n"
            f"🚫 **Reason:** {html.escape(reason)}"
        )
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("Go to message", url=update.message.link)]]) if update.message.link else None

        for manager_id in BLACKLIST_MANAGERS:
            try:
                await context.bot.send_message(manager_id, alert_text, reply_markup=keyboard, parse_mode=ParseMode.HTML)
            except Exception as e:
                logger.error(f"Failed to send blacklist alert to manager {manager_id}: {e}")
        return

async def sticker_removal_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not (update.message and update.message.sticker): return
    settings = await get_settings_doc(context)
    removable_stickers = settings.get("removable_stickers", {})
    if update.message.sticker.file_unique_id in removable_stickers:
        try: await update.message.delete()
        except Exception as e: logger.warning(f"Failed to delete sticker in chat {update.effective_chat.id}: {e}")

async def dm_message_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or update.effective_chat.type != 'private': return
    user_state, user, text = context.user_data.get('state'), update.effective_user, update.message.text

    # --- RESET BOT SEQUENCE ---
    if user.id == DEVELOPER_ID and text and user_state and user_state.startswith('reset_layer_'):
        if user_state == 'reset_layer_1':
            if text == "I understand this is irreversible and will wipe all data.":
                challenge_code = ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(6))
                deadline = time.time() + 20
                context.user_data['state'] = 'reset_layer_2'
                context.user_data['reset_challenge_code'] = challenge_code
                context.user_data['reset_challenge_deadline'] = deadline
                await update.message.reply_text(
                    f"⚠️ *Layer 3/5: Timed Challenge*\n\n"
                    f"To proceed, reply with the following code within *20 seconds*:\n\n"
                    f"`{challenge_code}`",
                    parse_mode=ParseMode.MARKDOWN
                )
            else:
                clear_user_states(context)
                await update.message.reply_text("❌ Incorrect confirmation text. Reset process aborted.", reply_markup=PRIVILEGED_MAIN_KEYBOARD)
            return

        elif user_state == 'reset_layer_2':
            deadline = context.user_data.get('reset_challenge_deadline', 0)
            challenge_code = context.user_data.get('reset_challenge_code')
            if time.time() > deadline:
                clear_user_states(context)
                await update.message.reply_text("❌ Time limit exceeded. Reset process aborted.", reply_markup=PRIVILEGED_MAIN_KEYBOARD)
            elif text == challenge_code:
                context.user_data['state'] = 'reset_layer_3'
                await update.message.reply_text(
                    f"⚠️ *Layer 4/5: Target Verification*\n\n"
                    f"Please confirm the bot you are resetting by typing its full username (e.g., `@{context.bot_data.get('bot_username')}`).",
                    parse_mode=ParseMode.MARKDOWN
                )
            else:
                clear_user_states(context)
                await update.message.reply_text("❌ Incorrect code. Reset process aborted.", reply_markup=PRIVILEGED_MAIN_KEYBOARD)
            return

        elif user_state == 'reset_layer_3':
            expected_username = f"@{context.bot_data.get('bot_username')}"
            if text == expected_username:
                context.user_data['state'] = 'reset_layer_4'
                await update.message.reply_text(
                    f"⚠️ *Layer 5/5: Final Authorization*\n\n"
                    f"This is the final step. Enter the secret reset key to permanently wipe all bot data.",
                    parse_mode=ParseMode.MARKDOWN
                )
            else:
                clear_user_states(context)
                await update.message.reply_text(f"❌ Incorrect username. Expected `{expected_username}`. Reset process aborted.", reply_markup=PRIVILEGED_MAIN_KEYBOARD, parse_mode=ParseMode.MARKDOWN)
            return

        elif user_state == 'reset_layer_4':
            if text == "474":
                logger.critical(f"Data reset initiated by Developer (ID: {user.id})")

                
                db = context.application.persistence.db
                await db.transactions.delete_many({})
                await db.users.delete_many({})
                await db.settings.delete_many({})
                await db.user_data.delete_many({})
                await db.chat_data.delete_many({})

                
                context.bot_data.clear()

                clear_user_states(context)

                await update.message.reply_text(
                    "✅ *RESET COMPLETE*. All bot data has been wiped from MongoDB. The bot is now in a fresh state.",
                    reply_markup=PRIVILEGED_MAIN_KEYBOARD
                )

                if OWNER_ID != DEVELOPER_ID:
                    try:
                        await context.bot.send_message(
                            OWNER_ID,
                            f"‼️ *CRITICAL ALERT* ‼️\n\nThe bot's data has been completely reset by the developer (ID: {DEVELOPER_ID})."
                        )
                    except Exception:
                        logger.error(f"Failed to send reset notification to owner {OWNER_ID}")
            else:
                clear_user_states(context)
                await update.message.reply_text("❌ Incorrect final key. Reset process aborted.", reply_markup=PRIVILEGED_MAIN_KEYBOARD)
            return

    if user_state in ['awaiting_sticker_for_removal', 'awaiting_sticker_for_unremoval']:
        try:
            if update.message.sticker:
                sticker_uid = update.message.sticker.file_unique_id
                sticker_fid = update.message.sticker.file_id
                is_removal = (user_state == 'awaiting_sticker_for_removal')

                if is_removal:
                    await update_settings_doc(context, {"$set": {f"removable_stickers.{sticker_uid}": sticker_fid}})
                    await update.message.reply_text("✅ Sticker added to removal list.")
                else:
                    await update_settings_doc(context, {"$unset": {f"removable_stickers.{sticker_uid}": ""}})
                    await update.message.reply_text("✅ Sticker removed from the removal list.")
            else: await update.message.reply_text("⚠️ Operation cancelled. You did not send a sticker.")
        finally: clear_user_states(context)
        return

    if user.id in PRIVILEGED_USERS:
        
        if user_state == 'awaiting_username_for_view':
            username_to_view = text.strip().lstrip('@')
            db = context.application.persistence.db
            
            regex = re.compile(f'^{re.escape(username_to_view)}$', re.IGNORECASE)
            target_user_doc = await db.users.find_one({'username': regex})

            if target_user_doc:
                target_user_id = target_user_doc['_id']
                context.user_data['state'] = 'viewing_target_user'
                context.user_data['viewing_target_user_id'] = target_user_id
                context.user_data['viewing_target_username'] = username_to_view

                viewing_keyboard = ReplyKeyboardMarkup([
                    [KeyboardButton(f"{BTN_VIEW_DEALS_PREFIX} @{username_to_view}'s Deals")],
                    [KeyboardButton(f"{BTN_SEND_DM_PREFIX} @{username_to_view}")],
                    [KeyboardButton(BTN_OWNER_BACK_TO_MAIN)]
                ], resize_keyboard=True)

                await update.message.reply_text(
                    f"👁️ Now viewing user @{username_to_view} (ID: `{target_user_id}`). Select an action.",
                    reply_markup=viewing_keyboard,
                    parse_mode=ParseMode.MARKDOWN
                )
            else:
                await update.message.reply_text(
                    f"❌ User @{username_to_view} not found in the bot's database. They must interact with the bot at least once."
                )
                await panel_command(update, context) 
            return

        elif user_state == 'viewing_target_user':
            target_id = context.user_data.get('viewing_target_user_id')
            target_username = context.user_data.get('viewing_target_username')

            if not target_id or not target_username:
                await update.message.reply_text("Error: Viewing session expired. Please start again.")
                await panel_command(update, context)
                return

            if text == f"{BTN_VIEW_DEALS_PREFIX} @{target_username}'s Deals":
                history_text = await _get_user_deal_history_text(target_username, context)
                await update.message.reply_text(history_text)
            elif text == f"{BTN_SEND_DM_PREFIX} @{target_username}":
                context.user_data['state'] = 'awaiting_dm_for_target_user'
                await update.message.reply_text(
                    f"Please send the message you want to forward to @{target_username}. You can send text, photos, stickers, etc. /cancel to abort."
                )
            elif text == BTN_OWNER_BACK_TO_MAIN:
                await panel_command(update, context)
            else:
                 await update.message.reply_text("Invalid selection. Please use the buttons provided.")
            return

        elif user_state == 'awaiting_dm_for_target_user':
            target_id = context.user_data.get('viewing_target_user_id')
            if not target_id:
                await update.message.reply_text("Error: Target user not found in session. Please start again.")
                await panel_command(update, context)
                return

            try:
                await context.bot.copy_message(
                    chat_id=target_id,
                    from_chat_id=update.effective_chat.id,
                    message_id=update.message.message_id
                )
                await update.message.reply_text("✅ Message sent to the user.")
            except Forbidden:
                await update.message.reply_text("❌ Failed to send message. The user may have blocked the bot.")
            except Exception as e:
                await update.message.reply_text(f"❌ An error occurred: {e}")
                logger.error(f"Failed to send DM to target {target_id} from owner: {e}")

            context.user_data['state'] = 'viewing_target_user'
            return

        dashboard_level = context.user_data.get('dashboard_level')
        if dashboard_level == 'admin_list' and text.startswith(DASH_ADMIN_PREFIX):
            try: admin_id = int(re.search(r'\((\d+)\)', text).group(1)); await show_deals_for_admin(update, context, admin_id)
            except (AttributeError, ValueError): await update.message.reply_text("Invalid admin selection. Please use the buttons.")
            return
        if dashboard_level == 'deal_list':
            if text.startswith(DASH_DEAL_PREFIX): trade_id = text.removeprefix(DASH_DEAL_PREFIX).strip(); await show_deal_details(update, context, trade_id)
            elif text == BTN_DASH_BACK_TO_ADMINS: await holdings_dashboard_command(update, context)
            else: await update.message.reply_text("Please select a deal or go back.")
            return
        if dashboard_level == 'deal_details':
            if text == BTN_DASH_FORCE_RELEASE:
                trade_id = context.user_data.get('dashboard_trade_id')
                if trade_id: await force_release_deal(update, context, trade_id)
                else: await update.message.reply_text("Error: Trade ID not found in session.")
            elif text == BTN_DASH_BACK_TO_DEALS:
                admin_id = context.user_data.get('dashboard_admin_id')
                if admin_id: await show_deals_for_admin(update, context, admin_id)
                else: await holdings_dashboard_command(update, context)
            else: await update.message.reply_text("Please use the buttons provided.")
            return
        if user_state == 'awaiting_broadcast_target':
            target_map = {BTN_BC_SELECT_GROUP: 'select_group', BTN_BC_ADMIN_DMS: 'admins', BTN_BC_USER_DMS: 'users', BTN_BC_ALL_DMS: 'all_dms', BTN_BC_CANCEL: 'cancel'}
            if text in target_map:
                target = target_map[text]
                if target == 'cancel': clear_user_states(context); await update.message.reply_text("Broadcast cancelled.", reply_markup=PRIVILEGED_MAIN_KEYBOARD); return
                if target == 'select_group': context.user_data['state'] = 'awaiting_broadcast_group_selection'; await send_group_selection_keyboard(update, context); return
                context.user_data.update({'broadcast_target': target, 'state': 'awaiting_broadcast_message'}); await update.message.reply_text(f"✅ Target set to: *{text}*.\n\nNow, send me the message to broadcast (text, sticker, photo, etc.).", parse_mode=ParseMode.MARKDOWN)
            else: await update.message.reply_text("Invalid selection. Please use the buttons provided.")
            return
        elif user_state == 'awaiting_broadcast_group_selection':
            if text == BTN_BC_CANCEL: clear_user_states(context); await update.message.reply_text("Broadcast cancelled.", reply_markup=PRIVILEGED_MAIN_KEYBOARD); return
            if match := re.search(r'\((\-?\d+)\)$', text):
                group_id = int(match.group(1)); group_name = text.split('(')[0].strip()
                context.user_data['broadcast_target_list'] = [group_id]; context.user_data['state'] = 'awaiting_broadcast_message'
                await update.message.reply_text(f"✅ Target group selected: *{html.escape(group_name)}*.\n\nNow, send me the message to broadcast (text, sticker, photo, etc.).", parse_mode=ParseMode.MARKDOWN)
            else: await update.message.reply_text("Invalid selection. Please click one of the group buttons or cancel.")
            return
        elif user_state == 'awaiting_broadcast_message':
            context.user_data['broadcast_from_chat_id'] = update.effective_chat.id; context.user_data['broadcast_message_id'] = update.message.message_id
            await context.bot.copy_message(chat_id=update.effective_chat.id, from_chat_id=update.effective_chat.id, message_id=update.message.message_id)
            await update.message.reply_text("This is a preview of your broadcast. Are you sure you want to send it?", reply_markup=CONFIRM_BROADCAST_KEYBOARD)
            context.user_data['state'] = 'awaiting_broadcast_confirmation'; return
        elif user_state == 'awaiting_broadcast_confirmation':
            if text == BTN_BC_CONFIRM_YES:
                target_list = []
                if 'broadcast_target_list' in context.user_data: target_list = context.user_data['broadcast_target_list']
                else:
                    target_type = context.user_data.get('broadcast_target')
                    all_authorized_users = await get_all_authorized_admin_ids(context)
                    db = context.application.persistence.db
                    all_db_users = await db.users.find({}, {'_id': 1}).to_list(length=None)
                    all_db_user_ids = {u['_id'] for u in all_db_users}

                    if target_type == 'admins': target_list = [uid for uid in all_db_user_ids if uid in all_authorized_users]
                    elif target_type == 'users': target_list = [uid for uid in all_db_user_ids if uid not in all_authorized_users]
                    elif target_type == 'all_dms': target_list = list(all_db_user_ids)
                from_chat_id = context.user_data.get('broadcast_from_chat_id'); message_id = context.user_data.get('broadcast_message_id')
                if not target_list or not from_chat_id or not message_id:
                    await update.message.reply_text("Error: Broadcast data is missing. Please start over.", reply_markup=PRIVILEGED_MAIN_KEYBOARD); clear_user_states(context); return
                await update.message.reply_text("Confirmation received. Starting broadcast...", reply_markup=PRIVILEGED_MAIN_KEYBOARD)
                asyncio.create_task(_run_broadcast(context, user.id, target_list, from_chat_id, message_id))
            else: await update.message.reply_text("Broadcast cancelled.", reply_markup=PRIVILEGED_MAIN_KEYBOARD)
            clear_user_states(context); return
        if user_state == 'awaiting_trade_id_for_delete':
            trade_id = text.strip()
            deal = await context.application.persistence.db.transactions.find_one({"_id": trade_id})
            if not deal: await update.message.reply_text("❌ Trade ID not found. Try again or /cancel."); return
            context.user_data.update({'delete_trade_id': trade_id, 'state': 'awaiting_delete_confirmation'});
            await update.message.reply_text(f"⚠️ **FINAL CONFIRMATION** ⚠️\n\nYou are about to permanently delete deal {trade_id}.\nBuyer: @{deal.get('buyer_username', 'N/A')} | Seller: @{deal.get('seller_username', 'N/A')}\n\nTo confirm, reply with:\n`YES DELETE`", parse_mode=ParseMode.MARKDOWN); return
        if user_state == 'awaiting_delete_confirmation':
            if (trade_id := context.user_data.get('delete_trade_id')) and text == "YES DELETE":
                deleted_deal = await context.application.persistence.db.transactions.find_one_and_delete({"_id": trade_id})
                if deleted_deal:
                    await update.message.reply_text(f"✅ Deal {trade_id} has been permanently deleted.", reply_markup=PRIVILEGED_MAIN_KEYBOARD)
                    log_msg = f"🗑️ Deal Deleted by {user.mention_html()} (<code>{user.id}</code>)\n\n<b>Trade ID:</b> {trade_id}\n<pre>{html.escape(json.dumps(deleted_deal, indent=2, default=str))}</pre>"
                    for uid in PRIVILEGED_USERS:
                        try: await context.bot.send_message(chat_id=uid, text=log_msg, parse_mode=ParseMode.HTML)
                        except Exception as e: logger.error(f"Failed to send delete log to {uid}: {e}")
                else: await update.message.reply_text("Deal was already deleted.", reply_markup=PRIVILEGED_MAIN_KEYBOARD)
            else: await update.message.reply_text("❌ Deletion cancelled. Incorrect confirmation.", reply_markup=PRIVILEGED_MAIN_KEYBOARD)
            clear_user_states(context); return
        if user_state == 'awaiting_trade_id_for_edit':
            trade_id = text.strip()
            deal = await context.application.persistence.db.transactions.find_one({"_id": trade_id})
            if not deal: await update.message.reply_text("❌ Trade ID not found. Try again or /cancel."); return
            context.user_data.update({'editing_trade_id': trade_id, 'state': 'editing_deal'})
            await update.message.reply_text(_get_deal_details_for_edit(deal), reply_markup=_get_deal_edit_keyboard(trade_id), parse_mode=ParseMode.HTML); return
        if user_state == 'awaiting_new_value_for_edit': await process_deal_edit_value(update, context); return

    if not text: return
    await register_user(update, context)
    is_privileged_viewing = user.id in PRIVILEGED_USERS and 'viewing_user_id' in context.user_data

    if user.id in PRIVILEGED_USERS and not is_privileged_viewing:
        if text == BTN_OWNER_LIST_USERS: await owner_list_users(update, context)
        elif text == BTN_OWNER_GLOBAL_STATS: await update.message.reply_text(await _get_global_stats_text(context))
        elif text == BTN_OWNER_ALL_ADMIN_STATS: await owner_all_admin_stats(update, context)
        elif text == BTN_OWNER_EXPORT_MENU: await export_menu_command(update, context)
        elif text == BTN_OWNER_EXPORT_EXCEL: await owner_export_data_excel(update, context)
        elif text == BTN_OWNER_EXPORT_CSV: await owner_export_data_csv(update, context)
        elif text == BTN_OWNER_BROADCAST: await broadcast_command(update, context)
        elif text == BTN_OWNER_DELETE_DEAL: await delete_deal_command(update, context)
        elif text == BTN_OWNER_HOLDINGS_DASHBOARD: await holdings_dashboard_command(update, context)
        elif text == BTN_OWNER_BACK_TO_MAIN: await panel_command(update, context)
        elif text == BTN_BLACKLIST_MENU: await update.message.reply_text("🚫 Blacklist Management", reply_markup=BLACKLIST_KEYBOARD)
        elif text == BTN_OWNER_DATA_EDITOR: await data_editor_command(update, context)
        elif text == BTN_OWNER_VIEW_USER: await view_user_command(update, context)
        elif text.startswith(USER_BUTTON_PREFIX):
            try:
                target_user_id = int(re.search(r'\((\d+)\)', text).group(1))
                context.user_data['viewing_user_id'] = target_user_id
                target_user_doc = await context.application.persistence.db.users.find_one({'_id': target_user_id})
                target_name = target_user_doc.get('first_name', target_user_id) if target_user_doc else target_user_id
                await update.message.reply_text(f"👁️ Now viewing dashboard for *{target_name}*.", reply_markup=OWNER_VIEWING_KEYBOARD, parse_mode=ParseMode.MARKDOWN)
            except (AttributeError, ValueError): await update.message.reply_text("Invalid user button format.")
        return

    target_user_id = context.user_data.get('viewing_user_id', user.id)
    is_admin_or_viewing = await is_authorized_admin(target_user_id, context)

    if not is_admin_or_viewing and not is_privileged_viewing:
        if text == BTN_PARTICIPANT_STATS: await show_participant_stats(update, context)
        elif text == BTN_PARTICIPANT_HISTORY: await show_participant_history(update, context)
        else: await start_command(update, context)
    else:
        reply_text, reply_markup = None, None
        active_back_button = BTN_OWNER_BACK_TO_LIST if is_privileged_viewing else BTN_BACK
        if text == BTN_MY_HOLDING: reply_text = await _get_holding_text(target_user_id, context)
        elif text == BTN_MY_PENDING: reply_text = await _get_pending_text(target_user_id, context)
        elif text == BTN_MY_VOLUME: reply_markup = ReplyKeyboardMarkup([[BTN_VOLUME_TODAY, BTN_VOLUME_WEEKLY], [BTN_VOLUME_MONTHLY, BTN_VOLUME_ALL_TIME], [KeyboardButton(active_back_button)]], resize_keyboard=True)
        elif text == BTN_MY_FEES: reply_markup = ReplyKeyboardMarkup([[BTN_FEES_TODAY, BTN_FEES_WEEKLY], [BTN_FEES_MONTHLY, BTN_FEES_ALL_TIME], [KeyboardButton(active_back_button)]], resize_keyboard=True)
        elif text == active_back_button:
            if is_privileged_viewing: context.user_data.pop('viewing_user_id'); await owner_list_users(update, context)
            else: await start_command(update, context)
            return
        elif "Volume" in text: reply_text = await get_stats_text(target_user_id, context, 'received_amount', text.split("'s ")[0].split(" ")[0].lower().replace("all-time", "all_time"))
        elif "Fees" in text: reply_text = await get_stats_text(target_user_id, context, 'fee', text.split("'s ")[0].split(" ")[0].lower().replace("all-time", "all_time"))
        if reply_text: await update.message.reply_text(reply_text)
        elif reply_markup: await update.message.reply_text(f"Viewing {text.lower()}:", reply_markup=reply_markup)

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await register_user(update, context)
    clear_user_states(context)
    context.user_data.pop('viewing_user_id', None)
    if user.id in PRIVILEGED_USERS: await panel_command(update, context)
    elif await is_authorized_admin(user.id, context): await update.message.reply_text(f"🙏🏻 Welcome, Admin {user.first_name}!", reply_markup=ADMIN_KEYBOARD)
    else: await update.message.reply_text(f"🙏🏻 Welcome, {user.first_name}! This is your personal deal dashboard.", reply_markup=PARTICIPANT_KEYBOARD)

@privileged_only
async def view_user_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['state'] = 'awaiting_username_for_view'
    await update.message.reply_text("Please send the @username of the user you wish to view.")

async def reset_bot_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != DEVELOPER_ID: logger.warning(f"Unauthorized reset attempt by user ID: {update.effective_user.id}"); return
    context.user_data['state'] = 'reset_layer_1'
    await update.message.reply_text("⚠️ *WARNING: BOT DATA RESET INITIATED* ⚠️\n\nReply with:\n`I understand this is irreversible and will wipe all data.`", parse_mode=ParseMode.MARKDOWN)

@admin_only
async def add_deal_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await register_user(update, context)
    replied_message = update.message.reply_to_message
    if not replied_message: await safe_reply_text(update, context, "Please reply to the 'DEAL INFO' message."); return

    
    if replied_message.from_user.is_bot:
        await safe_reply_text(update, context, "❌ Please reply to the original user's 'DEAL INFO' message, not the bot's message.")
        return

    settings = await get_settings_doc(context)
    if replied_message.message_id in settings.get("processed_message_ids", []):
        await safe_reply_text(update, context, "This deal has already been processed."); return

    if not context.args: await safe_reply_text(update, context, "Usage: /add <received_amount>\nExample: /add 1.2k"); return
    try: received_amount = parse_shorthand_amount(context.args[0]); assert received_amount > 0
    except (ValueError, AssertionError): await safe_reply_text(update, context, "Invalid amount format."); return

    
    
    user_id_str = str(update.effective_user.id)
    context.chat_data[user_id_str] = {
        'received_amount': received_amount, 'replied_message_id': replied_message.message_id,
        'admin_user_id': update.effective_user.id, 'admin_username': update.effective_user.username,
        'admin_first_name': update.effective_user.first_name }

    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("Fee: 1%", callback_data="fee_select_1.0"), InlineKeyboardButton("Fee: 0.7%", callback_data="fee_select_0.7")]])
    await update.message.reply_text("Please select the fee for this deal:", reply_markup=keyboard, reply_to_message_id=update.message.message_id)

    try: await update.message.delete()
    except Exception as e: logger.warning(f"Could not delete /add command message in chat {update.effective_chat.id}: {e}")

async def fee_selection_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query; await query.answer()
    admin_user_id, chat_id = query.from_user.id, query.message.chat.id
    
    
    admin_user_id_str = str(admin_user_id)
    temp_deal_info = context.chat_data.pop(admin_user_id_str, None)

    if not temp_deal_info: 
        await query.edit_message_text("Error: Could not find original deal information or it has expired.")
        return
        
    await query.delete_message()

    received_amount, replied_message_id, fee_percentage = temp_deal_info['received_amount'], temp_deal_info['replied_message_id'], float(query.data.split('_')[-1])
    db = context.application.persistence.db

    try:
        temp_chat_id_for_forward = context.bot_data.get('temp_chat_id', query.from_user.id)
        forwarded_message = await context.bot.forward_message(chat_id=temp_chat_id_for_forward, from_chat_id=chat_id, message_id=replied_message_id)
        original_text = forwarded_message.text or forwarded_message.caption or ""
        b_user, s_user = extract_deal_participants(forwarded_message)
        await forwarded_message.delete()
        if not original_text: raise ValueError("Replied message has no text.")
    except Exception as e:
        logger.error(f"Could not re-fetch replied message {replied_message_id} in chat {chat_id}: {e}")
        await context.bot.send_message(chat_id, "Error: Could not re-fetch original deal info."); return

    if not (deal_amount_match := re.search(r"amount\s*[:=]\s*(.+)", original_text, re.I)):
        await context.bot.send_message(chat_id, "❌ Error: Could not find `DEAL AMOUNT` in replied message."); return
    raw_deal_amount_str = deal_amount_match.group(1).strip()
    try: deal_amount = parse_shorthand_amount(raw_deal_amount_str)
    except ValueError: await context.bot.send_message(chat_id, f"❌ Error: Invalid format for deal amount."); return

    fee, trade_id = deal_amount * (fee_percentage / 100.0), generate_trade_id()
    escrowed_by = f"@{temp_deal_info['admin_username'] or temp_deal_info['admin_first_name']}"

    deal_data = {
        '_id': trade_id, 'user_id': admin_user_id, 'chat_id': chat_id, 'deal_amount': deal_amount,
        'received_amount': received_amount, 'fee': fee, 'amount_released': 0.0, 'status': 'holding',
        'received_date': datetime.now(pytz.utc).isoformat(), 'completed_date': None,
        'escrowed_by_username': escrowed_by, 'original_message_id': replied_message_id,
        'buyer_username': b_user, 'seller_username': s_user, 'deal_info_raw_text': original_text
    }
    deal_text = _generate_deal_message_text(deal_data)

    try: sent = await context.bot.send_message(chat_id, deal_text, reply_to_message_id=replied_message_id, parse_mode=ParseMode.HTML)
    except BadRequest: sent = await context.bot.send_message(chat_id, deal_text, parse_mode=ParseMode.HTML)

    deal_data['bot_deal_message_id'] = sent.message_id
    await db.transactions.insert_one(deal_data)
    await update_settings_doc(context, {"$push": {"processed_message_ids": replied_message_id}})

    if PVT_RCVD_LOG_CHANNEL_ID:
        try:
            log_text = _generate_pvt_rcvd_log_text(deal_data, temp_deal_info['admin_first_name'])
            log_msg = await context.bot.send_message(chat_id=PVT_RCVD_LOG_CHANNEL_ID, text=log_text, parse_mode=ParseMode.HTML)
            await db.transactions.update_one({'_id': trade_id}, {'$set': {'pvt_rcvd_log_message_id': log_msg.message_id}})
        except Exception as e: logger.error(f"Failed to send/update pvt received log for {trade_id}: {e}")

@admin_only
async def close_deal_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    replied_msg = update.message.reply_to_message
    if not replied_msg:
        await safe_reply_text(update, context, "Please reply to the original 'DEAL INFO' message to use this command.")
        return

    
    if replied_msg.from_user.is_bot and replied_msg.from_user.id == context.bot.id:
        await safe_reply_text(update, context, "❌ Please reply to the original user's 'DEAL INFO' message to close a deal, not the bot's deal form.")
        return

    db = context.application.persistence.db
    deal = await db.transactions.find_one({
        'chat_id': replied_msg.chat.id,
        'original_message_id': replied_msg.message_id
    })

    if not deal:
        await safe_reply_text(update, context, "Couldn't identify an active deal from the replied-to 'DEAL INFO' message.")
        return

    trade_id = deal['_id']
    releaser = update.effective_user
    if deal.get('user_id') != releaser.id and releaser.id not in PRIVILEGED_USERS:
        await safe_reply_text(update, context, "❌ Only the original escrower or a bot owner can modify this deal.")
        return

    if deal['status'] == 'completed':
        await safe_reply_text(update, context, f"Deal {trade_id} is already completed.")
        return

    if not context.args:
        await safe_reply_text(update, context, "❗️Usage: /close <amount>"); return

    try: amount_to_close = parse_shorthand_amount(context.args[0]); assert amount_to_close > 0
    except (ValueError, IndexError, AssertionError):
        await safe_reply_text(update, context, "Invalid amount format."); return

    releasable_now = deal['received_amount'] - deal['fee'] - deal['amount_released']
    if amount_to_close > (releasable_now + 0.01):
        await safe_reply_text(update, context, f"Error: Cannot close ${amount_to_close:,.2f}. Only ${releasable_now:,.2f} is remaining.")
        return

    update_result = await db.transactions.find_one_and_update(
        {'_id': trade_id},
        {'$inc': {'amount_released': amount_to_close}},
        return_document=True
    )
    deal = update_result 

    remaining = deal['received_amount'] - deal['fee'] - deal['amount_released']
    deal_participants_text = f"Buyer : @{deal.get('buyer_username', 'N/A')}\nSeller : @{deal.get('seller_username', 'N/A')}"

    if PVT_RELEASE_LOG_CHANNEL_ID:
        try:
            log_text = _generate_pvt_release_log_text(deal, amount_to_close, releaser.first_name, releaser.id)
            await context.bot.send_message(chat_id=PVT_RELEASE_LOG_CHANNEL_ID, text=log_text, parse_mode=ParseMode.HTML)
        except Exception as e: logger.error(f"Failed to send private release log for {trade_id}: {e}")

    if remaining < 0.01:
        await db.transactions.update_one(
            {'_id': trade_id},
            {'$set': {'status': 'completed', 'completed_date': datetime.now(pytz.utc).isoformat()}}
        )
        deal['status'] = 'completed' 

        if PUBLIC_LOG_CHANNEL_ID:
            try:
                public_log_msg = await context.bot.send_message(chat_id=PUBLIC_LOG_CHANNEL_ID, text=_generate_public_log_text(deal, deal['amount_released'], releaser.first_name, releaser.id))
                await db.transactions.update_one({'_id': trade_id}, {'$set': {'public_log_message_id': public_log_msg.message_id}})
            except Exception as e: logger.error(f"Failed to send public log for {trade_id}: {e}")
        reply_text = (f"✅ Deal Completed\n🆔 Trade ID: {trade_id}\n📤 Released: ${amount_to_close:,.2f}\nℹ️ Total Released: ${deal['amount_released']:,.2f}\n\n{deal_participants_text}\n\n🛡️ Escrowed By: {deal['escrowed_by_username']}")
    else:
        reply_text = (f"⏳ Deal Still Ongoing\n\n🆔 Trade ID: {trade_id}\n📤 Partially Released: ${amount_to_close:,.2f}\nℹ️ Total Released: ${deal['amount_released']:,.2f}\n💰 Amount Remaining: ${remaining:,.2f}\n\n{deal_participants_text}\n\n🛡️ Escrowed By: {deal['escrowed_by_username']}")

    try: await context.bot.send_message(chat_id=update.effective_chat.id, text=reply_text, reply_to_message_id=replied_msg.message_id)
    except BadRequest: await safe_reply_text(update, context, reply_text)
    try: await update.message.delete()
    except Exception as e: logger.warning(f"Could not delete /close command message in chat {update.effective_chat.id}: {e}")

async def _update_all_deal_messages(context: ContextTypes.DEFAULT_TYPE, deal: dict):
    """Helper to update all associated messages for a deal after an edit."""
    db = context.application.persistence.db
    
    if deal.get('chat_id') and deal.get('bot_deal_message_id'):
        try: await context.bot.edit_message_text(chat_id=deal['chat_id'], message_id=deal['bot_deal_message_id'], text=_generate_deal_message_text(deal), parse_mode=ParseMode.HTML)
        except BadRequest as e:
            if "Message is not modified" not in str(e): logger.warning(f"Could not edit group message for {deal['_id']}: {e}")
        except Exception as e: logger.error(f"Failed to edit group message for {deal['_id']}: {e}", exc_info=True)

    
    if PVT_RCVD_LOG_CHANNEL_ID and deal.get('pvt_rcvd_log_message_id'):
        try:
            admin_user = await db.users.find_one({'_id': deal.get('user_id')})
            escrower_name = admin_user.get('first_name', 'N/A') if admin_user else "N/A"
            await context.bot.edit_message_text(chat_id=PVT_RCVD_LOG_CHANNEL_ID, message_id=deal['pvt_rcvd_log_message_id'], text=_generate_pvt_rcvd_log_text(deal, escrower_name), parse_mode=ParseMode.HTML)
        except Exception as e: logger.error(f"Failed to edit pvt rcvd log for {deal['_id']}: {e}")

    
    if PUBLIC_LOG_CHANNEL_ID and deal.get('public_log_message_id') and deal.get('status') == 'completed':
        try:
            admin_user = await db.users.find_one({'_id': deal.get('user_id')})
            releaser_name = admin_user.get('first_name', 'N/A') if admin_user else "N/A"
            await context.bot.edit_message_text(chat_id=PUBLIC_LOG_CHANNEL_ID, message_id=deal['public_log_message_id'], text=_generate_public_log_text(deal, deal['amount_released'], releaser_name, deal['user_id']))
        except Exception as e: logger.error(f"Failed to edit public log for {deal['_id']}: {e}")

@admin_only
async def edit_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    replied_msg = update.message.reply_to_message
    if not replied_msg: await safe_reply_text(update, context, "Please reply to the original 'DEAL INFO' message to use this command."); return

    
    if replied_msg.from_user.is_bot and replied_msg.from_user.id == context.bot.id:
        await safe_reply_text(update, context, "❌ Please reply to the original user's 'DEAL INFO' message to edit a deal, not the bot's deal form.")
        return

    db = context.application.persistence.db
    deal = await db.transactions.find_one({
        'chat_id': replied_msg.chat.id,
        'original_message_id': replied_msg.message_id
    })

    if not deal: await safe_reply_text(update, context, "Couldn't identify an active deal from the replied-to 'DEAL INFO' message."); return

    user = update.effective_user
    if deal.get('user_id') != user.id and user.id not in PRIVILEGED_USERS:
        await safe_reply_text(update, context, "❌ Only the original escrower or a bot owner can edit this deal."); return

    if deal['status'] == 'completed': await safe_reply_text(update, context, f"Deal {deal['_id']} is completed and cannot be edited."); return

    changes, change_log, update_payload = {}, [], {}
    for line in update.message.text.splitlines()[1:]:
        if match := re.search(r"^\s*(deal|received)\s+([\d.\w$,rs]+)\s*$", line, re.I): changes[f'{match.group(1).lower()}_amount'] = match.group(2)
        elif match := re.search(r"^\s*(buyer|seller)\s+(@\w+)\s*$", line, re.I): changes[f'{match.group(1).lower()}_username'] = match.group(2)

    if not changes:
        await safe_reply_text(update, context, "❗️No valid fields found to edit."); return

    for field, new_value_str in changes.items():
        if field in ['deal_amount', 'received_amount']:
            try: amount = parse_shorthand_amount(new_value_str); assert amount > 0
            except (ValueError, AssertionError): await safe_reply_text(update, context, f"Invalid amount for `{field}`."); return
            if field == "received_amount" and amount < (deal['amount_released'] + deal['fee']): await safe_reply_text(update, context, f"❌ New received amount too low."); return
            change_log.append(f"<b>{'Deal Amount' if field == 'deal_amount' else 'Received Amount'}:</b> <code>${deal.get(field, 0):,.2f}</code> ➡️ <code>{new_value_str}</code>"); update_payload[field] = amount
        elif field in ['buyer_username', 'seller_username']:
            new_username = new_value_str.lstrip('@')
            change_log.append(f"<b>{'Buyer' if field == 'buyer_username' else 'Seller'}:</b> <code>@{deal.get(field, 'N/A')}</code> ➡️ <code>{new_value_str}</code>"); update_payload[field] = new_username

    if update_payload:
        updated_deal = await db.transactions.find_one_and_update({'_id': deal['_id']}, {'$set': update_payload}, return_document=True)
        await _update_all_deal_messages(context, updated_deal)

        notification_text = f"⚠️ <b>Deal Edited</b> ⚠️\n\n👤 <b>Admin:</b> {user.mention_html()} (<code>{user.id}</code>)\n🆔 <b>Trade ID:</b> {deal['_id']}\n\n<b><u>Changes:</u></b>\n" + "\n".join(change_log) + f"\n\n🔗 <a href='{update.message.link}'>Link to Command</a>"
        for uid in PRIVILEGED_USERS:
            try: await context.bot.send_message(chat_id=uid, text=notification_text, parse_mode=ParseMode.HTML)
            except Exception as e: logger.error(f"Failed to send edit notification to privileged user {uid}: {e}")
        await safe_reply_text(update, context, f"✅ Deal `{deal['_id']}` updated.")

    try: await update.message.delete()
    except Exception as e: logger.warning(f"Could not delete /edit command message: {e}")

async def handle_deal_replies(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not (update.message and update.message.reply_to_message): return
    replied_message = update.message.reply_to_message
    if not (replied_message.from_user.is_bot and replied_message.from_user.id == context.bot.id): return

    trade_id_match = re.search(r"Trade ID:\s*(#TID\w+)", replied_message.text or "", re.IGNORECASE)
    if not trade_id_match: return

    trade_id = trade_id_match.group(1)
    db = context.application.persistence.db
    deal = await db.transactions.find_one({"_id": trade_id})
    if not deal: return

    replier, chat, message_text = update.effective_user, update.effective_chat, update.message.text or "[Non-text message]"

    is_buyer = (replier.username or "").lower() == (deal.get('buyer_username') or " ").lower()
    is_seller = (replier.username or "").lower() == (deal.get('seller_username') or " ").lower()
    is_escrower = replier.id == deal.get('user_id')
    is_privileged = replier.id in PRIVILEGED_USERS
    is_group_admin_in_chat = await is_group_admin(update, context)
    is_authorized = is_buyer or is_seller or is_escrower or is_privileged or is_group_admin_in_chat

    blacklisted_item, blacklist_reason = await _scan_message_for_blacklist(update.message, context)
    if blacklisted_item: await scan_for_blacklisted_addresses(update, context)

    if not is_authorized:
        try: await update.message.delete()
        except Exception as e: logger.error(f"Failed to delete unauthorized reply in chat {chat.id}: {e}")

        chat_id_for_url = str(deal['chat_id']).replace('-100', '')
        deal_message_id = deal.get('bot_deal_message_id', deal.get('original_message_id'))
        deal_link = f"https://t.me/c/{chat_id_for_url}/{deal_message_id}"

        notification_text = (f"🚨 <b>Unauthorized Reply Deleted</b> 🚨\n\n" f"👤 <b>Replier:</b> {replier.mention_html()} (<code>{replier.id}</code>)\n" f"🏢 <b>Group:</b> {html.escape(chat.title or 'Unknown')}\n" f"🆔 <b>Trade ID:</b> {trade_id} (<a href='{deal_link}'>Go to Deal</a>)\n\n" f"📝 <b>Deleted Content:</b>\n<pre>{html.escape(message_text)}</pre>")
        if blacklisted_item: notification_text += (f"\n\n<b>‼️ BLACKLISTED ADDRESS FOUND ‼️</b>\n" f"<b>Address:</b> <code>{html.escape(blacklisted_item)}</code>\n" f"<b>Reason:</b> {html.escape(blacklist_reason)}")

        recipients = set(PRIVILEGED_USERS)
        if deal.get('user_id'): recipients.add(deal.get('user_id'))
        for user_id in recipients:
            try: await context.bot.send_message(chat_id=user_id, text=notification_text, parse_mode=ParseMode.HTML)
            except Exception as e: logger.error(f"Failed to send combined reply notification to {user_id}: {e}")
        return

# --- MODIFIED FUNCTION ---
async def public_stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Shows participant stats. Can be triggered by:
    1. /stats <user_id> - Shows stats for the given user ID.
    2. /stats (replying to a user) - Shows stats for the replied-to user.
    3. /stats - Shows your own stats.
    """
    target_user: Optional[User] = None

    if context.args:
        try:
            user_id = int(context.args[0])
            
            chat_info = await context.bot.get_chat(chat_id=user_id)
            
            target_user = User(id=chat_info.id, first_name=chat_info.first_name or f"User {chat_info.id}", is_bot=False, username=chat_info.username)
        except (ValueError, IndexError):
            await safe_reply_text(update, context, "Invalid user ID. Please use a numeric ID, reply to a user, or use the command alone for your own stats.")
            return
        except BadRequest:
            
            await safe_reply_text(update, context, f"Could not find a user with the ID: {context.args[0]}")
            return
        except Exception as e:
            logger.error(f"Error in /stats command while fetching user ID {context.args[0]}: {e}")
            await safe_reply_text(update, context, "An error occurred while fetching user information.")
            return
    elif update.message.reply_to_message:
        target_user = update.message.reply_to_message.from_user
    else:
        target_user = update.effective_user

    if not target_user:
        await safe_reply_text(update, context, "Could not identify a target user.")
        return

    
    await register_user(target_user, context)
    stats_text = await _get_participant_stats_text(target_user, context)
    await safe_reply_text(update, context, stats_text)

async def global_stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE): await safe_reply_text(update, context, await _get_global_stats_text(context))

@admin_only
async def group_holdings_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db = context.application.persistence.db
    pipeline = [
        {'$match': {'status': 'holding', 'chat_id': update.effective_chat.id}},
        {'$group': {
            '_id': '$user_id',
            'total_holding': {'$sum': {'$subtract': [{'$subtract': ['$received_amount', '$fee']}, '$amount_released']}}
        }},
        {'$sort': {'total_holding': -1}}
    ]
    admin_holdings = await db.transactions.aggregate(pipeline).to_list(length=None)

    if not admin_holdings: await safe_reply_text(update, context, "✅ No active holdings in this group."); return

    admin_ids = [h['_id'] for h in admin_holdings]
    users_cursor = db.users.find({'_id': {'$in': admin_ids}})
    users_map = {user['_id']: user for user in await users_cursor.to_list(length=None)}

    text, grand_total = "📊 *Admin Holdings in this Group*\n\n", 0
    for holding_data in admin_holdings:
        admin_id, total_holding = holding_data['_id'], holding_data['total_holding']
        admin_name = users_map.get(admin_id, {}).get('first_name', f"ID {admin_id}")
        text += f"👤 {escape_markdown_v1(admin_name)}: ${total_holding:,.2f}\n"; grand_total += total_holding
    text += f"\n💰 *Grand Total Holding*: ${grand_total:,.2f}"; await safe_reply_text(update, context, text, parse_mode=ParseMode.MARKDOWN)

@admin_only
async def adminwise_stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    now_ist = datetime.now(IST)
    start_of_day_utc = now_ist.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(pytz.utc)
    db = context.application.persistence.db
    pipeline = [
        {'$match': {'received_date': {'$gte': start_of_day_utc.isoformat()}}},
        {'$group': {'_id': '$user_id', 'total_volume': {'$sum': '$deal_amount'}}},
        {'$sort': {'total_volume': -1}}
    ]
    admin_volumes = await db.transactions.aggregate(pipeline).to_list(length=None)

    if not admin_volumes: await safe_reply_text(update, context, "✅ No new deals added today."); return

    admin_ids = [v['_id'] for v in admin_volumes]
    users_cursor = db.users.find({'_id': {'$in': admin_ids}})
    users_map = {user['_id']: user for user in await users_cursor.to_list(length=None)}

    text, grand_total = f"📊 *Admin Volume Today ({now_ist.strftime('%d %b %Y')})*\n\n", 0
    for volume_data in admin_volumes:
        admin_id, total_volume = volume_data['_id'], volume_data['total_volume']
        admin_name = users_map.get(admin_id, {}).get('first_name', f"ID {admin_id}")
        text += f"👤 {escape_markdown_v1(admin_name)}: ${total_volume:,.2f}\n"; grand_total += total_volume
    text += f"\n💰 *Total Today*: ${grand_total:,.2f}"; await safe_reply_text(update, context, text, parse_mode=ParseMode.MARKDOWN)

@admin_only
async def top_users_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db = context.application.persistence.db
    pipeline = [
        {'$facet': {
            'buyers': [{'$group': {'_id': '$buyer_username', 'volume': {'$sum': '$deal_amount'}, 'count': {'$sum': 1}}}],
            'sellers': [{'$group': {'_id': '$seller_username', 'volume': {'$sum': '$deal_amount'}, 'count': {'$sum': 1}}}]
        }}
    ]
    results = await db.transactions.aggregate(pipeline).to_list(length=1)
    if not results: await safe_reply_text(update, context, "No deals yet."); return

    participant_stats = defaultdict(lambda: {'volume': 0.0, 'count': 0})
    for group in results[0]['buyers'] + results[0]['sellers']:
        username = group['_id']
        if username:
            participant_stats[username]['volume'] += group['volume']
            participant_stats[username]['count'] += group['count']

    if not participant_stats: await safe_reply_text(update, context, "No participants found."); return

    sorted_participants = sorted(participant_stats.items(), key=lambda item: item[1]['volume'], reverse=True)
    text = "🏆 *Top 10 Participants (by Volume)*\n\n"
    for i, (username, stats) in enumerate(sorted_participants[:10]):
        text += f"*{i+1}*. @{escape_markdown_v1(username)}:\n   - Volume: *${stats['volume']:,.2f}*\n   - Deals: *{stats['count']}*\n"
    await safe_reply_text(update, context, text, parse_mode=ParseMode.MARKDOWN)

@privileged_only
async def add_admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.reply_to_message: await safe_reply_text(update, context, "Reply to a user's message."); return
    target_user = update.message.reply_to_message.from_user

    settings = await get_settings_doc(context)
    if target_user.id in settings.get("manual_admins", []):
        await safe_reply_text(update, context, f"{target_user.first_name} is already a manual admin."); return

    await update_settings_doc(context, {"$addToSet": {"manual_admins": target_user.id}})
    await register_user(target_user, context)
    await safe_reply_text(update, context, f"✅ {target_user.first_name} has been granted admin access.")

@privileged_only
async def del_admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.reply_to_message: await safe_reply_text(update, context, "Reply to a user's message."); return
    target_user = update.message.reply_to_message.from_user

    settings = await get_settings_doc(context)
    if target_user.id not in settings.get("manual_admins", []):
        await safe_reply_text(update, context, f"{target_user.first_name} is not a manual admin."); return

    await update_settings_doc(context, {"$pull": {"manual_admins": target_user.id}})
    await safe_reply_text(update, context, f"✅ Admin access revoked for {target_user.first_name}.")

@privileged_only
async def list_admins_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_chat_action(ChatAction.TYPING)
    settings = await get_settings_doc(context)
    manual_admins = settings.get("manual_admins", [])

    db = context.application.persistence.db
    manual_admin_users = await db.users.find({'_id': {'$in': manual_admins}}).to_list(length=None)
    manual_users_map = {u['_id']: u for u in manual_admin_users}

    text = " *Authorized Admins*\n\n*Manual Admins:*\n"
    text += ("\n".join(f"- {escape_markdown_v1(manual_users_map.get(uid, {}).get('first_name', f'ID: {uid}'))} (`{uid}`)" for uid in manual_admins) if manual_admins else "- _None_") + "\n\n*Group Admins (Automatic):*\n"
    await safe_reply_text(update, context, text, parse_mode=ParseMode.MARKDOWN)

@privileged_only
async def remove_sticker_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['state'] = 'awaiting_sticker_for_removal'; await update.message.reply_text("Send the sticker to auto-remove.")
@privileged_only
async def unremove_sticker_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['state'] = 'awaiting_sticker_for_unremoval'; await update.message.reply_text("Send the sticker to stop auto-removing.")
@privileged_only
async def view_removable_stickers_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    settings = await get_settings_doc(context)
    removable_stickers = settings.get("removable_stickers", {})
    if not removable_stickers: await update.message.reply_text("No stickers on the auto-removal list."); return
    await update.message.reply_text(f"Auto-removing {len(removable_stickers)} sticker(s):")
    for file_id in removable_stickers.values():
        try: await context.bot.send_sticker(chat_id=update.effective_chat.id, sticker=file_id)
        except Exception as e: logger.error(f"Could not send sticker for viewing: {e}")

async def holdings_dashboard_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['dashboard_level'] = 'admin_list'
    db = context.application.persistence.db
    pipeline = [
        {'$match': {'status': 'holding'}},
        {'$group': {'_id': '$user_id', 'deal_count': {'$sum': 1}}},
        {'$sort': {'deal_count': -1}}
    ]
    admin_holdings = await db.transactions.aggregate(pipeline).to_list(length=None)

    if not admin_holdings: await update.message.reply_text("✅ No active deals in holding.", reply_markup=PRIVILEGED_MAIN_KEYBOARD); clear_user_states(context); return

    admin_ids = [h['_id'] for h in admin_holdings]
    users_cursor = db.users.find({'_id': {'$in': admin_ids}})
    users_map = {user['_id']: user for user in await users_cursor.to_list(length=None)}

    buttons = [[KeyboardButton(f"{DASH_ADMIN_PREFIX}{users_map.get(h['_id'], {}).get('first_name', f'ID: {h['_id']}')} ({h['_id']}) - {h['deal_count']} deals")] for h in admin_holdings]
    buttons.append([KeyboardButton(BTN_OWNER_BACK_TO_MAIN)])
    await update.message.reply_text("🏦 *All Holdings Dashboard*\n\nSelect an admin to view their active deals.", reply_markup=ReplyKeyboardMarkup(buttons, resize_keyboard=True), parse_mode=ParseMode.MARKDOWN)

async def show_deals_for_admin(update: Update, context: ContextTypes.DEFAULT_TYPE, admin_id: int):
    context.user_data.update({'dashboard_level': 'deal_list', 'dashboard_admin_id': admin_id})
    db = context.application.persistence.db
    admin_deals_cursor = db.transactions.find({'user_id': admin_id, 'status': 'holding'}).sort('received_date')
    admin_deals = await admin_deals_cursor.to_list(length=None)

    admin_user = await db.users.find_one({'_id': admin_id})
    admin_name = admin_user.get('first_name', f"ID {admin_id}") if admin_user else f"ID {admin_id}"

    if not admin_deals: await update.message.reply_text(f"✅ {escape_markdown_v1(admin_name)} has no more active deals."); return await holdings_dashboard_command(update, context)
    buttons = [[KeyboardButton(f"{DASH_DEAL_PREFIX}{deal['_id']}")] for deal in admin_deals]
    buttons.append([KeyboardButton(BTN_DASH_BACK_TO_ADMINS)])
    await update.message.reply_text(f"🏦 Viewing holdings for *{escape_markdown_v1(admin_name)}*", reply_markup=ReplyKeyboardMarkup(buttons, resize_keyboard=True), parse_mode=ParseMode.MARKDOWN)

async def show_deal_details(update: Update, context: ContextTypes.DEFAULT_TYPE, trade_id: str):
    db = context.application.persistence.db
    deal = await db.transactions.find_one({'_id': trade_id})
    if not deal: await update.message.reply_text("❌ Error: Deal not found."); return await show_deals_for_admin(update, context, context.user_data.get('dashboard_admin_id'))
    context.user_data.update({'dashboard_level': 'deal_details', 'dashboard_trade_id': trade_id})
    detail_text = await _get_dashboard_deal_details_text(deal, context)
    await update.message.reply_text(detail_text, reply_markup=ReplyKeyboardMarkup([[BTN_DASH_FORCE_RELEASE], [BTN_DASH_BACK_TO_DEALS]], resize_keyboard=True), parse_mode=ParseMode.MARKDOWN)

async def _get_dashboard_deal_details_text(deal: dict, context: ContextTypes.DEFAULT_TYPE) -> str:
    admin_user = await context.application.persistence.db.users.find_one({'_id': deal.get('user_id')})
    admin_name = admin_user.get('first_name', f"ID: {deal.get('user_id')}") if admin_user else f"ID: {deal.get('user_id')}"
    created_date = datetime.fromisoformat(deal['received_date']).astimezone(IST).strftime('%d %b %Y, %I:%M %p')
    return (f"📝 *Deal Details: {deal['_id']}*\n\n" f"**Status:** {deal.get('status', 'N/A').capitalize()}\n**Created By:** {escape_markdown_v1(admin_name)}\n**Created On:** {created_date} (IST)\n" f"**Buyer:** @{escape_markdown_v1(deal.get('buyer_username') or 'N/A')}\n**Seller:** @{escape_markdown_v1(deal.get('seller_username') or 'N/A')}\n\n" f"💰 **Deal Amount:** ${deal.get('deal_amount', 0):,.2f}\n📥 **Received:** ${deal.get('received_amount', 0):,.2f}\n💸 **Fee:** ${deal.get('fee', 0):,.2f}\n" f"🔐 **Currently Holding:** ${(deal['received_amount'] - deal['fee']) - deal['amount_released']:,.2f}")

async def force_release_deal(update: Update, context: ContextTypes.DEFAULT_TYPE, trade_id: str):
    db = context.application.persistence.db
    deal = await db.transactions.find_one({'_id': trade_id})
    admin_id = context.user_data.get('dashboard_admin_id')
    if not deal: await update.message.reply_text("❌ Error: Deal not found."); return await show_deals_for_admin(update, context, admin_id)
    if deal['status'] == 'completed': await update.message.reply_text(f"ℹ️ Deal {trade_id} is already completed."); return await show_deals_for_admin(update, context, admin_id)

    await db.transactions.update_one({'_id': trade_id}, {'$set': {
        'status': 'completed',
        'completed_date': datetime.now(pytz.utc).isoformat(),
        'amount_released': deal['received_amount'] - deal['fee']
    }})

    releaser_name = update.effective_user.first_name
    await update.message.reply_text(f"✅ *Deal {trade_id} has been manually force-released by {escape_markdown_v1(releaser_name)}.*", parse_mode=ParseMode.MARKDOWN)
    try: await context.bot.send_message(chat_id=deal['chat_id'], text=f"🔔 Deal Update\nDeal {trade_id} has been manually force-released by a bot owner.")
    except Exception as e: logger.warning(f"Could not send force-release notification to group {deal['chat_id']}: {e}")
    await show_deals_for_admin(update, context, admin_id)

@privileged_only
async def data_editor_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['state'] = 'awaiting_trade_id_for_edit'; await update.message.reply_text("📝 *Deal Data Editor*\n\nPlease send me the Trade ID of the deal you want to edit.", parse_mode=ParseMode.MARKDOWN)

def _get_deal_details_for_edit(deal: dict) -> str:
    created_date = datetime.fromisoformat(deal['received_date']).strftime('%Y-%m-%d %H:%M:%S UTC') if deal.get('received_date') else "N/A"
    completed_date = datetime.fromisoformat(deal['completed_date']).strftime('%Y-%m-%d %H:%M:%S UTC') if deal.get('completed_date') else "N/A"
    return (f"<b>Editing Deal:</b> {deal['_id']}\n\n"
            f"<b>Status:</b> {html.escape(str(deal.get('status', 'N/A')))}\n<b>Admin ID:</b> <code>{deal.get('user_id', 'N/A')}</code>\n"
            f"<b>Buyer:</b> @{html.escape(str(deal.get('buyer_username', 'N/A')))}\n<b>Seller:</b> @{html.escape(str(deal.get('seller_username', 'N/A')))}\n\n"
            f"<b>Deal Amount:</b> <code>{deal.get('deal_amount', 0):.2f}</code>\n<b>Received Amount:</b> <code>{deal.get('received_amount', 0):.2f}</code>\n"
            f"<b>Fee:</b> <code>{deal.get('fee', 0):.2f}</code>\n<b>Amount Released:</b> <code>{deal.get('amount_released', 0):.2f}</code>\n\n"
            f"<b>Received Date:</b> {created_date}\n<b>Completed Date:</b> {completed_date}\n\nSelect a field to edit:")

def _get_deal_edit_keyboard(trade_id: str) -> InlineKeyboardMarkup:
    p = "de_edit"; return InlineKeyboardMarkup([[InlineKeyboardButton("Deal Amount", callback_data=f"{p}_deal_amount_{trade_id}"), InlineKeyboardButton("Received Amount", callback_data=f"{p}_received_amount_{trade_id}")], [InlineKeyboardButton("Fee", callback_data=f"{p}_fee_{trade_id}"), InlineKeyboardButton("Amount Released", callback_data=f"{p}_amount_released_{trade_id}")], [InlineKeyboardButton("Buyer", callback_data=f"{p}_buyer_username_{trade_id}"), InlineKeyboardButton("Seller", callback_data=f"{p}_seller_username_{trade_id}")], [InlineKeyboardButton("Status", callback_data=f"{p}_status_{trade_id}"), InlineKeyboardButton("Admin ID", callback_data=f"{p}_user_id_{trade_id}")], [InlineKeyboardButton("❌ Cancel and Exit", callback_data=f"{p}_cancel_{trade_id}")],])

async def deal_editor_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query; await query.answer(); data = query.data; prefix = "de_edit_"
    if not data.startswith(prefix): return
    payload = data.removeprefix(prefix)
    try: field, trade_id = payload.rsplit('_', 1)
    except ValueError: await query.edit_message_text("An error occurred processing your request."); return
    if field == "cancel": clear_user_states(context); await query.edit_message_text("✅ Editor closed.", reply_markup=None); await panel_command(update.callback_query, context); return
    context.user_data.update({'state': 'awaiting_new_value_for_edit', 'editing_field': field, 'editing_trade_id': trade_id})
    field_map = {'deal_amount': 'Deal Amount', 'received_amount': 'Received Amount', 'fee': 'Fee', 'amount_released': 'Amount Released', 'buyer_username': 'Buyer Username (without @)', 'seller_username': 'Seller Username (without @)', 'status': 'Status (e.g., holding, completed)', 'user_id': 'Admin User ID (numeric)'}
    await query.edit_message_text(f"✍️ Editing *{field_map.get(field, field)}* for trade {trade_id}.\n\nPlease send the new value or /cancel to abort.", parse_mode=ParseMode.MARKDOWN)

async def process_deal_edit_value(update: Update, context: ContextTypes.DEFAULT_TYPE):
    field, trade_id = context.user_data.get('editing_field'), context.user_data.get('editing_trade_id'); new_value_str = update.message.text.strip(); user = update.effective_user
    db = context.application.persistence.db
    deal = await db.transactions.find_one({"_id": trade_id})
    if not all([field, trade_id, deal]): await update.message.reply_text("An internal error occurred."); clear_user_states(context); return

    old_value = deepcopy(deal.get(field)); validated_value, error_message = None, None
    try:
        if field in ['deal_amount', 'received_amount', 'fee', 'amount_released']: validated_value = parse_shorthand_amount(new_value_str)
        elif field == 'user_id': validated_value = int(new_value_str)
        elif field in ['buyer_username', 'seller_username']: validated_value = new_value_str.lstrip('@')
        elif field == 'status':
            if (validated_value := new_value_str.lower()) not in ['holding', 'completed']: error_message = "Invalid status. Must be 'holding' or 'completed'."
        else: error_message = f"Unknown field '{field}' to edit."
    except (ValueError, TypeError): error_message = f"Invalid format for {field}."
    if error_message: await update.message.reply_text(f"❌ {error_message}\nPlease try again or /cancel."); return

    update_payload = {'$set': {field: validated_value}}
    if field == 'status' and validated_value == 'completed' and not deal.get('completed_date'):
        update_payload['$set']['completed_date'] = datetime.now(pytz.utc).isoformat()
    if field == 'status' and validated_value == 'holding':
        update_payload['$unset'] = {'completed_date': ""}

    updated_deal = await db.transactions.find_one_and_update({'_id': trade_id}, update_payload, return_document=True)
    await _update_all_deal_messages(context, updated_deal)

    notification_text = (f"🚨 <b>DEAL MANUALLY EDITED</b> 🚨\n\n" f"👤 <b>Editor:</b> {user.mention_html()} (<code>{user.id}</code>)\n" f"🆔 <b>Trade ID:</b> {trade_id}\n\n" f"<b><u>Change:</u></b>\n" f"<b>Field:</b> <code>{field}</code>\n" f"<b>Old:</b> <code>{html.escape(str(old_value))}</code>\n" f"<b>New:</b> <code>{html.escape(str(validated_value))}</code>")
    for uid in PRIVILEGED_USERS:
        try: await context.bot.send_message(chat_id=uid, text=notification_text, parse_mode=ParseMode.HTML)
        except Exception as e: logger.error(f"Failed to send edit notification to privileged user {uid}: {e}")

    context.user_data['state'] = 'editing_deal'
    await update.message.reply_text(f"✅ Field `{field}` updated.\n\n" + _get_deal_details_for_edit(updated_deal), reply_markup=_get_deal_edit_keyboard(trade_id), parse_mode=ParseMode.HTML)

@privileged_only
async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.user_data.get('state') or context.user_data.get('dashboard_level'):
        clear_user_states(context); await update.message.reply_text("Action cancelled. Returning to main panel.", reply_markup=PRIVILEGED_MAIN_KEYBOARD)
    else: await update.message.reply_text("Nothing to cancel.")


async def main() -> None:
    if any(val in [None, ""] for val in [TOKEN, MONGO_URI, MONGO_DB_NAME]) or not OWNER_ID or not ALLOWED_ADMIN_GROUPS:
        logger.critical("FATAL: Essential configuration variables are not set. Check TOKEN, MONGO_URI, MONGO_DB_NAME, OWNER_ID, and ALLOWED_ADMIN_GROUPS.")
        sys.exit(1)

    persistence = MongoPersistence(mongo_uri=MONGO_URI, db_name=MONGO_DB_NAME)
    await persistence.initialize()

    application = Application.builder().token(TOKEN).persistence(persistence).build()

    try:
        me = await application.bot.get_me()
        application.bot_data['bot_username'] = me.username
        application.bot_data['temp_chat_id'] = me.id
        logger.info(f"Bot info loaded: @{me.username} (ID: {me.id})")
    except Exception as e:
        logger.critical(f"Could not get bot's own user info: {e}. Using OWNER_ID as fallback for temp chat.")
        application.bot_data['temp_chat_id'] = OWNER_ID

    group_filter = filters.Chat(chat_id=ALLOWED_ADMIN_GROUPS)
    handlers = [
        CommandHandler("start", start_command, filters=filters.ChatType.PRIVATE),
        CommandHandler("panel", panel_command, filters=filters.ChatType.PRIVATE),
        CommandHandler("cancel", cancel_command, filters=filters.ChatType.PRIVATE),
        CommandHandler("reset_bot", reset_bot_command, filters=filters.ChatType.PRIVATE),
        CommandHandler("viewuser", view_user_command, filters=filters.ChatType.PRIVATE),
        CommandHandler("listadmins", list_admins_command, filters=filters.ChatType.PRIVATE),
        CommandHandler("rsticker", remove_sticker_command, filters=filters.ChatType.PRIVATE),
        CommandHandler("unrsticker", unremove_sticker_command, filters=filters.ChatType.PRIVATE),
        CommandHandler("viewstickers", view_removable_stickers_command, filters=filters.ChatType.PRIVATE),
        CallbackQueryHandler(deal_editor_callback_handler, pattern=r"^de_edit_"),
        CallbackQueryHandler(fee_selection_callback, pattern=r"^fee_select_"),
        CommandHandler("add", add_deal_command, filters=group_filter),
        CommandHandler("close", close_deal_command, filters=group_filter),
        CommandHandler("edit", edit_command, filters=group_filter),
        CommandHandler("stats", public_stats_command, filters=group_filter),
        CommandHandler("gstats", global_stats_command, filters=group_filter),
        CommandHandler("holdings", group_holdings_command, filters=group_filter),
        CommandHandler("adminwise", adminwise_stats_command, filters=group_filter),
        CommandHandler("top", top_users_command, filters=group_filter),
        CommandHandler("addadmin", add_admin_command, filters=group_filter),
        CommandHandler("deladmin", del_admin_command, filters=group_filter),
        CommandHandler("blacklist", blacklist_command),
        CommandHandler("unblacklist", unblacklist_command),
        CommandHandler("viewblacklist", view_blacklist_command),
        MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, dm_message_router),
        MessageHandler(filters.REPLY & group_filter & ~filters.COMMAND, handle_deal_replies),
        MessageHandler(filters.TEXT & group_filter & ~filters.COMMAND & ~filters.REPLY, scan_for_blacklisted_addresses),
        MessageHandler(filters.Sticker.ALL & group_filter, sticker_removal_handler),
    ]
    application.add_handlers(handlers)

    async with application:
        await get_all_authorized_admin_ids(application) 
        await application.start()
        await application.updater.start_polling(allowed_updates=Update.ALL_TYPES)
        logger.info(f"✅ Bot is connected to MongoDB and running. Press Ctrl-C to stop.")
        await asyncio.Event().wait()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        logger.info("Bot stopped gracefully.")
    except Exception as e:
        logger.critical(f"Bot failed to start or run: {e}", exc_info=True)