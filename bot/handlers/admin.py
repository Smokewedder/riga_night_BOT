import json
import logging
import re
import asyncio
from typing import Dict, Any, List
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, BotCommand, Chat, User
from telegram.ext import ContextTypes
from telegram.constants import ParseMode
from bot.config import ADMIN_IDS
# ✅ Важные импорты для работы с меню ассортимента:
from bot.utils.data import load_user_ids, load_drinks, save_drinks 
from bot.handlers.spy import set_spy_status_for_admin, get_spy_status_for_admin

logger = logging.getLogger(__name__)

SHOP_STATUS_FILE = "data/shop_status.json"

# Используется для отслеживания админа, который вводит данные (цены, названия и т.д.)
# Формат: { user_id: { "step": "action", "cat_id": "id", "item_id": "id", "data": {...} } }
ADMIN_EDIT_STATE: Dict[int, Dict[str, Any]] = {} 

# ===== Вспомогательные функции (Ваши) =====

def is_admin(user_id: int) -> bool:
    """Проверка, является ли пользователь админом"""
    # ADMIN_IDS может быть списком или строкой
    try:
        if isinstance(ADMIN_IDS, (list, tuple, set)):
            return int(user_id) in {int(x) for x in ADMIN_IDS if x}
        if isinstance(ADMIN_IDS, str):
            parts = [p.strip() for p in ADMIN_IDS.split(",") if p.strip()]
            return str(user_id) in parts or int(user_id) in {int(p) for p in parts}
    except Exception:
        pass
    return False


def set_shop_status(is_open: bool):
    """Сохранить статус магазина в файл"""
    with open(SHOP_STATUS_FILE, "w", encoding="utf-8") as f:
        json.dump({"open": is_open}, f)


def get_shop_status() -> bool:
    """Проверить, открыт ли магазин, перед оформлением заказа"""
    try:
        with open(SHOP_STATUS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data.get("open", True)
    except (FileNotFoundError, json.JSONDecodeError):
        # По умолчанию магазин открыт
        return True
        
# Функция для проверки статуса магазина, используется в main.py
def shop_is_open() -> bool:
    return get_shop_status()


# ===== Команды управления магазином =====

async def open_shop_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Команда /open - открыть магазин"""
    user_id = update.effective_user.id
    if not is_admin(user_id):
        return
    
    set_shop_status(True)
    await update.message.reply_text("🟢 **Магазин открыт!** Прием заказов разрешен.", parse_mode=ParseMode.MARKDOWN)


async def close_shop_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Команда /close - закрыть магазин"""
    user_id = update.effective_user.id
    if not is_admin(user_id):
        return

    set_shop_status(False)
    await update.message.reply_text("🔴 **Магазин закрыт!** Прием заказов временно приостановлен.", parse_mode=ParseMode.MARKDOWN)

# ===== Команды рассылки =====

async def msg_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Команда /msg <user_id или @username> <текст> - отправить сообщение пользователю.
    Поддерживает:
      - числовой chat_id
      - @username или username (в этом случае ищет соответствие в user_ids.json через load_user_ids())
    Сообщение отправляется в исходном формате (сохранены пробелы и переносы строк).
    """
    user = update.effective_user
    if not is_admin(user.id):
        return

    # Проверка аргументов
    if not context.args or len(context.args) < 2:
        await update.message.reply_text("Использование: `/msg <user_id или @username> <текст>`", parse_mode=ParseMode.MARKDOWN)
        return

    # Получаем raw target (первый аргумент) и весь остаток текста после команды+target, сохраняя формат
    target_raw = context.args[0].strip()
    full_text = update.message.text or ""

    # Регекс: захватываем целевой аргумент и всё что идёт после него (DOTALL — сохраняет многострочность).
    # Важно: используем (.*) без предварительного \s*, чтобы сохранить ведущие пробелы/переносы после target.
    m = re.match(r'(?is)^/msg(?:@\S+)?\s+(\S+)(.*)$', full_text, flags=re.DOTALL)
    if m:
        parsed_target = m.group(1)
        message_text = m.group(2)
    else:
        # fallback — соберём из context.args (потеряются множественные пробелы в начале, но это редкий кейс)
        message_text = " ".join(context.args[1:])

    if message_text is None:
        message_text = ""

    # Обрезаем ровно один завершающий CR, если есть (не трогаем пробелы/переносы)
    message_text = message_text.rstrip("\r")

    if message_text.strip() == "":
        await update.message.reply_text("❌ Сообщение не может быть пустым.")
        return

    # Определяем target_id: сначала пробуем числовой ID
    target_id = None
    try:
        target_id = int(target_raw)
    except Exception:
        target_id = None

    # Если не numeric — ищем в user_ids.json
    target_display = target_raw
    if target_id is None:
        username = target_raw.lstrip('@').strip().lower()
        try:
            users = load_user_ids() or {}
            # users.items() дает (ID, {UNAME: LANG}). Нужно перебрать ключи во внутреннем словаре.
            for uid_str, user_data in users.items():
                if not user_data or not isinstance(user_data, dict):
                    continue

                # user_data - это словарь, ключи которого - юзернеймы (@username)
                for uname in user_data.keys():
                    if not uname or not isinstance(uname, str):
                        continue
                        
                    # Сравниваем юзернейм из файла (без @) с юзернеймом из команды (без @)
                    uname_stripped = uname.lstrip('@').strip().lower()
                    
                    if uname_stripped == username:
                        try:
                            target_id = int(uid_str)
                            target_display = uname
                            break # Нашли ID, выходим из внутреннего цикла
                        except Exception:
                            continue
                
                if target_id is not None:
                    break # Нашли ID, выходим из внешнего цикла
                    
        except Exception as e:
            logger.exception("Ошибка при чтении user_ids.json: %s", e)

    if target_id is None:
        await update.message.reply_text(
            "❌ Не найден user_id для указанного юзернейма.\n"
            "Убедитесь, что пользователь нажал /start боту и его данные есть в user_ids.json.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # Отправляем сообщение пользователю (без parse_mode — чтобы не трогать форматирование)
    try:
        await context.bot.send_message(chat_id=target_id, text=message_text)
        await update.message.reply_text(f"✅ Сообщение успешно отправлено пользователю `{target_display}`.", parse_mode=ParseMode.MARKDOWN)
    except Exception as e:
        logger.exception("Ошибка при отправке в msg_command: %s", e)
        await update.message.reply_text(f"❌ Не удалось отправить сообщение пользователю `{target_display}`. Ошибка: `{e}`", parse_mode=ParseMode.MARKDOWN)


async def msg_all_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Команда /msgall или /msg_all <текст> - отправить сообщение всем пользователям из user_ids.json.
    Текст берётся полностью (с сохранением пробелов, отступов и переносов строк).
    """
    user = update.effective_user
    if not is_admin(user.id):
        return

    full_text = update.message.text or ""
    # Захватываем всё что идёт после команды (msgall или msg_all), сохраняем точный остаток
    m = re.match(r'(?is)^/(msgall|msg_all)(?:@\S+)?(.*)$', full_text, flags=re.DOTALL)
    if m:
        message_text = m.group(2)
    else:
        # fallback
        message_text = " ".join(context.args) if context.args else ""

    if message_text is None or message_text.strip() == "":
        await update.message.reply_text("Использование: `/msgall <текст>`\n❌ Сообщение не может быть пустым.", parse_mode=ParseMode.MARKDOWN)
        return

    # Не трогаем форматирование внутри message_text (включая ведущие переводы строки после команды)
    try:
        users = load_user_ids() or {}
    except Exception as e:
        logger.exception("Ошибка при загрузке user_ids.json: %s", e)
        await update.message.reply_text("❌ Не удалось загрузить user_ids.json.", parse_mode=ParseMode.MARKDOWN)
        return

    target_ids: List[int] = []
    for uid_str in users.keys():
        try:
            target_ids.append(int(uid_str))
        except Exception:
            continue

    if not target_ids:
        await update.message.reply_text("❌ Список пользователей пуст. Нет куда слать.", parse_mode=ParseMode.MARKDOWN)
        return

    sent_count = 0
    fail_count = 0

    status_msg = await update.message.reply_text(f"🚀 Начинаю рассылку среди {len(target_ids)} пользователей...", parse_mode=ParseMode.MARKDOWN)

    for idx, tid in enumerate(target_ids, start=1):
        try:
            # Отправляем текст как есть (без parse_mode) — чтобы сохранить пробелы/выровненность/переносы
            await context.bot.send_message(chat_id=tid, text=message_text)
            sent_count += 1
        except Exception as e:
            logger.debug("Не удалось отправить пользователю %s: %s", tid, e)
            fail_count += 1

        # Небольшая пауза, чтобы не вызвать лимиты
        await asyncio.sleep(0.05)

        # Обновляем статус периодически
        if idx % 20 == 0:
            try:
                await context.bot.edit_message_text(
                    chat_id=status_msg.chat_id,
                    message_id=status_msg.message_id,
                    text=f"🔄 Рассылка в процессе...\nОтправлено: {sent_count}\nНеудачно: {fail_count}"
                )
            except Exception:
                pass

    # Финальный ответ (попробуем отредактировать статус, иначе отправим новое сообщение)
    try:
        await context.bot.edit_message_text(
            chat_id=status_msg.chat_id,
            message_id=status_msg.message_id,
            text=f"✅ Рассылка завершена!\n\nУспешно отправлено: {sent_count}\nНеудачно (возможно, заблокировали): {fail_count}"
        )
    except Exception:
        await update.message.reply_text(
            f"✅ Рассылка завершена!\n\nУспешно отправлено: {sent_count}\nНеудачно: {fail_count}",
            parse_mode=ParseMode.MARKDOWN
        )
    

# ===== Spy Mode (per-admin) =====

async def spy_on_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Команда /spyon — включить Spy Mode только для текущего админа"""
    user = update.effective_user
    user_id = user.id
    if not is_admin(user_id):
        await update.message.reply_text("⛔ У вас нет прав для этой команды.")
        return

    set_spy_status_for_admin(user_id, True)
    await update.message.reply_text("🟢 Spy mode включён только для вас.")


async def spy_off_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Команда /spyoff — выключить Spy Mode только для текущего админа"""
    user = update.effective_user
    user_id = user.id
    if not is_admin(user_id):
        await update.message.reply_text("⛔ У вас нет прав для этой команды.")
        return

    set_spy_status_for_admin(user_id, False)
    await update.message.reply_text("🔴 Spy mode выключен только для вас.")


async def spystatus_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Команда /spystatus — показать текущий статус Spy для админа"""
    user = update.effective_user
    user_id = user.id
    if not is_admin(user_id):
        return

    status = get_spy_status_for_admin(user_id)
    text = "🟢 Spy Mode активен (вы будете получать все уведомления)." if status else "🔴 Spy Mode отключён (вы не будете получать уведомления)."
    await update.message.reply_text(text)

# ==========================================================
# ⚙️ АДМИН-МЕНЮ РЕДАКТИРОВАНИЯ ТОВАРОВ (/admenu)
# ==========================================================

def build_admenu_main_keyboard() -> InlineKeyboardMarkup:
    """Генерирует главное меню админки.""" 
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📋 Список категорий", callback_data="admenu:list_cat")],
        [InlineKeyboardButton("➕ Добавить категорию", callback_data="admenu:add_cat_start")]
    ])

def build_admenu_cat_list_keyboard(drinks_data: Dict[str, Any]) -> InlineKeyboardMarkup:
    """Генерирует список категорий."""
    keyboard = []
    
    # Сортируем категории по ключу
    sorted_cat_keys = sorted(drinks_data.keys())
    
    for cat_id in sorted_cat_keys:
        cat_name = drinks_data[cat_id].get("name", {}).get("ru", cat_id)
        # Кнопка для входа в опции категории
        keyboard.append([InlineKeyboardButton(
            f"🛠️ {cat_name} ({len(drinks_data[cat_id].get('items', []))})",
            callback_data=f"admenu:cat:{cat_id}"
        )])
        
    keyboard.append([InlineKeyboardButton("🏠 В главное меню", callback_data="admenu:main")])
    return InlineKeyboardMarkup(keyboard)

def build_admenu_cat_options_keyboard(cat_id: str, drinks_data: Dict[str, Any]) -> InlineKeyboardMarkup:
    """Генерирует опции для конкретной категории."""
    cat_data = drinks_data.get(cat_id, {})
    cat_ru_name = cat_data.get("name", {}).get("ru", cat_id)
    
    keyboard = [
        [InlineKeyboardButton(f"➕ Добавить товар в {cat_ru_name}", callback_data=f"admenu:add_item_start:{cat_id}")],
        [InlineKeyboardButton(f"✏️ Редактировать товары в {cat_id}", callback_data=f"admenu:list_items:{cat_id}")],
        [InlineKeyboardButton("❌ Удалить категорию", callback_data=f"admenu:confirm_del_cat:{cat_id}")],
        [InlineKeyboardButton("⬅️ Назад к списку категорий", callback_data="admenu:list_cat")]
    ]
    return InlineKeyboardMarkup(keyboard)

def build_admenu_item_list_keyboard(cat_id: str, drinks_data: Dict[str, Any]) -> InlineKeyboardMarkup:
    """Генерирует список товаров в категории."""
    cat_data = drinks_data.get(cat_id, {})
    items = cat_data.get("items", {})
    keyboard = []

    # Сортируем товары по ID
    sorted_item_keys = sorted(items.keys())
    
    for item_id in sorted_item_keys:
        item = items[item_id]
        item_name = item.get("ru", item_id)
        # Кнопка для входа в опции товара
        keyboard.append([InlineKeyboardButton(
            f"{item_name} ({item.get('price', 0)}€)",
            callback_data=f"admenu:item:{cat_id}:{item_id}"
        )])
        
    keyboard.append([InlineKeyboardButton("⬅️ Назад к опциям категории", callback_data=f"admenu:cat:{cat_id}")])
    return InlineKeyboardMarkup(keyboard)

def build_admenu_item_options_keyboard(cat_id: str, item_id: str) -> InlineKeyboardMarkup:
    """Генерирует клавиатуру с опциями для конкретного напитка."""
    drinks = load_drinks()
    # Безопасное извлечение данных о товаре
    item = drinks.get(cat_id, {}).get("items", {}).get(item_id, {})
    
    keyboard = [
        # 1. Редактирование цены и себестоимости
        [
            InlineKeyboardButton(
                f"🏷️ Цена ({item.get('price', 0)} €)",
                callback_data=f"admenu:edit_price:{cat_id}:{item_id}"
            ),
            InlineKeyboardButton(
                f"💰 Себест. ({item.get('cost', 0)} €)",
                callback_data=f"admenu:edit_cost:{cat_id}:{item_id}"
            ),
        ],
        # 2. Удаление товара
        [
            InlineKeyboardButton(
                "❌ Удалить товар",
                callback_data=f"admenu:confirm_del_item:{cat_id}:{item_id}" # ✅ Кнопка удаления товара
            )
        ],
        # 3. Назад
        [
            InlineKeyboardButton(
                "⬅️ Назад к категории",
                callback_data=f"admenu:cat:{cat_id}"
            )
        ],
        [
            InlineKeyboardButton("🏠 В главное меню", callback_data="admenu:main")
        ]
    ]
    return InlineKeyboardMarkup(keyboard)

async def admenu_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Начало работы с меню админки."""
    user = update.effective_user
    if not is_admin(user.id):
        return

    # Очищаем старое состояние
    if user.id in ADMIN_EDIT_STATE:
        ADMIN_EDIT_STATE.pop(user.id)

    # Отправляем главное меню
    await context.bot.send_message(
        chat_id=user.id,
        text="🛠️ **Меню администратора**\n\nВыберите действие для редактирования ассортимента:",
        reply_markup=build_admenu_main_keyboard(),
        parse_mode=ParseMode.MARKDOWN
    )

async def handle_admenu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработка нажатий кнопок в меню админки."""
    callback_query = update.callback_query
    await callback_query.answer()
    
    user_id = callback_query.from_user.id
    if not is_admin(user_id):
        return

    data = callback_query.data
    parts = data.split(":")
    action = parts[1]
    drinks_data = load_drinks()

    # 1. Главное меню
    if action == "main":
        if user_id in ADMIN_EDIT_STATE:
            ADMIN_EDIT_STATE.pop(user_id) # Очистка состояния
            
        await context.bot.edit_message_text(
            chat_id=user_id,
            message_id=callback_query.message.message_id,
            text="🛠️ **Меню администратора**\n\nВыберите действие для редактирования ассортимента:",
            reply_markup=build_admenu_main_keyboard(),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # 2. Список категорий
    if action == "list_cat":
        await context.bot.edit_message_text(
            chat_id=user_id,
            message_id=callback_query.message.message_id,
            text="📋 **Список категорий**:",
            reply_markup=build_admenu_cat_list_keyboard(drinks_data),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # 3. Опции категории
    if action == "cat":
        cat_id = parts[2]
        cat_name = drinks_data.get(cat_id, {}).get("name", {}).get("ru", cat_id)
        
        await context.bot.edit_message_text(
            chat_id=user_id,
            message_id=callback_query.message.message_id,
            text=f"⚙️ **Категория: {cat_name}** (`{cat_id}`)",
            reply_markup=build_admenu_cat_options_keyboard(cat_id, drinks_data),
            parse_mode=ParseMode.MARKDOWN
        )
        return
        
    # 4. Показать товары в категории (для редактирования)
    if action == "list_items":
        cat_id = parts[2]
        cat_name = drinks_data.get(cat_id, {}).get("name", {}).get("ru", cat_id)
        
        await context.bot.edit_message_text(
            chat_id=user_id,
            message_id=callback_query.message.message_id,
            text=f"✏️ **Редактирование товаров в {cat_name}**:",
            reply_markup=build_admenu_item_list_keyboard(cat_id, drinks_data),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # 5. Опции товара
    if action == "item":
        _, _, cat_id, item_id = parts
        
        item_info = drinks_data.get(cat_id, {}).get("items", {}).get(item_id, {})
        if not item_info:
            await context.bot.edit_message_text(
                chat_id=user_id,
                message_id=callback_query.message.message_id,
                text="❌ Товар не найден. Нажмите 'В главное меню'.",
                reply_markup=build_admenu_main_keyboard(),
                parse_mode=ParseMode.MARKDOWN
            )
            return
            
        await context.bot.edit_message_text(
            chat_id=user_id,
            message_id=callback_query.message.message_id,
            text=f"Выбран напиток: **{item_info['ru']}**\nID: `{item_id}`",
            reply_markup=build_admenu_item_options_keyboard(cat_id, item_id),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # 6. НАЧАЛО: Добавление категории
    if action == "add_cat_start":
        ADMIN_EDIT_STATE[user_id] = {"step": "add_cat_id", "data": {}}
        await context.bot.edit_message_text(
            chat_id=user_id,
            message_id=callback_query.message.message_id,
            text="➕ **ШАГ 1/4:** Введите уникальный **ID** новой категории (например: `strong_alco`).\n\n_ID используется в коде, только латиница, без пробелов._",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("❌ Отмена", callback_data="admenu:main")]
            ]),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # 7. НАЧАЛО: Добавление товара
    if action == "add_item_start":
        cat_id = parts[2]
        cat_name = drinks_data.get(cat_id, {}).get("name", {}).get("ru", cat_id)
        
        ADMIN_EDIT_STATE[user_id] = {"step": "add_item_id", "cat_id": cat_id, "data": {}}
        await context.bot.edit_message_text(
            chat_id=user_id,
            message_id=callback_query.message.message_id,
            text=f"➕ **ШАГ 1/7 (Категория: {cat_name}):** Введите уникальный **ID** нового товара (например: `gin_07`).\n\n_ID используется в коде, только латиница, без пробелов._",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("❌ Отмена", callback_data="admenu:main")]
            ]),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # 8. НАЧАЛО: Редактирование цены
    if action == "edit_price":
        _, _, cat_id, item_id = parts
        item_info = drinks_data.get(cat_id, {}).get("items", {}).get(item_id, {})
        current_price = item_info.get("price", 0)
        
        ADMIN_EDIT_STATE[user_id] = {"step": "set_price", "cat_id": cat_id, "item_id": item_id}
        
        await context.bot.edit_message_text(
            chat_id=user_id,
            message_id=callback_query.message.message_id,
            text=f"✏️ **РЕДАКТИРОВАНИЕ ЦЕНЫ**\nТовар: **{item_info['ru']}**\nТекущая цена: `{current_price} €`\n\nВведите **новую цену** (например, 15.50):",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("❌ Отмена", callback_data=f"admenu:item:{cat_id}:{item_id}")]
            ]),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # 9. НАЧАЛО: Редактирование себестоимости
    if action == "edit_cost":
        _, _, cat_id, item_id = parts
        item_info = drinks_data.get(cat_id, {}).get("items", {}).get(item_id, {})
        current_cost = item_info.get("cost", 0)
        
        ADMIN_EDIT_STATE[user_id] = {"step": "set_cost", "cat_id": cat_id, "item_id": item_id}
        
        await context.bot.edit_message_text(
            chat_id=user_id,
            message_id=callback_query.message.message_id,
            text=f"💰 **РЕДАКТИРОВАНИЕ СЕБЕСТОИМОСТИ**\nТовар: **{item_info['ru']}**\nТекущая себестоимость: `{current_cost} €`\n\nВведите **новую себестоимость** (например, 8.00):",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("❌ Отмена", callback_data=f"admenu:item:{cat_id}:{item_id}")]
            ]),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # 10. ЗАПРОС НА ПОДТВЕРЖДЕНИЕ УДАЛЕНИЯ КАТЕГОРИИ
    if action == "confirm_del_cat":
        cat_id = parts[2]
        cat_name = drinks_data.get(cat_id, {}).get("name", {}).get("ru", "??")
        
        keyboard = [
            [
                InlineKeyboardButton("✅ Подтвердить удаление", callback_data=f"admenu:del_cat_confirmed:{cat_id}"),
                InlineKeyboardButton("❌ Отмена", callback_data=f"admenu:cat:{cat_id}"),
            ]
        ]
        
        await context.bot.edit_message_text(
            chat_id=user_id,
            message_id=callback_query.message.message_id,
            text=f"⚠️ **ВНИМАНИЕ!** Вы действительно хотите удалить категорию:\n\n**{cat_name}** (`{cat_id}`)\n\n**Будут удалены все товары в ней! Это действие необратимо!**",
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # 11. ФИНАЛЬНОЕ УДАЛЕНИЕ КАТЕГОРИИ
    if action == "del_cat_confirmed":
        cat_id = parts[2]
        cat_name = drinks_data.get(cat_id, {}).get("name", {}).get("ru", "??")
        
        if cat_id in drinks_data:
            del drinks_data[cat_id]
            save_drinks(drinks_data)
            
            await context.bot.edit_message_text(
                chat_id=user_id,
                message_id=callback_query.message.message_id,
                text=f"🗑️ Категория **{cat_name}** (`{cat_id}`) успешно **УДАЛЕНА**.",
                reply_markup=build_admenu_main_keyboard(),
                parse_mode=ParseMode.MARKDOWN
            )
        else:
            await context.bot.edit_message_text(
                chat_id=user_id,
                message_id=callback_query.message.message_id,
                text=f"🚫 Категория (`{cat_id}`) не найдена или уже была удалена.",
                reply_markup=build_admenu_main_keyboard()
            )
        return

    # 12. ЗАПРОС НА ПОДТВЕРЖДЕНИЕ УДАЛЕНИЯ ТОВАРА (✅ Логика удаления)
    if action == "confirm_del_item":
        _, _, cat_id, item_id = parts
        
        # Получаем название товара для отображения
        item_name = drinks_data.get(cat_id, {}).get("items", {}).get(item_id, {}).get("ru", "??")
        
        keyboard = [
            [
                InlineKeyboardButton("✅ Подтвердить удаление", callback_data=f"admenu:del_item_confirmed:{cat_id}:{item_id}"),
                InlineKeyboardButton("❌ Отмена", callback_data=f"admenu:item:{cat_id}:{item_id}"),
            ]
        ]
        
        await context.bot.edit_message_text(
            chat_id=user_id,
            message_id=callback_query.message.message_id,
            text=f"⚠️ **ВНИМАНИЕ!** Вы действительно хотите удалить напиток:\n\n**{item_name}** (`{item_id}`) из категории `{cat_id}`?\n\n**Это действие необратимо!**",
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode=ParseMode.MARKDOWN
        )
        return
        
    # 13. ФИНАЛЬНОЕ УДАЛЕНИЕ ТОВАРА (✅ Логика удаления)
    if action == "del_item_confirmed":
        _, _, cat_id, item_id = parts
        
        item_name = drinks_data.get(cat_id, {}).get("items", {}).get(item_id, {}).get("ru", "??")
        
        if cat_id in drinks_data and "items" in drinks_data[cat_id] and item_id in drinks_data[cat_id]["items"]:
            del drinks_data[cat_id]["items"][item_id]
            save_drinks(drinks_data) # Сохраняем изменения
            
            # Обновляем сообщение об успешном удалении
            await context.bot.edit_message_text(
                chat_id=user_id,
                message_id=callback_query.message.message_id,
                text=f"🗑️ Товар **{item_name}** (`{item_id}`) успешно **УДАЛЕН**.",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("⬅️ Назад к категории", callback_data=f"admenu:cat:{cat_id}")]
                ]),
                parse_mode=ParseMode.MARKDOWN
            )
        else:
            # Если товар уже удален или не найден
            await context.bot.edit_message_text(
                chat_id=user_id,
                message_id=callback_query.message.message_id,
                text=f"🚫 Товар (`{item_id}`) не найден или уже был удален.",
                reply_markup=build_admenu_main_keyboard()
            )
        return


async def handle_admenu_text_input(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Обрабатывает текстовый ввод от админа, когда он находится в режиме редактирования (/admenu).
    """
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    
    # 1. Проверка, находится ли админ в режиме редактирования
    if not is_admin(user_id) or user_id not in ADMIN_EDIT_STATE:
        return # Если нет, пропускаем сообщение

    state = ADMIN_EDIT_STATE[user_id]
    step = state["step"]
    text = update.message.text
    drinks_data = load_drinks()

    # == 1. Редактирование существующей цены ==
    if step == "set_price":
        try:
            new_price = float(text.replace(',', '.'))
            if new_price < 0: raise ValueError
        except ValueError:
            await context.bot.send_message(chat_id, "❌ Некорректный формат цены. Введите новую ЦЕНУ (например, 15.50).")
            return
            
        cat_id = state["cat_id"]
        item_id = state["item_id"]
        
        if cat_id in drinks_data and "items" in drinks_data[cat_id] and item_id in drinks_data[cat_id]["items"]:
            drinks_data[cat_id]["items"][item_id]["price"] = new_price
            save_drinks(drinks_data)
            
            ADMIN_EDIT_STATE.pop(user_id)
            await context.bot.send_message(
                chat_id, 
                f"✅ Цена для **{drinks_data[cat_id]['items'][item_id]['ru']}** успешно обновлена на `{new_price} €`.",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("⬅️ Назад к товару", callback_data=f"admenu:item:{cat_id}:{item_id}")]
                ]),
                parse_mode=ParseMode.MARKDOWN
            )
        else:
            await context.bot.send_message(chat_id, "❌ Ошибка: Товар не найден. Отмена операции.")
            ADMIN_EDIT_STATE.pop(user_id)
        return

    # == 2. Редактирование существующей себестоимости ==
    if step == "set_cost":
        try:
            new_cost = float(text.replace(',', '.'))
            if new_cost < 0: raise ValueError
        except ValueError:
            await context.bot.send_message(chat_id, "❌ Некорректный формат цены. Введите новую СЕБЕСТОИМОСТЬ (например, 8.00).")
            return
            
        cat_id = state["cat_id"]
        item_id = state["item_id"]
        
        if cat_id in drinks_data and "items" in drinks_data[cat_id] and item_id in drinks_data[cat_id]["items"]:
            drinks_data[cat_id]["items"][item_id]["cost"] = new_cost
            save_drinks(drinks_data)
            
            ADMIN_EDIT_STATE.pop(user_id)
            await context.bot.send_message(
                chat_id, 
                f"✅ Себестоимость для **{drinks_data[cat_id]['items'][item_id]['ru']}** успешно обновлена на `{new_cost} €`.",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("⬅️ Назад к товару", callback_data=f"admenu:item:{cat_id}:{item_id}")]
                ]),
                parse_mode=ParseMode.MARKDOWN
            )
        else:
            await context.bot.send_message(chat_id, "❌ Ошибка: Товар не найден. Отмена операции.")
            ADMIN_EDIT_STATE.pop(user_id)
        return
        
    # == 3. Добавление новой категории (Шаг 1: ID) ==
    if step == "add_cat_id":
        new_cat_id = text.strip()
        if not new_cat_id or not new_cat_id.isalnum():
            await context.bot.send_message(chat_id, "❌ ID должен состоять только из латинских букв и цифр, без пробелов.")
            return
        if new_cat_id in drinks_data:
            await context.bot.send_message(chat_id, f"❌ Категория с ID `{new_cat_id}` уже существует. Введите другой ID.")
            return

        state["data"]["cat_id"] = new_cat_id
        state["step"] = "add_cat_ru"
        await context.bot.send_message(
            chat_id, 
            "➕ **ШАГ 2/4:** ID принят. Введите **название категории на русском** (например, `Крепкий алкоголь`)."
        )
        return

    # == 4. Добавление новой категории (Шаг 2: RU Name) ==
    if step == "add_cat_ru":
        state["data"]["ru"] = text.strip()
        state["step"] = "add_cat_en"
        await context.bot.send_message(
            chat_id, 
            "➕ **ШАГ 3/4:** Русское название принято. Введите **название категории на английском** (например, `Strong Alcohol`)."
        )
        return

    # == 5. Добавление новой категории (Шаг 3: EN Name) ==
    if step == "add_cat_en":
        state["data"]["en"] = text.strip()
        state["step"] = "add_cat_lv"
        await context.bot.send_message(
            chat_id, 
            "➕ **ШАГ 4/4:** Английское название принято. Введите **название категории на латышском** (например, `Stiprs alkohols`)."
        )
        return

    # == 6. Добавление новой категории (Шаг 4: LV Name & Финал) ==
    if step == "add_cat_lv":
        state["data"]["lv"] = text.strip()
        cat_id = state["data"]["cat_id"]
        ru_name = state["data"]["ru"]
        
        # Финальное сохранение
        drinks_data[cat_id] = {
            "name": {
                "ru": ru_name,
                "en": state["data"]["en"],
                "lv": state["data"]["lv"],
            },
            "items": {} # Категория создается пустой
        }
        save_drinks(drinks_data)
        ADMIN_EDIT_STATE.pop(user_id)
        
        await context.bot.send_message(
            chat_id, 
            f"🎉 Категория **{ru_name}** (ID: `{cat_id}`) успешно **ДОБАВЛЕНА**!\n\nТеперь вы можете добавить в нее товары.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("➕ Добавить товар", callback_data=f"admenu:add_item_start:{cat_id}")]
            ]),
            parse_mode=ParseMode.MARKDOWN
        )
        return


    # == 7. Добавление нового товара (Шаг 1: ID) ==
    if step == "add_item_id":
        new_item_id = text.strip()
        cat_id = state["cat_id"]
        
        if not new_item_id or not new_item_id.isalnum():
            await context.bot.send_message(chat_id, "❌ ID должен состоять только из латинских букв и цифр, без пробелов.")
            return
                        
        if drinks_data.get(cat_id, {}).get("items", {}).get(new_item_id):
            await context.bot.send_message(chat_id, f"❌ Товар с ID `{new_item_id}` уже существует в этой категории. Введите другой ID.")
            return

        state["data"]["item_id"] = new_item_id
        state["step"] = "add_item_ru"
        await context.bot.send_message(
            chat_id, 
            "➕ **ШАГ 2/7:** ID принят. Введите **название товара на русском** (например, `Bombay Sapphire Gin 0.7L`)."
        )
        return

    # == 8. Добавление нового товара (Шаг 2: RU Name) ==
    if step == "add_item_ru":
        state["data"]["ru"] = text.strip()
        state["step"] = "add_item_en"
        await context.bot.send_message(
            chat_id, 
            "➕ **ШАГ 3/7:** Русское название принято. Введите **название товара на английском** (например, `Bombay Sapphire Gin 0.7L`)."
        )
        return

    # == 9. Добавление нового товара (Шаг 3: EN Name) ==
    if step == "add_item_en":
        state["data"]["en"] = text.strip()
        state["step"] = "add_item_lv"
        await context.bot.send_message(
            chat_id, 
            "➕ **ШАГ 4/7:** Английское название принято. Введите **название товара на латышском** (например, `Bombay Sapphire Gin 0.7L`)."
        )
        return

    # == 10. Добавление нового товара (Шаг 4: LV Name) ==
    if step == "add_item_lv":
        state["data"]["lv"] = text.strip()
        state["step"] = "add_item_price"
        await context.bot.send_message(
            chat_id, 
            "➕ **ШАГ 5/7:** Латышское название принято. Введите **ЦЕНУ продажи** (Price) (например, `19.99`)."
        )
        return

    # == 11. Добавление нового товара (Шаг 5: Price) ==
    if step == "add_item_price":
        try:
            state["data"]["price"] = float(text.replace(',', '.'))
            if state["data"]["price"] <= 0: raise ValueError
        except ValueError:
            await context.bot.send_message(chat_id, "❌ Некорректный формат цены. Введите ЦЕНУ продажи (Price) (например, 19.99).")
            return
        
        state["step"] = "add_item_cost"
        await context.bot.send_message(
            chat_id, 
            "➕ **ШАГ 6/7:** Цена продажи принята. Введите **себестоимость** (Cost) (например, `10.50`)."
        )
        return

    # == 12. Добавление нового товара (Шаг 6: Cost & Финал) ==
    if step == "add_item_cost":
        try:
            # Себестоимость может быть 0
            state["data"]["cost"] = float(text.replace(',', '.'))
            if state["data"]["cost"] < 0: raise ValueError
        except ValueError:
            await context.bot.send_message(chat_id, "❌ Некорректный формат цены. Введите цену ЗАКУПКИ (Cost) (например, 10.50).")
            return
        
        # Финальный шаг сохранения
        cat_id = state["cat_id"]
        item_id = state["data"]["item_id"]
        new_item = {
            "ru": state["data"]["ru"], "en": state["data"]["en"], "lv": state["data"]["lv"],
            "price": state["data"]["price"], "cost": state["data"]["cost"],
        }
        
        if cat_id not in drinks_data:
            await context.bot.send_message(chat_id, "❌ Ошибка: Целевая категория не найдена. Отмена операции.")
            ADMIN_EDIT_STATE.pop(user_id)
            return

        if 'items' not in drinks_data[cat_id]: drinks_data[cat_id]['items'] = {}

        drinks_data[cat_id]['items'][item_id] = new_item
        save_drinks(drinks_data)

        ADMIN_EDIT_STATE.pop(user_id)
        await context.bot.send_message(
            chat_id=chat_id, 
            text=f"🎉 Товар **{new_item['ru']}** (ID: `{item_id}`) в категории `{cat_id}` успешно **ДОБАВЛЕН**!\n\n_Цена: {new_item['price']}€, Себестоимость: {new_item['cost']}€_",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("⬅️ Назад к категории", callback_data=f"admenu:cat:{cat_id}")]
            ]),
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # Если состояние есть, но не совпадает ни с одним шагом (ошибка логики)
    await context.bot.send_message(chat_id, "❌ Произошла ошибка состояния. Операция отменена. Попробуйте снова через /admenu.")
    ADMIN_EDIT_STATE.pop(user_id, None)

# Команды и функции, которые должны быть доступны для импорта
__all__ = [
    "admenu_command",
    "handle_admenu_callback",
    "handle_admenu_text_input",
    "open_shop_command",
    "close_shop_command",
    "shop_is_open",
    "msg_command",
    "msg_all_command",
    "spy_on_command",
    "spy_off_command",
    "spystatus_command"
]