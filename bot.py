"""
Telegram-бот для канала Loran Cyber Hub.
Автоматически постит новости о киберспорте из GNews и NewsAPI.
Готов к деплою на bothost.ru.

Запуск: python bot.py
При старте выводит «Бот Loran Cyber запущен», выполняет первую проверку,
затем работает по таймеру (1 пост каждые 3–4 часа, случайно).
"""

import asyncio
import json
import logging
import os
import random
import re
import time
from datetime import datetime
from html import escape
from typing import Optional

import requests
from telegram import Bot
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import Application, CommandHandler

# ========================
# КОНФИГУРАЦИЯ (ключи вшиты в код согласно ТЗ)
# ========================

BOT_TOKEN = "8649355552:AAE-J10XIh8kmWaP9INrjBhrL34WVrO-FyU"
NEWSAPI_KEY = "555776c8547844828968fbad2f168a03"
GNEWS_API_KEY = "69323564a7b83810924bc04ba2273dd6"
CHANNEL_ID = "@loran_cyber_hub"

# Файл для хранения уже отправленных новостей
SENT_NEWS_FILE = "sent_news.json"

# Интервал между плановыми постами (секунды): 3–4 часа
MIN_INTERVAL = 3 * 3600
MAX_INTERVAL = 4 * 3600

# «Горячая новость»: 3+ разных источника за 3 часа → немедленный пост
HOT_NEWS_THRESHOLD = 3
HOT_NEWS_WINDOW = 3 * 3600

# Локальные вставки: не чаще 1 раза в 4 часа
LOCAL_INSERT_COOLDOWN = 4 * 3600

# Команда /status: число свободных ПК актуально 3 часа
STATUS_TTL = 3 * 3600

# Опрос новостей: каждые 15 минут
POLL_INTERVAL = 15 * 60

# ========================
# КЛЮЧЕВЫЕ СЛОВА
# ========================

# Слова для поиска (основные)
KEYWORDS = [
    "киберспорт", "CS2", "Dota 2", "Valorant", "League of Legends",
    "LoL", "GTA 6", "esports", "турнир", "чемпионат",
]

# Запрещённые темы
EXCLUDED_KEYWORDS = [
    "инди", "indie", "политик", "выборы", "война", "18+", "adult",
    "эротик", "порн", "казино", "ставки", "букмекер", "gambling",
]

# Приоритет: СНГ-киберспорт и игрок «Molodoy»
PRIORITY_KEYWORDS = [
    "СНГ", "Россия", "Украина", "Беларусь", "Казахстан", "Molodoy", "молодой",
]

# ========================
# ХЕШТЕГИ ПО ДИСЦИПЛИНАМ
# ========================

DISCIPLINE_HASHTAGS = {
    "CS2":              "#CS2 #CounterStrike #CSGO #киберспорт",
    "Dota 2":           "#Dota2 #Dota #MOBA #киберспорт",
    "Valorant":         "#Valorant #Riot #FPS #киберспорт",
    "League of Legends": "#LeagueOfLegends #LoL #MOBA #киберспорт",
    "GTA 6":            "#GTA6 #GrandTheftAuto #Rockstar #gaming",
    "default":          "#киберспорт #gaming #esports",
}

# ========================
# УПОМИНАНИЯ КЛУБА (4 варианта)
# ========================

CLUB_MENTIONS = [
    "Обзор от Loran Cyber — твоего киберспортивного дома 🎮",
    "Loran Cyber: заходи, играй, побеждай! 🏆",
    "Новость предоставлена Loran Cyber — ждём тебя на катку 🖥️",
    "Loran Cyber рекомендует быть в курсе киберспорта ⚡",
]

# ========================
# ПУЛЫ ЛОКАЛЬНЫХ ВСТАВОК (≥8 вариантов)
# ========================

LOCAL_INSERTS_CS2 = [
    "Хочешь сам сыграть в CS2 на топовом железе? Loran Cyber ждёт тебя — заходи и почувствуй разницу!",
    "После такой новости рука сама тянется к мышке. Loran Cyber — всё готово для победы в CS2.",
    "Вдохновился? Оттачивай мастерство в CS2 прямо сейчас в Loran Cyber!",
    "Loran Cyber — лучшее место для CS2: комфорт, скорость, атмосфера турнира.",
]

LOCAL_INSERTS_DOTA = [
    "Чувствуешь зов Древнего? Loran Cyber ждёт тебя за Dota 2 — приходи, места есть!",
    "После такой новости хочется в Dota 2. Loran Cyber готов — заходи и катай!",
    "Loran Cyber — твоя крепость для Dota 2. Приходи и устрой врагам настоящий турнир.",
    "Хочешь играть в Dota 2 как про? Loran Cyber предоставит всё необходимое!",
]

LOCAL_INSERTS_GENERAL = [
    "Loran Cyber — место, где происходит настоящий киберспорт. Заходи и стань частью движения!",
    "Играй как профи в Loran Cyber: быстрые машины, топовая периферия, дружная атмосфера.",
    "Вдохновляйся киберспортом и приходи в Loran Cyber — тут тебе рады всегда!",
    "Loran Cyber — твой киберспортивный дом. Бронируй место и заходи на катку!",
    "Следи за новостями и не забывай: Loran Cyber ждёт тебя за игровым ПК.",
    "Киберспорт начинается здесь — заходи в Loran Cyber и почувствуй атмосферу турнира.",
    "Loran Cyber: место встречи всех, кто серьёзно относится к играм. Ждём тебя!",
    "После этой новости самое время зайти в Loran Cyber и показать класс!",
]

# ========================
# ГЛОБАЛЬНОЕ СОСТОЯНИЕ
# ========================

class BotState:
    """Хранит текущее состояние бота между проверками новостей."""

    def __init__(self):
        # Время следующего планового поста
        self.next_post_time: float = time.time()
        # Время последней локальной вставки
        self.last_local_insert_time: float = 0.0
        # /status данные: {"count": int, "expires": float}
        self.status_data: Optional[dict] = None
        # Горячие новости: {normalized_title: {source_name: timestamp}}
        # Отслеживаем уникальные источники, а не повторные запросы
        self.hot_news_sources: dict = {}
        # Объект бота Telegram
        self.bot: Optional[Bot] = None
        # ID владельца (администратора) бота — заполняется при первом /status
        self.admin_chat_ids: set = set()


# Глобальный экземпляр состояния
state = BotState()

# ========================
# ЛОГИРОВАНИЕ
# ========================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

# ========================
# ИСТОРИЯ ОТПРАВЛЕННЫХ НОВОСТЕЙ
# ========================

def load_sent_news() -> dict:
    """Загружает историю отправленных новостей из JSON-файла (синхронно)."""
    if os.path.exists(SENT_NEWS_FILE):
        try:
            with open(SENT_NEWS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, IOError):
            logger.warning("Не удалось прочитать %s, начинаем с пустой истории.", SENT_NEWS_FILE)
    return {}


def save_sent_news(sent: dict) -> None:
    """Сохраняет историю отправленных новостей в JSON-файл (синхронно)."""
    try:
        with open(SENT_NEWS_FILE, "w", encoding="utf-8") as f:
            json.dump(sent, f, ensure_ascii=False, indent=2)
    except IOError as e:
        logger.error("Не удалось сохранить историю: %s", e)


def normalize_title(title: str) -> str:
    """Нормализует заголовок: убирает пунктуацию, приводит к нижнему регистру."""
    return re.sub(r"[^\w\s]", "", title.lower()).strip()


# ========================
# ОПРЕДЕЛЕНИЕ ДИСЦИПЛИНЫ
# ========================

def detect_discipline(text: str) -> str:
    """Определяет игровую дисциплину по тексту новости."""
    t = text.lower()
    if "cs2" in t or "counter-strike" in t or "csgo" in t:
        return "CS2"
    if "dota 2" in t or "dota2" in t:
        return "Dota 2"
    if "valorant" in t:
        return "Valorant"
    if "league of legends" in t or " lol " in t:
        return "League of Legends"
    if "gta 6" in t or "gta vi" in t:
        return "GTA 6"
    return "default"


def get_hashtags(discipline: str) -> str:
    """Возвращает хештеги по дисциплине + обязательные теги клуба."""
    base = DISCIPLINE_HASHTAGS.get(discipline, DISCIPLINE_HASHTAGS["default"])
    return f"{base} #loran #loran_cyber"


# ========================
# ЛОКАЛЬНЫЕ ВСТАВКИ
# ========================

def get_local_insert(discipline: str) -> Optional[str]:
    """
    Возвращает локальную вставку о Loran Cyber, если прошло ≥4 часов.
    Не сбивает таймер постов новостей.
    """
    now = time.time()
    if now - state.last_local_insert_time < LOCAL_INSERT_COOLDOWN:
        return None

    state.last_local_insert_time = now

    # Если активен /status — используем специальный текст с числом ПК
    if state.status_data and now < state.status_data["expires"]:
        count = state.status_data["count"]
        if discipline == "CS2":
            return f"Кстати, в Loran Cyber сейчас {count} ПК свободно — залетай на CS2! 🖥️"
        elif discipline == "Dota 2":
            return f"В Loran Cyber прямо сейчас {count} ПК свободно — поехали в Dota 2! 🖥️"
        else:
            return f"В Loran Cyber сейчас {count} ПК свободно — самое время зайти! 🖥️"

    # Выбираем из дисциплинарного пула
    if discipline == "CS2":
        return random.choice(LOCAL_INSERTS_CS2)
    elif discipline == "Dota 2":
        return random.choice(LOCAL_INSERTS_DOTA)
    else:
        return random.choice(LOCAL_INSERTS_GENERAL)


# ========================
# ФИЛЬТРАЦИЯ НОВОСТЕЙ
# ========================

def is_relevant(article: dict) -> bool:
    """Проверяет релевантность новости: есть ключевое слово и нет запрещённых."""
    text = f"{article.get('title', '')} {article.get('description', '')}".lower()
    if any(kw.lower() in text for kw in EXCLUDED_KEYWORDS):
        return False
    return any(kw.lower() in text for kw in KEYWORDS)


def has_priority(article: dict) -> bool:
    """True, если новость о СНГ-киберспорте или игроке Molodoy."""
    text = f"{article.get('title', '')} {article.get('description', '')}".lower()
    return any(kw.lower() in text for kw in PRIORITY_KEYWORDS)


# ========================
# ПОЛУЧЕНИЕ НОВОСТЕЙ (синхронные функции — вызываются через asyncio.to_thread)
# ========================

def _fetch_gnews_sync() -> list:
    """Запрашивает GNews API (основной источник). Синхронно."""
    url = "https://gnews.io/api/v4/search"
    query = " OR ".join(KEYWORDS[:6])
    params = {
        "q": query,
        "lang": "ru",
        "country": "ru",
        "max": 20,
        "sortby": "publishedAt",
        "apikey": GNEWS_API_KEY,
    }
    resp = requests.get(url, params=params, timeout=15)
    resp.raise_for_status()
    return resp.json().get("articles", [])


def _fetch_newsapi_sync() -> list:
    """Запрашивает NewsAPI (запасной источник). Синхронно."""
    url = "https://newsapi.org/v2/everything"
    query = " OR ".join(KEYWORDS[:5])
    params = {
        "q": query,
        "language": "ru",
        "sortBy": "popularity",
        "pageSize": 20,
        "apiKey": NEWSAPI_KEY,
    }
    resp = requests.get(url, params=params, timeout=15)
    resp.raise_for_status()
    return resp.json().get("articles", [])


def _normalize_article(article: dict, source_name: str) -> dict:
    """Приводит статью из любого источника к единому формату."""
    return {
        "title":       (article.get("title")       or "").strip(),
        "description": (article.get("description") or "").strip(),
        "url":         (article.get("url")         or "").strip(),
        "publishedAt": (article.get("publishedAt") or ""),
        "source":      source_name,
    }


async def fetch_news() -> list:
    """
    Получает и фильтрует новости асинхронно.
    Сначала GNews, при ошибке/пустом — NewsAPI.
    Возвращает список статей, отсортированных: СНГ-приоритет первым.
    """
    # GNews — основной источник (в отдельном потоке, не блокируем loop)
    try:
        raw = await asyncio.to_thread(_fetch_gnews_sync)
        articles = [_normalize_article(a, "gnews") for a in raw]
        logger.info("GNews: получено %d статей.", len(raw))
    except Exception as e:
        logger.error("Ошибка GNews: %s. Пробуем NewsAPI...", e)
        articles = []

    # NewsAPI — запасной источник
    if not articles:
        try:
            raw = await asyncio.to_thread(_fetch_newsapi_sync)
            articles = [_normalize_article(a, "newsapi") for a in raw]
            logger.info("NewsAPI: получено %d статей.", len(raw))
        except Exception as e:
            logger.error("Ошибка NewsAPI: %s", e)
            return []

    # Фильтрация по релевантности
    filtered = [a for a in articles if is_relevant(a)]
    logger.info("Релевантных после фильтрации: %d.", len(filtered))

    # Сортировка: приоритетные (СНГ/Molodoy) — в начало
    filtered.sort(key=lambda a: 0 if has_priority(a) else 1)
    return filtered


# ========================
# ГОРЯЧИЕ НОВОСТИ
# ========================

def update_hot_news(articles: list) -> Optional[dict]:
    """
    Обновляет счётчик уникальных источников для каждого заголовка.
    Горячая новость — если ≥3 разных источника видели её за последние 3 часа.
    Источники отличаются по полю article["source"] (gnews / newsapi / и др.).

    Возвращает горячую статью, если порог достигнут, иначе None.
    """
    now = time.time()
    hot_article = None

    for article in articles:
        key = normalize_title(article["title"])
        if not key:
            continue

        source = article.get("source", "unknown")
        bucket = state.hot_news_sources.setdefault(key, {})

        # Обновляем временную метку для данного источника
        bucket[source] = now

        # Удаляем устаревшие источники (вышли за окно)
        fresh_sources = {s: t for s, t in bucket.items() if now - t < HOT_NEWS_WINDOW}
        state.hot_news_sources[key] = fresh_sources

        # Проверяем порог
        if len(fresh_sources) >= HOT_NEWS_THRESHOLD and hot_article is None:
            logger.info(
                "Горячая новость (%d источников): %s",
                len(fresh_sources), article["title"][:80],
            )
            hot_article = article

    # Чистим словарь от полностью устаревших записей
    state.hot_news_sources = {
        k: v for k, v in state.hot_news_sources.items() if v
    }

    return hot_article


# ========================
# ФОРМАТИРОВАНИЕ ПОСТА (HTML, не Markdown — надёжнее)
# ========================

def format_post(article: dict, is_update: bool = False) -> str:
    """
    Формирует HTML-текст поста.
    is_update=True — добавляет префикс «Дополнение к предыдущей новости».
    Все данные из API экранируются через html.escape() для безопасности.
    """
    title       = escape(article["title"])
    description = escape(article.get("description") or "")
    url         = article.get("url") or ""  # URL не экранируем — идёт в href
    discipline  = detect_discipline(f"{article['title']} {article.get('description', '')}")

    # Локальная вставка (только для оригинальных постов)
    local_insert_html = ""
    if not is_update:
        insert_text = get_local_insert(discipline)
        if insert_text:
            local_insert_html = f"\n\n💡 {escape(insert_text)}"

    # Случайное упоминание клуба
    club_mention = escape(random.choice(CLUB_MENTIONS))

    # Хештеги
    hashtags = get_hashtags(discipline)

    # Строим пост
    parts = []

    if is_update:
        parts.append("🔄 <b>Дополнение к предыдущей новости:</b>\n\n")

    parts.append(f"📰 <b>{title}</b>")

    if description and not is_update:
        # Обрезаем описание до 350 символов
        short_desc = description[:350] + ("..." if len(description) > 350 else "")
        parts.append(f"\n\n{short_desc}")

    if url:
        parts.append(f'\n\n🔗 <a href="{url}">Читать полностью</a>')

    parts.append(local_insert_html)
    parts.append(f"\n\n— {club_mention}")
    parts.append(f"\n{hashtags}")

    return "".join(parts)


# ========================
# ОТПРАВКА ПОСТА В КАНАЛ
# ========================

async def send_post(
    article: dict,
    reply_to_message_id: Optional[int] = None,
) -> Optional[int]:
    """
    Отправляет пост в Telegram-канал.
    reply_to_message_id — для ответа на оригинальный пост (обновление).
    Возвращает message_id или None при ошибке.
    """
    is_update = reply_to_message_id is not None
    text = format_post(article, is_update=is_update)

    try:
        msg = await state.bot.send_message(
            chat_id=CHANNEL_ID,
            text=text,
            parse_mode=ParseMode.HTML,
            disable_notification=True,                # посты без звука
            reply_to_message_id=reply_to_message_id,
            disable_web_page_preview=False,
        )
        logger.info(
            "Пост отправлен: %s (id=%d)",
            article["title"][:60], msg.message_id,
        )
        return msg.message_id
    except TelegramError as e:
        logger.error("Ошибка при отправке поста: %s", e)
        return None


# ========================
# ГЛАВНАЯ ЛОГИКА: ПРОВЕРКА И ПУБЛИКАЦИЯ НОВОСТЕЙ
# ========================

async def check_and_post(force: bool = False) -> None:
    """
    Проверяет наличие новых новостей и публикует их по правилам.
    force=True — публикует немедленно, не ожидая таймера.
    """
    now = time.time()

    # Загружаем историю в отдельном потоке (I/O)
    sent_news = await asyncio.to_thread(load_sent_news)

    # Получаем свежие новости
    articles = await fetch_news()
    if not articles:
        logger.info("Новостей не найдено.")
        return

    # Проверяем горячие новости (≥3 разных источника за 3 ч)
    hot_article = update_hot_news(articles)
    if hot_article:
        key = normalize_title(hot_article["title"])
        if key not in sent_news:
            msg_id = await send_post(hot_article)
            if msg_id:
                sent_news[key] = {
                    "title":     hot_article["title"],
                    "url":       hot_article.get("url", ""),
                    "message_id": msg_id,
                    "sent_at":   now,
                }
                await asyncio.to_thread(save_sent_news, sent_news)
                # Сбрасываем плановый таймер
                interval = random.randint(MIN_INTERVAL, MAX_INTERVAL)
                state.next_post_time = now + interval
                logger.info(
                    "Горячая новость отправлена. Следующий плановый пост через %d мин.",
                    interval // 60,
                )
            return

    # Проверяем плановый таймер
    if not force and now < state.next_post_time:
        logger.info("До следующего поста: %d мин.", int(state.next_post_time - now) // 60)
        return

    # Ищем первую ещё не отправленную статью
    for article in articles:
        key = normalize_title(article["title"])
        if not key:
            continue

        if key in sent_news:
            # Проверяем, обновилась ли новость (изменился URL)
            old_url = sent_news[key].get("url", "")
            new_url = article.get("url", "")
            if new_url and new_url != old_url:
                original_msg_id = sent_news[key].get("message_id")
                logger.info("Новость обновилась, отправляем дополнение: %s", article["title"][:60])
                msg_id = await send_post(article, reply_to_message_id=original_msg_id)
                if msg_id:
                    sent_news[key]["url"] = new_url
                    sent_news[key]["updated_at"] = now
                    await asyncio.to_thread(save_sent_news, sent_news)
            continue

        # Новая статья — отправляем
        msg_id = await send_post(article)
        if msg_id:
            sent_news[key] = {
                "title":      article["title"],
                "url":        article.get("url", ""),
                "message_id": msg_id,
                "sent_at":    now,
            }
            await asyncio.to_thread(save_sent_news, sent_news)

            # Планируем следующий пост
            interval = random.randint(MIN_INTERVAL, MAX_INTERVAL)
            state.next_post_time = now + interval
            logger.info("Пост отправлен. Следующий через %d мин.", interval // 60)
            return

    logger.info("Все найденные новости уже были опубликованы.")


# ========================
# ОБРАБОТЧИК КОМАНДЫ /status
# ========================

async def handle_status(update_obj, context) -> None:
    """
    Команда /status <число> — запоминает число свободных ПК на 3 часа.
    Принимается только от администраторов канала (проверка через Telegram API).

    Пример: /status 15 свободно
    """
    user_id   = update_obj.effective_user.id
    chat_id   = update_obj.effective_chat.id
    chat_type = update_obj.effective_chat.type

    # Проверяем права: пользователь должен быть администратором канала
    is_admin = False
    try:
        if chat_type in ("group", "supergroup", "channel"):
            # Для группового/канального контекста
            member = await context.bot.get_chat_member(CHANNEL_ID, user_id)
            is_admin = member.status in ("administrator", "creator")
        else:
            # Личный чат: проверяем через список администраторов канала
            admins = await context.bot.get_chat_administrators(CHANNEL_ID)
            admin_ids = {a.user.id for a in admins}
            is_admin = user_id in admin_ids
    except TelegramError as e:
        logger.warning("Не удалось проверить права администратора: %s", e)

    if not is_admin:
        await update_obj.message.reply_text("⛔ Команда доступна только администраторам канала.")
        return

    # Извлекаем число из текста команды
    text = update_obj.message.text or ""
    match = re.search(r"\d+", text)
    if not match:
        await update_obj.message.reply_text(
            "⚠️ Укажи число свободных ПК. Пример: /status 15 свободно"
        )
        return

    count = int(match.group())
    expires_ts = time.time() + STATUS_TTL
    state.status_data = {"count": count, "expires": expires_ts}

    expires_str = datetime.fromtimestamp(expires_ts).strftime("%H:%M")
    await update_obj.message.reply_text(
        f"✅ Запомнил: {count} ПК свободно. "
        f"Буду упоминать в постах до {expires_str} (3 часа)."
    )
    logger.info("Статус обновлён: %d ПК свободно до %s.", count, expires_str)


# ========================
# ТОЧКА ВХОДА
# ========================

async def main() -> None:
    """Запускает бота: polling команд + цикл проверки новостей."""
    print("Бот Loran Cyber запущен")
    logger.info("Бот Loran Cyber запущен. Канал: %s", CHANNEL_ID)

    # Создаём приложение Telegram
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("status", handle_status))

    # Сохраняем ссылку на бота в глобальном состоянии
    state.bot = app.bot

    # Инициализируем приложение и запускаем polling
    await app.initialize()
    await app.start()
    await app.updater.start_polling(drop_pending_updates=True)
    logger.info("Polling запущен.")

    # Первая проверка новостей сразу при старте
    logger.info("Выполняем первую проверку новостей...")
    await check_and_post(force=True)

    # Планируем первый плановый пост
    interval = random.randint(MIN_INTERVAL, MAX_INTERVAL)
    state.next_post_time = time.time() + interval
    logger.info("Следующий плановый пост через %d мин.", interval // 60)

    # Основной цикл: опрос новостей каждые 15 минут
    try:
        while True:
            await asyncio.sleep(POLL_INTERVAL)
            try:
                await check_and_post()
            except Exception as e:
                logger.error("Ошибка в цикле проверки новостей: %s", e)
    finally:
        logger.info("Остановка бота...")
        await app.updater.stop()
        await app.stop()
        await app.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
