import base64
import html
import json
import os
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import BytesIO

import requests
import telebot

try:
    from PIL import Image, ImageOps
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False


# ---------- НАСТРОЙКИ ----------
def load_env(path=".env"):
    """Читает ключи из файла .env, если он есть."""
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


load_env()
TOKEN = os.environ.get("BOT_TOKEN", "")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
OPENROUTER_KEY = os.environ.get("OPENROUTER_KEY", "")
if not TOKEN:
    raise SystemExit("Не задан BOT_TOKEN (переменная окружения или файл .env)")

GEMINI_MODELS = ["gemini-3.8-flash", "gemini-3.5-flash-lite"]
TESTERS = ["xnr_v1"]
HISTORY_LIMIT = 40  # чётное число: пары "вопрос-ответ"
CARD_COST = 50
START_COINS = 200

USERS_FILE = "users.txt"
WARNS_FILE = "warns.json"
RANKS_FILE = "ranks.json"
STATS_FILE = "stats.json"
NICKS_FILE = "nicks.json"
ECONOMY_FILE = "economy.json"
CARDS_FILE = "user_cards.json"

bot = telebot.TeleBot(TOKEN)
data_lock = threading.RLock()  # защищает файлы от одновременной записи
chat_histories = {}
_bot_me = None


def bot_me():
    global _bot_me
    if _bot_me is None:
        _bot_me = bot.get_me()
    return _bot_me


# ---------- ХРАНЕНИЕ ----------
def load_json(filename):
    with data_lock:
        if not os.path.exists(filename):
            return {}
        try:
            with open(filename, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception as e:
            print(f"Повреждён файл {filename}: {e}", flush=True)
            os.replace(filename, f"{filename}.broken-{int(time.time())}")
            return {}


def save_json(filename, data):
    with data_lock:
        try:
            tmp = filename + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, filename)
        except Exception as e:
            print(f"Не удалось сохранить {filename}: {e}", flush=True)


def register_user(chat_id):
    with data_lock:
        users = set()
        if os.path.exists(USERS_FILE):
            with open(USERS_FILE, "r", encoding="utf-8") as f:
                users = {line.strip() for line in f}
        if str(chat_id) not in users:
            with open(USERS_FILE, "a", encoding="utf-8") as f:
                f.write(f"{chat_id}\n")


# ---------- ПОЛЬЗОВАТЕЛИ И РАНГИ ----------
def is_group(m):
    return m.chat.type in ("group", "supergroup")


def is_tester(user):
    return bool(user and user.username and user.username.lower() in [t.lower() for t in TESTERS])


def is_admin(chat_id, user_id):
    try:
        return bot.get_chat_member(chat_id, user_id).status in ("creator", "administrator")
    except Exception:
        return False


def get_rank(chat_id, user):
    if is_tester(user):
        return 6
    saved = load_json(RANKS_FILE).get(str(chat_id), {}).get(str(user.id))
    if saved:
        return int(saved)
    return 5 if is_admin(chat_id, user.id) else 1


def set_rank(chat_id, user_id, level):
    with data_lock:
        ranks = load_json(RANKS_FILE)
        ranks.setdefault(str(chat_id), {})[str(user_id)] = int(level)
        save_json(RANKS_FILE, ranks)


def display_name(user):
    nick = load_json(NICKS_FILE).get(str(user.id))
    name = nick or user.first_name or f"ID {user.id}"
    return f"{name} (@{user.username})" if user.username else name


def mention(user):
    if user.username:
        return f"@{user.username}"
    name = load_json(NICKS_FILE).get(str(user.id)) or user.first_name or str(user.id)
    return f'<a href="tg://user?id={user.id}">{html.escape(name)}</a>'


def set_nick(user_id, nick):
    with data_lock:
        nicks = load_json(NICKS_FILE)
        nicks[str(user_id)] = nick
        save_json(NICKS_FILE, nicks)


# ---------- МОНЕТЫ ----------
def change_coins(user_id, amount):
    with data_lock:
        eco = load_json(ECONOMY_FILE)
        wallet = eco.setdefault(str(user_id), {"coins": START_COINS, "last_card_date": ""})
        wallet["coins"] = wallet.get("coins", START_COINS) + amount
        save_json(ECONOMY_FILE, eco)
        return wallet["coins"]


# ---------- СТАТУС ----------
class Status:
    """Сообщение «печатаю», которое потом заменяется ответом."""

    def __init__(self, message, label):
        self.message = message
        self.chat_id = message.chat.id
        self.message_id = None
        try:
            self.message_id = bot.reply_to(message, label + " …").message_id
        except Exception as e:
            print(f"Статус не отправлен: {e}", flush=True)

    def label(self, text):
        # Без частой анимации: Telegram блокирует за слишком частые правки
        if self.message_id:
            try:
                bot.edit_message_text(text + " …", self.chat_id, self.message_id)
            except Exception:
                pass

    def delete(self):
        if self.message_id:
            try:
                bot.delete_message(self.chat_id, self.message_id)
            except Exception:
                pass

    def finish(self, text):
        text = text or "⚠️ Пустой ответ. Попробуйте ещё раз."
        parts = [text[i:i + 4000] for i in range(0, len(text), 4000)]
        try:
            if not self.message_id:
                raise ValueError("нет статусного сообщения")
            bot.edit_message_text(parts[0], self.chat_id, self.message_id)
        except Exception:
            bot.send_message(self.chat_id, parts[0])
        for part in parts[1:]:
            bot.send_message(self.chat_id, part)


# ---------- ИИ ----------
SYSTEM_PROMPT = (
    "You are an AI assistant of the 'Alliance VS' project. Your name is 'Альянс VS'. "
    "Answer helpfully, clearly and concisely in Russian. "
    "When an image with tasks is provided, read the visible task numbers and wording carefully. "
    "If parts are unreadable, say which and ask for a closer photo. Never invent unreadable text. "
    "If the user asks for answers, give answers or solutions based on the visible text. "
    "GAME 'Города': accept only real cities; the next city starts with the last letter of the "
    "previous one; if it ends with 'ь', 'ъ' or 'ы', use the letter before it; never repeat cities."
)


def ask_gemini(contents, system=None):
    """Возвращает (ответ или None, текст ошибки)."""
    if not GEMINI_API_KEY:
        return None, "нет GEMINI_API_KEY"
    payload = {"contents": contents}
    if system:
        payload["system_instruction"] = {"parts": [{"text": system}]}
    errors = []
    for model in GEMINI_MODELS:
        try:
            r = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                headers={"x-goog-api-key": GEMINI_API_KEY},
                json=payload,
                timeout=60,
            )
            if r.status_code != 200:
                errors.append(f"{model} HTTP {r.status_code}: {r.text[:200]}")
                continue
            parts = r.json().get("candidates", [{}])[0].get("content", {}).get("parts", [])
            text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
            if text:
                return text, ""
            errors.append(f"{model}: пустой ответ")
        except Exception as e:
            errors.append(f"{model}: {e}")
    return None, " | ".join(errors)


def ask_openrouter(history, user_text, image_b64=None):
    if not OPENROUTER_KEY:
        return None, "нет OPENROUTER_KEY"
    content = user_text
    if image_b64:
        content = [
            {"type": "text", "text": user_text},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
        ]
    messages = [{"role": "system", "content": SYSTEM_PROMPT}] + history
    messages.append({"role": "user", "content": content})
    try:
        r = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={"Authorization": f"Bearer {OPENROUTER_KEY}"},
            json={"model": "openrouter/free", "messages": messages, "max_tokens": 1500},
            timeout=60,
        )
        if r.status_code != 200:
            return None, f"OpenRouter HTTP {r.status_code}: {r.text[:200]}"
        text = r.json()["choices"][0]["message"]["content"]
        return (text.strip() if text else None), "OpenRouter: пустой ответ"
    except Exception as e:
        return None, f"OpenRouter: {e}"


def clean_text(text):
    """Убирает разметку LaTeX и Markdown, не трогая блоки кода."""
    chunks = text.split("```")
    for i in range(0, len(chunks), 2):
        s = chunks[i]
        s = re.sub(r"\\frac\{([^{}]+)\}\{([^{}]+)\}", r"(\1)/(\2)", s)
        s = re.sub(r"\\sqrt\{([^{}]+)\}", r"√(\1)", s)
        for old, new in {r"\left": "", r"\right": "", r"\times": "×", r"\cdot": "·",
                         r"\div": "÷", r"\pm": "±", r"\neq": "≠", r"\leq": "≤",
                         r"\geq": "≥", r"\(": "", r"\)": "", r"\[": "", r"\]": "",
                         "$$": "", "**": ""}.items():
            s = s.replace(old, new)
        chunks[i] = s
    return "```".join(chunks)


def download_photo(message):
    info = bot.get_file(message.photo[-1].file_id)
    data = bot.download_file(info.file_path)
    if PIL_AVAILABLE:
        img = ImageOps.exif_transpose(Image.open(BytesIO(data))).convert("RGB")
        img.thumbnail((1536, 1536))
        out = BytesIO()
        img.save(out, format="JPEG", quality=85)
        data = out.getvalue()
    return base64.b64encode(data).decode("ascii")


def handle_ai(m, text):
    has_photo = bool(m.photo)
    status = Status(m, "🔍 Анализирую фото" if has_photo else "✍️ Печатаю")
    try:
        bot.send_chat_action(m.chat.id, "typing")
        image = download_photo(m) if has_photo else None

        # Если отвечают на сообщение, передаём его текст модели
        prompt = text
        quoted = m.reply_to_message
        if quoted and (quoted.text or quoted.caption):
            prompt = f"(Ответ на сообщение: «{(quoted.text or quoted.caption)[:1000]}»)\n{text}"

        history = list(chat_histories.get(m.chat.id, []))
        contents = [
            {"role": "model" if h["role"] == "assistant" else "user",
             "parts": [{"text": h["content"]}]}
            for h in history
        ]
        parts = [{"text": prompt}]
        if image:
            parts.append({"inline_data": {"mime_type": "image/jpeg", "data": image}})
        contents.append({"role": "user", "parts": parts})

        reply, error = ask_gemini(contents, SYSTEM_PROMPT)
        if not reply:
            reply, or_error = ask_openrouter(history, prompt, image)
            error += " | " + or_error
        if not reply:
            print(f"Ошибка моделей: {error}", flush=True)
            status.finish("⚠️ ИИ сейчас недоступен. Попробуйте позже.")
            return

        history += [
            {"role": "user", "content": ("[Фото] " if has_photo else "") + prompt},
            {"role": "assistant", "content": reply},
        ]
        chat_histories[m.chat.id] = history[-HISTORY_LIMIT:]
        status.finish(clean_text(reply))
    except Exception as e:
        print(f"AI ERROR: {e}".replace(TOKEN, "***"), flush=True)
        status.finish("⚠️ Не получилось обработать запрос.")


# ---------- КАРТИНКИ (AI HORDE) ----------
IMAGE_RE = re.compile(
    r"^(?:(?:бот|ишак|эй)\b[\s,:!]*)?"
    r"(?:нарисуй картинку|нарисуй|нарисовать|сгенерируй|сгенирируй|сгенерировать|"
    r"создай картинку|создай изображение)\b[\s,:]*(.*)$",
    re.IGNORECASE | re.DOTALL,
)


def handle_image(m, prompt):
    if not prompt:
        bot.reply_to(m, "Напишите, что нарисовать. Например: нарисуй кота в космосе")
        return
    status = Status(m, "🎨 Готовлю запрос")
    agent = {"Client-Agent": "AllianceVSBot:1.0:telegram"}
    api = "https://aihorde.net/api/v2/generate"
    try:
        translated, _ = ask_gemini([{"role": "user", "parts": [{"text":
            f"Translate to English for image generation, output ONLY the prompt: {prompt}"}]}])
        r = requests.post(
            f"{api}/async",
            headers={**agent, "apikey": os.environ.get("HORDE_API_KEY", "0000000000")},
            json={"prompt": translated or prompt,
                  "params": {"width": 512, "height": 512, "steps": 25, "n": 1},
                  "nsfw": False, "censor_nsfw": True, "r2": True},
            timeout=30,
        )
        r.raise_for_status()
        job = r.json()["id"]
        status.label("⏳ Жду очередь AI Horde")

        deadline = time.time() + 180
        while time.time() < deadline:
            time.sleep(5)
            check = requests.get(f"{api}/check/{job}", headers=agent, timeout=20)
            if check.status_code != 200:
                continue
            state = check.json()
            if state.get("faulted") or state.get("is_possible") is False:
                raise RuntimeError("AI Horde не может выполнить задачу")
            if state.get("done"):
                break
        else:
            raise TimeoutError("слишком долгая очередь")

        result = requests.get(f"{api}/status/{job}", headers=agent, timeout=30).json()
        img = result["generations"][0]["img"]
        if img.startswith("http"):
            download = requests.get(img, timeout=30)
            download.raise_for_status()
            data = download.content
        else:
            data = base64.b64decode(img)
        photo = BytesIO(data)
        if PIL_AVAILABLE:
            photo = BytesIO()
            Image.open(BytesIO(data)).convert("RGB").save(photo, format="JPEG", quality=92)
            photo.seek(0)
        bot.send_photo(
            m.chat.id, photo,
            caption=(f"🖼 Запрос: <b>{html.escape(prompt[:600])}</b>\n"
                     f"👤 Автор: {html.escape(display_name(m.from_user))}"),
            parse_mode="HTML",
        )
        status.delete()
    except Exception as e:
        print(f"AI HORDE ERROR: {e}", flush=True)
        status.finish("❌ Не удалось создать картинку. Попробуйте позже.")


# ---------- КАРТОЧКИ ----------
PLANES = {
    "Обычная": ["Кукурузник Ан-2", "Учебный Як-52", "Почтовый самолет По-2"],
    "Редкая": ["Boeing 737", "Airbus A320", "Транспортник Ил-76"],
    "Мифическая": ["Истребитель Су-35", "Истребитель F-22 Raptor", "Бомбардировщик Ту-160"],
    "Легендарная": ["Сверхзвуковой Конкорд", "Гигантский Ан-225 «Мрия»"],
    "Ультра": ["Разведчик SR-71 Blackbird", "Космический шаттл Discovery"],
}
ICONS = {"Обычная": "🟢", "Редкая": "🔵", "Мифическая": "🟣", "Легендарная": "🟡", "Ультра": "🌟"}
WEIGHTS = {"Обычная": 60, "Редкая": 25, "Мифическая": 10, "Легендарная": 4, "Ультра": 1}


def handle_card(m):
    if not is_group(m):
        bot.reply_to(m, "⚠️ Карточки можно получать только в групповых чатах.")
        return
    uid = str(m.from_user.id)
    tester = is_tester(m.from_user)
    today = datetime.now().strftime("%Y-%m-%d")
    with data_lock:
        eco = load_json(ECONOMY_FILE)
        wallet = eco.setdefault(uid, {"coins": START_COINS, "last_card_date": ""})
        error = None
        if not tester:
            if wallet.get("last_card_date") == today:
                error = "⏳ Сегодня вы уже получали карточку. Приходите завтра!"
            elif wallet["coins"] < CARD_COST:
                error = f"❌ Нужно {CARD_COST} 🪙, у вас {wallet['coins']} 🪙."
            else:
                wallet["coins"] -= CARD_COST
                wallet["last_card_date"] = today
                save_json(ECONOMY_FILE, eco)
        if not error:
            rarity = random.choices(list(WEIGHTS), weights=list(WEIGHTS.values()))[0]
            name = random.choice(PLANES[rarity])
            cards = load_json(CARDS_FILE)
            cards.setdefault(uid, []).append(name)
            save_json(CARDS_FILE, cards)
            share = round(100 * sum(name in c for c in cards.values()) / len(cards), 1)
    if error:
        bot.reply_to(m, error)
        return
    footer = "🛠 Режим тестировщика" if tester else f"🪙 Баланс: {wallet['coins']}"
    bot.reply_to(
        m,
        f"✈️ <b>Карточка авиации</b>\n\n"
        f"👤 Владелец: {html.escape(display_name(m.from_user))}\n"
        f"🛩 <b>{html.escape(name)}</b>\n"
        f"{ICONS[rarity]} Редкость: <b>{rarity}</b>\n"
        f"🌐 Есть у <b>{share}%</b> коллекционеров\n\n{footer}",
        parse_mode="HTML",
    )


def show_collection(m):
    cards = load_json(CARDS_FILE).get(str(m.from_user.id), [])
    if not cards:
        bot.reply_to(m, "У вас пока нет карточек. Напишите «ишак» в группе.")
        return
    lines = [f"• {name} × {cards.count(name)}" for name in sorted(set(cards))]
    bot.reply_to(m, "🛩 Ваша коллекция:\n" + "\n".join(lines))


# ---------- КТО и СБОР ----------
def chat_members(chat_id, limit):
    ids = list(load_json(STATS_FILE).get(str(chat_id), {}))
    random.shuffle(ids)
    found = []
    for uid in ids:
        try:
            member = bot.get_chat_member(chat_id, int(uid))
        except Exception:
            continue
        if member.status not in ("left", "kicked") and not member.user.is_bot:
            found.append(member.user)
        if len(found) >= limit:
            break
    return found


def handle_who(m, topic):
    users = chat_members(m.chat.id, 1) or [m.from_user]
    topic = topic[:200].rstrip("?!. ")
    topic = topic[:1].upper() + topic[1:]
    bot.reply_to(m, f"{html.escape(topic)} — {mention(users[0])}", parse_mode="HTML")


def handle_call(m):
    users = chat_members(m.chat.id, 50)
    if not users:
        bot.reply_to(m, "⚠️ В базе пока нет участников.")
        return
    bot.reply_to(m, f"<b>{html.escape(display_name(m.from_user))} зовёт всех!</b> 📢",
                 parse_mode="HTML")
    for i in range(0, len(users), 5):  # Telegram уведомляет не более 5 упоминаний
        bot.send_message(m.chat.id, " ".join(map(mention, users[i:i + 5])), parse_mode="HTML")


# ---------- МОДЕРАЦИЯ ----------
def parse_time(text):
    """'10 мин' -> (600, '10 мин'). Пусто -> (0, ''). Ошибка -> None."""
    text = text.strip().lower()
    if not text:
        return 0, ""
    match = re.match(r"^(\d+)\s*(сек\w*|с|мин\w*|м|час\w*|ч|дн\w*|день|д|s|m|h|d)\b", text)
    if not match:
        return None
    unit = match.group(2)[0]
    seconds = int(match.group(1)) * {"с": 1, "s": 1, "м": 60, "m": 60,
                                     "ч": 3600, "h": 3600, "д": 86400, "d": 86400}[unit]
    if not 30 <= seconds <= 366 * 86400:  # иначе Telegram банит навсегда
        return None
    return seconds, match.group(0)


def moderation_target(m, need_rank):
    """Проверяет права и возвращает нарушителя или None."""
    actor_rank = get_rank(m.chat.id, m.from_user)
    if actor_rank < need_rank:
        bot.reply_to(m, f"⚠️ Нужен ранг {need_rank} или выше.")
        return None
    if not m.reply_to_message:
        bot.reply_to(m, "Ответьте на сообщение пользователя.")
        return None
    target = m.reply_to_message.from_user
    if target.id in (bot_me().id, m.from_user.id) or get_rank(m.chat.id, target) >= actor_rank:
        bot.reply_to(m, "⚠️ Нельзя применить к себе, боту или равному/старшему по рангу.")
        return None
    return target


def moderate(m, command, arg):
    need = {"бан": 4, "разбан": 4, "мут": 2, "размут": 2, "варн": 3, "снять варн": 3}[command]
    duration, label = 0, ""
    if command in ("бан", "мут"):
        parsed = parse_time(arg)
        if parsed is None:
            bot.reply_to(m, "Формат: бан 10 мин / мут 2 ч / мут 1 день (от 30 сек до 366 дней)")
            return
        duration, label = parsed
    target = moderation_target(m, need)
    if not target:
        return
    chat_id, name = m.chat.id, display_name(target)
    until = int(time.time()) + duration if duration else None
    try:
        if command == "бан":
            bot.ban_chat_member(chat_id, target.id, until_date=until)
            text = f"⛔ {name} заблокирован " + (f"на {label}" if duration else "навсегда")
        elif command == "разбан":
            bot.unban_chat_member(chat_id, target.id, only_if_banned=True)
            text = f"✅ {name} разбанен"
        elif command == "мут":
            bot.restrict_chat_member(chat_id, target.id, until_date=until,
                                     can_send_messages=False)
            text = f"🔇 {name} в муте " + (f"на {label}" if duration else "бессрочно")
        elif command == "размут":
            # Возвращаем стандартные права этого чата
            perms = bot.get_chat(chat_id).permissions
            bot.restrict_chat_member(chat_id, target.id, permissions=perms,
                                     use_independent_chat_permissions=True)
            text = f"🔊 {name} размучен"
        else:
            with data_lock:
                warns = load_json(WARNS_FILE)
                chat = warns.setdefault(str(chat_id), {})
                count = chat.get(str(target.id), 0)
                count = max(0, count - 1) if command == "снять варн" else count + 1
                chat[str(target.id)] = count
                save_json(WARNS_FILE, warns)
            text = f"⚠️ Предупреждения {name}: {count}/3"
            if count >= 3:
                bot.ban_chat_member(chat_id, target.id)
                with data_lock:
                    warns = load_json(WARNS_FILE)
                    warns.setdefault(str(chat_id), {})[str(target.id)] = 0
                    save_json(WARNS_FILE, warns)
                text = f"⛔ У {name} 3 варна. Бан."
        bot.reply_to(m, text)
    except Exception as e:
        bot.reply_to(m, f"Ошибка: {e}\nПроверьте, что бот админ с правом блокировки.")


def handle_set_rank(m, level):
    target = moderation_target(m, 5)
    if not target:
        return
    if level >= get_rank(m.chat.id, m.from_user):
        bot.reply_to(m, "Можно выдать только ранг ниже своего.")
        return
    set_rank(m.chat.id, target.id, level)
    bot.reply_to(m, f"✅ {display_name(target)}: ранг {level}")


def clear_stats(m):
    if get_rank(m.chat.id, m.from_user) < 3:
        bot.reply_to(m, "⚠️ Очистка доступна с 3 ранга.")
        return
    with data_lock:
        stats = load_json(STATS_FILE)
        stats.pop(str(m.chat.id), None)
        save_json(STATS_FILE, stats)
    bot.reply_to(m, "🗑 Статистика чата очищена.")


# ---------- СТАТИСТИКА ----------
def count_message(chat_id, user_id):
    today = datetime.now().strftime("%Y-%m-%d")
    with data_lock:
        stats = load_json(STATS_FILE)
        data = stats.setdefault(str(chat_id), {}).setdefault(str(user_id), {})
        if data.get("daily_date") != today:
            data["daily_date"], data["daily_count"] = today, 0
        data["total"] = data.get("total", 0) + 1
        data["daily_count"] += 1
        save_json(STATS_FILE, stats)
        change_coins(user_id, 2)


def show_stats(m, all_time):
    today = datetime.now().strftime("%Y-%m-%d")
    chat = load_json(STATS_FILE).get(str(m.chat.id), {})
    rows = []
    for uid, d in chat.items():
        count = d.get("total", 0) if all_time else (
            d.get("daily_count", 0) if d.get("daily_date") == today else 0)
        if count:
            rows.append((count, uid))
    rows.sort(reverse=True)
    title = "📈 За всё время" if all_time else "📊 За сегодня"
    lines = [f"{title}. Всего сообщений: {sum(c for c, _ in rows)}", ""]
    for count, uid in rows[:15]:
        try:
            name = display_name(bot.get_chat_member(m.chat.id, int(uid)).user)
        except Exception:
            name = f"ID {uid}"
        lines.append(f"• {name}: {count}")
    bot.reply_to(m, "\n".join(lines))


HELP = """Команды Альянс VS:

✈️ ишак — карточка самолёта
🛩 коллекция — ваши карточки
🪙 баланс
🎨 нарисуй [описание]
📷 фото с заданием (в группе подпись начинайте с «бот»)
💬 бот [вопрос]; забыть — очистить память диалога
+ник [имя]
📊 стата / стата вся
📢 сбор
🎲 кто [текст]

Модерация (ответом на сообщение):
бан [время] / разбан
мут [время] / размут
варн / снять варн
ранг 1-4
сбросить стат"""


# ---------- МАРШРУТИЗАЦИЯ ----------
def route(m):
    text = (m.text or m.caption or "").strip()
    if not text and not m.photo:
        return
    register_user(m.chat.id)
    group = is_group(m)
    if group:
        count_message(m.chat.id, m.from_user.id)
    low = text.lower()

    if m.content_type == "text":
        command = low.split("@")[0]
        if command in ("/start", "/help", "помощь", "команды", "список команд"):
            return bot.reply_to(m, HELP)
        image = IMAGE_RE.match(text)
        if image:
            return handle_image(m, image.group(1).strip())
        if low == "ишак":
            return handle_card(m)
        if low == "коллекция":
            return show_collection(m)
        if low == "баланс":
            return bot.reply_to(m, f"🪙 Баланс: {change_coins(m.from_user.id, 0)}")
        if low.startswith("+ник "):
            nick = text[5:].strip()[:32]
            if nick:
                set_nick(m.from_user.id, nick)
                bot.reply_to(m, f"Ваш ник: {nick}")
            return
        if low in ("забыть", "бот забудь"):
            chat_histories.pop(m.chat.id, None)
            return bot.reply_to(m, "🧹 Память диалога очищена.")

        if group:
            if low in ("сбор", "собираемся", "все на сбор", "общий сбор", "созвать"):
                return handle_call(m)
            if low in ("очистить", "сбросить стат", "сбросить статистику"):
                return clear_stats(m)
            if low in ("стата", "статистика"):
                return show_stats(m, False)
            if low in ("стата вся", "вся стата", "история стата"):
                return show_stats(m, True)
            who = re.match(r"^(?:(?:бот|ишак|эй)\b[\s,:]*)?кто\s+(.+)$", text, re.I)
            if who:
                return handle_who(m, who.group(1))
            rank = re.fullmatch(r"ранг\s+([1-4])", low)
            if rank:
                return handle_set_rank(m, int(rank.group(1)))
            mod = re.fullmatch(r"(разбан|размут|снять варн|варн|пред)", low)
            if mod:
                return moderate(m, "варн" if low == "пред" else low, "")
            mod = re.fullmatch(r"(бан|мут)(?:\s+(\d.*))?", low)
            if mod:
                return moderate(m, mod.group(1), mod.group(2) or "")

    if group:
        username = (bot_me().username or "").lower()
        mentioned = f"@{username}" in low
        replied = m.reply_to_message and m.reply_to_message.from_user.id == bot_me().id
        called = re.match(r"^(бот|эй|ишак)\b", low)
        if not (mentioned or replied or called):
            return

    handle_ai(m, text or "Перечисли задания на фото и помоги решить их пошагово.")


def safe_route(m):
    try:
        route(m)
    except Exception as e:
        print(f"ОШИБКА: {e}".replace(TOKEN, "***"), flush=True)


executor = ThreadPoolExecutor(max_workers=8)


@bot.message_handler(content_types=["text", "photo"])
def on_message(m):
    executor.submit(safe_route, m)


if __name__ == "__main__":
    print("✅ Бот «Альянс VS» запущен", flush=True)
    bot.infinity_polling(timeout=30, long_polling_timeout=30, skip_pending=True)
