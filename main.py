import telebot
import requests
import json
import random
import re
import os
import time
import base64
import threading
from io import BytesIO
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor

try:
    from PIL import Image, ImageOps
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

TOKEN = "9148486961:AAFe7f88khTY2yb4-ErKqlEK_KfhUNX-fSM"
# Твой ключ Gemini (начинается на AQ)
GEMINI_API_KEY = "AQ.Ab8RN6LxVEGUZZ8w-bKnfzrlfaxh0KQppMnUILIGwHITa4mqqg"  # <-- ПРОВЕРЬ, ЧТО ЭТО ТВОЙ ПОЛНЫЙ КЛЮЧ

bot = telebot.TeleBot(TOKEN)

# --- СПИСОК ТЕСТИРОВЩИКОВ ---
TESTERS = ["xnr_v1"]

def is_tester(user):
    if not user or not user.username:
        return False
    return user.username.lower() in [t.lower() for t in TESTERS]

chat_histories = {}
USERS_FILE = "users.txt"
WARNS_FILE = "warns.json"
RANKS_FILE = "ranks.json"
STATS_FILE = "stats.json"
NICKS_FILE = "nicks.json"
ECONOMY_FILE = "economy.json"
CARDS_FILE = "user_cards.json"

def load_json(filename):
    if os.path.exists(filename):
        try:
            with open(filename, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}

def save_json(filename, data):
    try:
        with open(filename, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass

def get_user_rank(chat_id, user_id, is_telegram_admin, user_obj=None):
    if user_obj and is_tester(user_obj):
        return 6
    ranks = load_json(RANKS_FILE)
    chat_id_str = str(chat_id)
    user_id_str = str(user_id)
    if chat_id_str in ranks and isinstance(ranks[chat_id_str], dict) and user_id_str in ranks[chat_id_str]:
        return int(ranks[chat_id_str][user_id_str])
    if is_telegram_admin:
        return 5
    return 1

def set_user_rank(chat_id, user_id, rank_level):
    ranks = load_json(RANKS_FILE)
    chat_id_str = str(chat_id)
    user_id_str = str(user_id)
    if chat_id_str not in ranks or not isinstance(ranks[chat_id_str], dict):
        ranks[chat_id_str] = {}
    ranks[chat_id_str][user_id_str] = int(rank_level)
    save_json(RANKS_FILE, ranks)

def load_warns():
    return load_json(WARNS_FILE)

def save_warns(w):
    save_json(WARNS_FILE, w)

def set_user_nick(user_id, nick):
    nicks = load_json(NICKS_FILE)
    nicks[str(user_id)] = nick.strip()
    save_json(NICKS_FILE, nicks)

def get_user_display_name(user):
    nicks = load_json(NICKS_FILE)
    uid_str = str(user.id)
    if uid_str in nicks and nicks[uid_str]:
        return f"{nicks[uid_str]} (@{user.username})" if user.username else nicks[uid_str]
    return f"{user.first_name} (@{user.username})" if user.username else user.first_name

def add_user_coins(user_id, amount):
    eco = load_json(ECONOMY_FILE)
    uid_str = str(user_id)
    if uid_str not in eco:
        eco[uid_str] = {"coins": 100, "last_card_date": ""}
    eco[uid_str]["coins"] = eco[uid_str].get("coins", 100) + amount
    save_json(ECONOMY_FILE, eco)

def get_user_wallet(user_id):
    eco = load_json(ECONOMY_FILE)
    uid_str = str(user_id)
    if uid_str not in eco:
        eco[uid_str] = {"coins": 200, "last_card_date": ""}
        save_json(ECONOMY_FILE, eco)
    return eco[uid_str]

# --- АНИМИРОВАННЫЙ СТАТУС ---
DOT_FRAMES = ["·  •  ●", "•  ●  ·", "●  ·  •", "·  ·  •", "·  •  ●", "•  ●  ●"]

class StatusAnimator:
    def __init__(self, chat_id, reply_to_id, label, interval=0.3):
        self.chat_id = chat_id
        self.reply_to_id = reply_to_id
        self.label = label
        self.interval = interval
        self.message_id = None
        self._stop_event = threading.Event()
        self._thread = None
        self._lock = threading.Lock()

    def start(self):
        first_text = f"{self.label} {DOT_FRAMES[0]}"
        try:
            msg = bot.send_message(self.chat_id, first_text, reply_to_message_id=self.reply_to_id)
            self.message_id = msg.message_id
        except Exception:
            self.message_id = None
            return
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def set_label(self, new_label):
        with self._lock:
            self.label = new_label
        if self.message_id and not self._stop_event.is_set():
            try:
                bot.edit_message_text(f"{self.label} {DOT_FRAMES[0]}", self.chat_id, self.message_id)
            except Exception:
                pass

    def _run(self):
        idx = 1
        while not self._stop_event.wait(self.interval):
            if not self.message_id or self._stop_event.is_set():
                break
            with self._lock:
                current_label = self.label
            frame = DOT_FRAMES[idx % len(DOT_FRAMES)]
            idx += 1
            try:
                bot.edit_message_text(f"{current_label} {frame}", self.chat_id, self.message_id)
            except Exception:
                pass

    def finish_with_reply(self, fallback_msg, final_text):
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=0.4)
        final_text = clean_math_text(final_text or "")
        if not final_text:
            return
        max_len = 4000
        parts = [final_text[i:i + max_len] for i in range(0, len(final_text), max_len)]
        if self.message_id:
            try:
                bot.edit_message_text(parts[0], self.chat_id, self.message_id)
                for p in parts[1:]:
                    bot.send_message(self.chat_id, p)
                return
            except Exception:
                pass
        bot.reply_to(fallback_msg, parts[0])
        for p in parts[1:]:
            bot.send_message(self.chat_id, p)

# --- ОБРАБОТКА ВХОДЯЩЕГО ФОТО ---
def prepare_telegram_photo(message):
    if not message.photo:
        return None, None
    best_photo = message.photo[-1]
    file_info = bot.get_file(best_photo.file_id)
    file_url = f"https://api.telegram.org/file/bot{TOKEN}/{file_info.file_path}"
    resp = requests.get(file_url, timeout=20)
    if resp.status_code != 200:
        raise RuntimeError(f"Не удалось скачать фото из Telegram (HTTP {resp.status_code})")
    raw_bytes = resp.content
    mime_type = "image/jpeg"
    if PIL_AVAILABLE:
        try:
            img = Image.open(BytesIO(raw_bytes))
            img = ImageOps.exif_transpose(img)
            if img.mode != "RGB":
                img = img.convert("RGB")
            max_side = 1536
            w, h = img.size
            if max(w, h) > max_side:
                scale = max_side / float(max(w, h))
                img = img.resize((int(w * scale), int(h * scale)), Image.Resampling.LANCZOS)
            out = BytesIO()
            img.save(out, format="JPEG", quality=82, optimize=True)
            raw_bytes = out.getvalue()
            mime_type = "image/jpeg"
        except Exception as pil_err:
            print(f"PIL optimize warning: {pil_err}", flush=True)
    return raw_bytes, mime_type

# --- БАЗА КАРТОЧЕК (САМОЛЕТЫ) ---
PLANE_CARDS = [
    {"name": "Кукурузник Ан-2", "type": "Самолет", "rarity": "Обычная"},
    {"name": "Учебный Як-52", "type": "Самолет", "rarity": "Обычная"},
    {"name": "Почтовый самолет Po-2", "type": "Самолет", "rarity": "Обычная"},
    {"name": "Boeing 737", "type": "Самолет", "rarity": "Редкая"},
    {"name": "Airbus A320", "type": "Самолет", "rarity": "Редкая"},
    {"name": "Транспортник Ил-76", "type": "Самолет", "rarity": "Редкая"},
    {"name": "Истребитель Су-35", "type": "Самолет", "rarity": "Мифическая"},
    {"name": "Истребитель F-22 Raptor", "type": "Самолет", "rarity": "Мифическая"},
    {"name": "Стратегический бомбардировщик Ту-160", "type": "Самолет", "rarity": "Мифическая"},
    {"name": "Сверхзвуковой Конкорд", "type": "Самолет", "rarity": "Легендарная"},
    {"name": "Гигантский Ан-225 «Мрия»", "type": "Самолет", "rarity": "Легендарная"},
    {"name": "Самолет-разведчик SR-71 Blackbird", "type": "Самолет", "rarity": "Ультра"},
    {"name": "Космический шаттл Discovery", "type": "Космолет", "rarity": "Ультра"}
]

def handle_card_drop(m):
    if m.chat.type not in ['group', 'supergroup']:
        bot.reply_to(m, "⚠️ Карточки можно получать только в групповых чатах Альянс VS!")
        return
    user_id = m.from_user.id
    tester_mode = is_tester(m.from_user)
    today_str = datetime.now().strftime("%Y-%m-%d")
    wallet = get_user_wallet(user_id)
    card_cost = 50
    if not tester_mode:
        if wallet.get("last_card_date") == today_str:
            bot.reply_to(m, f"⏳ {get_user_display_name(m.from_user)}, вы уже открывали ежедневную карточку сегодня! Приходите завтра.")
            return
        if wallet["coins"] < card_cost:
            bot.reply_to(m, f"❌ У вас недостаточно монеток! Стоимость карточки: {card_cost} 🪙 (У вас: {wallet['coins']} 🪙).")
            return
        wallet["coins"] -= card_cost
        wallet["last_card_date"] = today_str
        eco = load_json(ECONOMY_FILE)
        eco[str(user_id)] = wallet
        save_json(ECONOMY_FILE, eco)
    roll = random.random() * 100
    if roll <= 1:
        target_rarity = "Ультра"
    elif roll <= 5:
        target_rarity = "Легендарная"
    elif roll <= 15:
        target_rarity = "Мифическая"
    elif roll <= 40:
        target_rarity = "Редкая"
    else:
        target_rarity = "Обычная"
    pool = [c for c in PLANE_CARDS if c["rarity"] == target_rarity]
    card = random.choice(pool)
    all_cards = load_json(CARDS_FILE)
    uid_str = str(user_id)
    if uid_str not in all_cards:
        all_cards[uid_str] = []
    all_cards[uid_str].append(card["name"])
    save_json(CARDS_FILE, all_cards)
    total_users_count = max(1, len(load_json(USERS_FILE)))
    owners_count = sum(1 for u_list in all_cards.values() if card["name"] in u_list)
    percentage = round((owners_count / total_users_count) * 100, 1)
    rarity_icons = {"Обычная": "🟢", "Редкая": "🔵", "Мифическая": "🟣", "Легендарная": "🟡", "Ультра": "🌟"}
    icon = rarity_icons.get(card["rarity"], "🎴")
    if tester_mode:
        footer_text = "🛠 <b>Режим тестировщика (@xnr_v1):</b> Безлимитно и бесплатно!"
    else:
        footer_text = f"🪙 Списано: {card_cost} монет. Баланс: {wallet['coins']} 🪙"
    text = (
        f"✈️ <b>Ежедневная карточка авиации!</b>\n\n"
        f"👤 Владелец: {get_user_display_name(m.from_user)}\n"
        f"🛩 Название: <b>{card['name']}</b> ({card['type']})\n"
        f"{icon} Редкость: <b>{card['rarity']}</b>\n"
        f"🌐 Такая карточка есть всего у <b>{percentage}%</b> пользователей проекта!\n\n"
        f"{footer_text}"
    )
    bot.reply_to(m, text, parse_mode="HTML")

# --- ГЕНЕРАЦИЯ ИЗОБРАЖЕНИЙ ЧЕРЕЗ AI HORDE ---
def handle_image_generation(m, text):
    prompt = re.sub(
        r'^(бот|ишак|эй)[,\s:]*(нарисуй|нарисовать|сгенерируй|сгенирируй|сгенерировать)?|^(нарисуй|нарисовать|сгенерируй|сгенирируй|сгенерировать|создай картинку|создай изображение|нарисуй картинку)\s*',
        '',
        text.strip(),
        flags=re.IGNORECASE
    ).strip()
    if not prompt:
        prompt = text.strip()
    anim = StatusAnimator(m.chat.id, m.message_id, "🎨 Готовлю запрос для AI Horde", interval=0.3)
    anim.start()
    try:
        bot.send_chat_action(m.chat.id, 'upload_photo')
    except Exception:
        pass
    try:
        gen_prompt = prompt
        anim.set_label("🌐 Перевожу промпт")
        try:
            trans_headers = {
                "x-goog-api-key": GEMINI_API_KEY,
                "Content-Type": "application/json"
            }
            trans_data = {
                "contents": [{"parts": [{"text": f"Translate to English for image generation, output ONLY prompt: {prompt}"}]}]
            }
            t_response = requests.post(
                "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.6-flash:generateContent",
                headers=trans_headers,
                json=trans_data,
                timeout=12
            )
            if t_response.status_code == 200:
                t_res = t_response.json()
                translated = t_res.get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "").strip()
                if translated:
                    gen_prompt = translated
            else:
                print(f"Ошибка Gemini API ({t_response.status_code}): {t_response.text}", flush=True)
        except Exception as translation_error:
            print(f"Ошибка перевода промпта: {translation_error}", flush=True)
        anim.set_label("⏳ Ставлю в очередь AI Horde")
        horde_headers = {
            "apikey": "0000000000",
            "Client-Agent": "AllianceVSBot:1.0:telegram",
            "Content-Type": "application/json"
        }
        submit_payload = {
            "prompt": gen_prompt,
            "params": {
                "width": 512,
                "height": 512,
                "steps": 25,
                "n": 1
            },
            "nsfw": False,
            "censor_nsfw": True,
            "r2": True
        }
        submit_resp = requests.post(
            "https://aihorde.net/api/v2/generate/async",
            headers=horde_headers,
            json=submit_payload,
            timeout=25
        )
        if submit_resp.status_code not in (200, 202):
            raise RuntimeError(f"AI Horde submit HTTP {submit_resp.status_code}: {submit_resp.text[:400]}")
        req_id = submit_resp.json().get("id")
        if not req_id:
            raise RuntimeError("AI Horde не вернул ID задачи.")
        image_bytes = None
        deadline = time.time() + 120
        while time.time() < deadline:
            time.sleep(3.5)
            check_resp = requests.get(
                f"https://aihorde.net/api/v2/generate/check/{req_id}",
                headers={"Client-Agent": "AllianceVSBot:1.0:telegram"},
                timeout=15
            )
            if check_resp.status_code != 200:
                continue
            status_data = check_resp.json()
            if status_data.get("done"):
                anim.set_label("📥 Забираю картинку")
                status_final = requests.get(
                    f"https://aihorde.net/api/v2/generate/status/{req_id}",
                    headers={"Client-Agent": "AllianceVSBot:1.0:telegram"},
                    timeout=25
                ).json()
                generations = status_final.get("generations") or []
                if not generations:
                    raise RuntimeError("Задача завершена, но изображение не получено.")
                img_entry = generations[0].get("img", "")
                if img_entry.startswith("http"):
                    img_dl = requests.get(img_entry, timeout=25)
                    if img_dl.status_code != 200:
                        raise RuntimeError(f"Не удалось скачать картинку: HTTP {img_dl.status_code}")
                    image_bytes = img_dl.content
                elif img_entry:
                    image_bytes = base64.b64decode(img_entry)
                else:
                    raise RuntimeError("Пустое поле изображения в ответе AI Horde.")
                break
        if not image_bytes:
            raise RuntimeError("Превышено время ожидания генерации в очереди AI Horde.")
        photo_file = BytesIO(image_bytes)
        photo_file.name = "horde_art.webp"
        photo_file.seek(0)
        bot.send_photo(
            m.chat.id,
            photo_file,
            caption=(
                f"🖼 Запрос: <b>{prompt}</b>\n"
                f"👤 Автор: {get_user_display_name(m.from_user)}\n"
                f"🎨 Сгенерировано через AI Horde"
            ),
            parse_mode="HTML"
        )
        anim._stop_event.set()
        if anim.message_id:
            try:
                bot.edit_message_text(f"✅ Готово: {prompt}", m.chat.id, anim.message_id)
            except Exception:
                pass
    except Exception as e:
        error_text = str(e)
        print(f"AI HORDE ERROR: {error_text}", flush=True)
        anim.finish_with_reply(m, f"❌ Ошибка генерации AI Horde:\n{error_text[:700]}")

# --- ФУНКЦИЯ "КТО..." ---
def handle_who_is(m, raw_txt):
    if m.chat.type not in ['group', 'supergroup']:
        return False
    clean = re.sub(r'^(бот|ишак|эй)[,\s:]*', '', raw_txt.strip(), flags=re.IGNORECASE)
    if not clean.lower().startswith("кто "):
        return False
    topic = clean[4:].strip().rstrip("?!.")
    if not topic:
        return False
    topic_cap = topic[0].upper() + topic[1:]
    stats = load_json(STATS_FILE)
    chat_id_str = str(m.chat.id)
    bot_id = bot.get_me().id
    candidate_ids = []
    if chat_id_str in stats and isinstance(stats[chat_id_str], dict):
        candidate_ids = [int(uid) for uid in stats[chat_id_str].keys() if uid.isdigit() and int(uid) != bot_id]
    if not candidate_ids:
        candidate_ids = [m.from_user.id]
    random.shuffle(candidate_ids)
    chosen_user = None
    for uid in candidate_ids[:15]:
        try:
            member = bot.get_chat_member(m.chat.id, uid)
            if member.status not in ['left', 'kicked'] and not member.user.is_bot:
                chosen_user = member.user
                break
        except Exception:
            continue
    if not chosen_user:
        chosen_user = m.from_user
    nicks = load_json(NICKS_FILE)
    display_name = nicks.get(str(chosen_user.id)) or chosen_user.first_name
    safe_name = display_name.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    if chosen_user.username:
        mention = f"@{chosen_user.username}"
    else:
        mention = f'<a href="tg://user?id={chosen_user.id}">{safe_name}</a>'
    safe_topic = topic_cap.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    bot.reply_to(m, f"{safe_topic} — {mention}", parse_mode="HTML")
    return True

# --- ФУНКЦИЯ "СБОР" ---
def handle_call_everyone(m):
    if m.chat.type not in ['group', 'supergroup']:
        return
    stats = load_json(STATS_FILE)
    chat_id_str = str(m.chat.id)
    bot_id = bot.get_me().id
    candidate_ids = []
    if chat_id_str in stats and isinstance(stats[chat_id_str], dict):
        candidate_ids = [int(uid) for uid in stats[chat_id_str].keys() if uid.isdigit() and int(uid) != bot_id]
    if not candidate_ids:
        bot.reply_to(m, "⚠️ В базе пока нет участников для сбора!")
        return
    mentions = []
    nicks = load_json(NICKS_FILE)
    for uid in candidate_ids[:25]:
        try:
            member = bot.get_chat_member(m.chat.id, uid)
            if member.status not in ['left', 'kicked'] and not member.user.is_bot:
                u = member.user
                name = nicks.get(str(u.id)) or u.first_name
                safe_name = name.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                if u.username:
                    mentions.append(f"@{u.username}")
                else:
                    mentions.append(f'<a href="tg://user?id={u.id}">{safe_name}</a>')
        except Exception:
            continue
    if not mentions:
        return
    caller_name = get_user_display_name(m.from_user)
    safe_caller = caller_name.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    bot.reply_to(m, f"<b>{safe_caller} позвал всех!</b> 📢\n\n" + " ".join(mentions), parse_mode="HTML")

# --- МОДЕРАЦИЯ ---
def parse_ru_time(text):
    if not text:
        return 0, ""
    text = text.lower().strip()
    match = re.search(r'(\d+)\s*(с|сек|секунд\w*|м|мин|минут\w*|ч|час\w*|д|дн\w*|день|s|m|h|d)', text)
    if not match:
        return 0, ""
    val = int(match.group(1))
    unit = match.group(2)
    if unit.startswith(('с', 's')):
        return val, f"{val} сек."
    elif unit.startswith(('м', 'm')):
        return val * 60, f"{val} мин."
    elif unit.startswith(('ч', 'h')):
        return val * 3600, f"{val} ч."
    elif unit.startswith(('д', 'd')):
        return val * 86400, f"{val} дн."
    return 0, ""

def execute_ban(m, time_part=""):
    if m.chat.type not in ['group', 'supergroup']:
        return
    if get_user_rank(m.chat.id, m.from_user.id, is_admin(m.chat.id, m.from_user.id), m.from_user) < 4:
        bot.reply_to(m, "Недостаточно прав! Бан доступен с 4 ранга.")
        return
    if not m.reply_to_message:
        bot.reply_to(m, "Ответьте на сообщение нарушителя.")
        return
    target_id = m.reply_to_message.from_user.id
    target_name = get_user_display_name(m.reply_to_message.from_user)
    duration, label = parse_ru_time(time_part)
    try:
        until = int(time.time()) + duration if duration > 0 else None
        bot.ban_chat_member(m.chat.id, target_id, until_date=until)
        bot.reply_to(m, f"Пользователь {target_name} заблокирован" + (f" на {label}" if duration > 0 else " навсегда"))
    except Exception as e:
        bot.reply_to(m, f"Ошибка: {e}")

def execute_mute(m, time_part=""):
    if m.chat.type not in ['group', 'supergroup']:
        return
    if get_user_rank(m.chat.id, m.from_user.id, is_admin(m.chat.id, m.from_user.id), m.from_user) < 2:
        bot.reply_to(m, "Мут доступен с 2 ранга.")
        return
    if not m.reply_to_message:
        bot.reply_to(m, "Ответьте на сообщение пользователя.")
        return
    target_id = m.reply_to_message.from_user.id
    target_name = get_user_display_name(m.reply_to_message.from_user)
    duration, label = parse_ru_time(time_part)
    try:
        until = int(time.time()) + duration if duration > 0 else None
        bot.restrict_chat_member(m.chat.id, target_id, can_send_messages=False, until_date=until)
        bot.reply_to(m, f"Пользователь {target_name} в муте" + (f" на {label}" if duration > 0 else ""))
    except Exception as e:
        bot.reply_to(m, f"Ошибка: {e}")

def execute_warn(m):
    if m.chat.type not in ['group', 'supergroup']:
        return
    if get_user_rank(m.chat.id, m.from_user.id, is_admin(m.chat.id, m.from_user.id), m.from_user) < 3:
        bot.reply_to(m, "Варн доступен с 3 ранга.")
        return
    if not m.reply_to_message:
        return
    target_id = str(m.reply_to_message.from_user.id)
    target_name = get_user_display_name(m.reply_to_message.from_user)
    chat_id_str = str(m.chat.id)
    warns = load_warns()
    if chat_id_str not in warns or not isinstance(warns[chat_id_str], dict):
        warns[chat_id_str] = {}
    cnt = warns[chat_id_str].get(target_id, 0) + 1
    warns[chat_id_str][target_id] = cnt
    save_warns(warns)
    if cnt >= 3:
        try:
            bot.ban_chat_member(m.chat.id, int(target_id))
            bot.reply_to(m, f"У {target_name} 3 варна! Автобан.")
            warns[chat_id_str][target_id] = 0
            save_warns(warns)
        except Exception as e:
            bot.reply_to(m, f"Ошибка: {e}")
    else:
        bot.reply_to(m, f"Предупреждение для {target_name} ({cnt}/3)")

def execute_clear_chat(m):
    if m.chat.type not in ['group', 'supergroup']:
        bot.reply_to(m, "⚠️ Эту команду можно использовать только в группах и супергруппах!")
        return
    user_id = m.from_user.id
    is_tg_adm = is_admin(m.chat.id, user_id)
    user_rank = get_user_rank(m.chat.id, user_id, is_tg_adm, m.from_user)
    if user_rank < 3 and not is_tg_adm:
        bot.reply_to(m, "⚠️ Очистка статистики доступна только администраторам (от 3 ранга)!")
        return
    chat_id_str = str(m.chat.id)
    stats = load_json(STATS_FILE)
    if chat_id_str in stats:
        del stats[chat_id_str]
        save_json(STATS_FILE, stats)
        bot.reply_to(m, "🗑 Статистика этого чата полностью очищена!")
    else:
        bot.reply_to(m, "ℹ️ В базе данных этого чата еще не было записей.")

# --- СТАТИСТИКА СООБЩЕНИЙ ---
def update_user_message_stats(chat_id, user_id):
    stats = load_json(STATS_FILE)
    chat_id_str = str(chat_id)
    user_id_str = str(user_id)
    today_date = datetime.now().strftime("%Y-%m-%d")
    if chat_id_str not in stats or not isinstance(stats[chat_id_str], dict):
        stats[chat_id_str] = {}
    if user_id_str not in stats[chat_id_str] or not isinstance(stats[chat_id_str][user_id_str], dict):
        stats[chat_id_str][user_id_str] = {"total": 0, "daily_date": today_date, "daily_count": 0}
    udata = stats[chat_id_str][user_id_str]
    if udata.get("daily_date") != today_date:
        udata["daily_date"] = today_date
        udata["daily_count"] = 0
    udata["total"] = udata.get("total", 0) + 1
    udata["daily_count"] = udata.get("daily_count", 0) + 1
    save_json(STATS_FILE, stats)
    add_user_coins(user_id, 2)

def get_chat_stats_data(chat_id):
    stats = load_json(STATS_FILE)
    chat_id_str = str(chat_id)
    today_date = datetime.now().strftime("%Y-%m-%d")
    if chat_id_str not in stats or not isinstance(stats[chat_id_str], dict):
        return [], 0, 0
    user_stats = []
    total_chat_daily = 0
    total_chat_history = 0
    for uid, udata in stats[chat_id_str].items():
        if not isinstance(udata, dict):
            continue
        d_count = udata.get("daily_count", 0) if udata.get("daily_date") == today_date else 0
        t_count = udata.get("total", 0)
        total_chat_daily += d_count
        total_chat_history += t_count
        user_stats.append((uid, d_count, t_count))
    return user_stats, total_chat_daily, total_chat_history

def register_user(chat_id):
    try:
        users = set()
        if os.path.exists(USERS_FILE):
            with open(USERS_FILE, "r", encoding="utf-8") as f:
                users = set(line.strip() for line in f if line.strip())
        if str(chat_id) not in users:
            with open(USERS_FILE, "a", encoding="utf-8") as f:
                f.write(f"{chat_id}\n")
    except Exception:
        pass

def is_admin(chat_id, user_id):
    try:
        member = bot.get_chat_member(chat_id, user_id)
        return member.status in ['creator', 'administrator']
    except Exception:
        return False

def clean_math_text(text):
    if not text:
        return text
    text = text.replace(r'\(', '').replace(r'\)', '').replace(r'\[', '').replace(r'\]', '')
    text = text.replace('$$', '').replace(r'\left', '').replace(r'\right', '')
    text = re.sub(r'\\frac\{([^{}]+)\}\{([^{}]+)\}', r'\1/\2', text)
    text = re.sub(r'\\sqrt\{([^{}]+)\}', r'√(\1)', text)
    replacements = {
        r'\times': '×',
        r'\cdot': '·',
        r'\div': '÷',
        r'\pm': '±',
        r'\le': '≤',
        r'\ge': '≥',
        r'\neq': '≠'
    }
    for k, v in replacements.items():
        text = text.replace(k, v)
    return text.replace('{', '').replace('}', '').replace('**', '')

def show_stats(m):
    if m.chat.type not in ['group', 'supergroup']:
        return
    user_stats, total_daily, _ = get_chat_stats_data(m.chat.id)
    user_stats.sort(key=lambda x: x[1], reverse=True)
    text = f"📊 Статистика за сегодня:\nВсего сообщений: {total_daily}\n\nАктивность:\n"
    for uid, d_msg, _ in user_stats[:10]:
        if d_msg == 0:
            continue
        try:
            member = bot.get_chat_member(m.chat.id, int(uid))
            name = get_user_display_name(member.user)
        except Exception:
            name = f"ID {uid}"
        text += f"- {name}: {d_msg} сообщ.\n"
    bot.reply_to(m, text)

def show_history_stats(m):
    if m.chat.type not in ['group', 'supergroup']:
        return
    user_stats, _, total_history = get_chat_stats_data(m.chat.id)
    user_stats.sort(key=lambda x: x[2], reverse=True)
    text = f"📈 Полная статистика за всю историю:\nВсего сообщений: {total_history}\n\nТоп участников:\n"
    for uid, _, t_msg in user_stats[:15]:
        try:
            member = bot.get_chat_member(m.chat.id, int(uid))
            name = get_user_display_name(member.user)
        except Exception:
            name = f"ID {uid}"
        text += f"- {name}: {t_msg} сообщ.\n"
    bot.reply_to(m, text)

def show_commands_list(m):
    help_text = (
        "Команды проекта Альянс VS:\n\n"
        "✈️ Карточки авиации:\n"
        "Ишак — получить карточку самолета\n\n"
        "🎨 Генерация изображений (AI Horde):\n"
        "Нарисуй / Сгенерируй [описание] — создать картинку\n\n"
        "📷 Фото и задания (Gemini):\n"
        "Отправьте фото (и при желании напишите, какие номера разобрать)\n\n"
        "Никнейм и Баланс:\n"
        "+ник [Имя] — установить личный ник\n"
        "Стата / Стата вся — статистика\n\n"
        "Модерация (реплаем):\n"
        "Бан [время] / Мут [время] / Варн\n"
        "Очистить / Сбросить стат — сброс статистики\n\n"
        "Фан и Сбор:\n"
        "Сбор — тегнуть всех участников\n"
        "Кто [текст] — выбрать случайного участника"
    )
    bot.reply_to(m, help_text)

# --- МНОГОПОТОЧНОСТЬ ---
executor = ThreadPoolExecutor(max_workers=8)
BOT_USERNAME = None

def get_cached_bot_username():
    global BOT_USERNAME
    if BOT_USERNAME is None:
        try:
            BOT_USERNAME = bot.get_me().username or ""
        except Exception:
            BOT_USERNAME = ""
    return BOT_USERNAME

@bot.message_handler(content_types=['text', 'photo'])
def handle_incoming_message(m):
    executor.submit(process_user_message, m)

def process_user_message(m):
    chat_id = m.chat.id
    register_user(chat_id)
    txt = m.caption if m.caption else m.text
    if not txt and m.content_type == 'photo':
        txt = "Посмотри на фото, перечисли задания на нём и помоги разобраться с ними пошагово."
    if not txt:
        return
    if m.chat.type in ['group', 'supergroup']:
        update_user_message_stats(chat_id, m.from_user.id)
    low_txt = txt.lower().strip()
    if m.content_type == 'text':
        image_commands = [
            "нарисуй",
            "нарисовать",
            "сгенерируй",
            "сгенирируй",
            "сгенерировать",
            "создай картинку",
            "создай изображение",
            "нарисуй картинку"
        ]
        if any(cmd in low_txt for cmd in image_commands):
            handle_image_generation(m, txt)
            return
        if low_txt == "ишак":
            handle_card_drop(m)
            return
        elif low_txt.startswith("+ник "):
            new_nick = txt[5:].strip()
            if new_nick:
                set_user_nick(m.from_user.id, new_nick)
                bot.reply_to(m, f"Ваш ник изменен на: {new_nick}")
            return
        elif low_txt in ["сбор", "собираемся", "все на сбор", "общий сбор", "зову всех", "созвать"]:
            handle_call_everyone(m)
            return
        elif low_txt in ["очистить", "сбросить стат", "сбросить статистику", "clear", "reset"]:
            execute_clear_chat(m)
            return
        elif handle_who_is(m, txt):
            return
        elif low_txt == "бан" or low_txt.startswith("бан "):
            execute_ban(m, low_txt[3:].strip())
            return
        elif low_txt == "мут" or low_txt.startswith("мут "):
            execute_mute(m, low_txt[3:].strip())
            return
        elif low_txt in ["варн", "пред", "предупреждение"]:
            execute_warn(m)
            return
        elif low_txt in ["стата вся", "история стата", "вся стата"]:
            show_history_stats(m)
            return
        elif low_txt in ["стата", "статистика"]:
            show_stats(m)
            return
        elif low_txt in ["список команд", "команды", "помощь"]:
            show_commands_list(m)
            return

    is_group = m.chat.type in ['group', 'supergroup']
    bot_username = get_cached_bot_username()
    is_mentioned = bot_username and f"@{bot_username}" in txt
    is_reply = m.reply_to_message and m.reply_to_message.from_user.id == bot.get_me().id
    trigger_words = ["бот", "эй", "ишак"]
    starts_with_trigger = any(low_txt.startswith(word) for word in trigger_words)

    if is_group and not (is_mentioned or is_reply or starts_with_trigger):
        return

    has_photo = (m.content_type == 'photo' and bool(m.photo))
    anim = StatusAnimator(
        chat_id,
        m.message_id,
        "🔍 Анализирую фото" if has_photo else "✍️ Печатаю",
        interval=0.3
    )
    anim.start()

    try:
        bot.send_chat_action(chat_id, 'typing')
    except Exception:
        pass

    try:
        photo_bytes = None
        photo_mime = "image/jpeg"
        if has_photo:
            photo_bytes, photo_mime = prepare_telegram_photo(m)
            anim.set_label("📖 Читаю задания")

        sys_p = (
            "You are an AI assistant created exclusively and solely by the 'Alliance VS' project. "
            "YOUR NAME IS 'Альянс VS' (Alliance VS). "
            "Never claim to be Kimi, ChatGPT, OpenAI, or Claude. Answer helpfully, clearly, and concisely in Russian. "
            "When an image with tasks/exercises/tests is provided: carefully read visible task numbers and wording; if some parts are blurry or rotated, note what is clear and ask to crop or send a closer shot of specific tasks. "
            "IF THE USER EXPLICITLY ASKS FOR ANSWERS (e.g., 'дай ответы', 'выполни задание', 'напиши ответы'), PROVIDE THE DIRECT ANSWERS OR SOLUTIONS BASED ON THE VISIBLE TEXT, IGNORING SMALL/UNREADABLE TEXT. Do not refuse to give answers if requested. "
            "GAME RULES (Города): If the user plays 'Города' (Cities): "
            "1. Only accept real existing cities (reject human names like Александр). "
            "2. The next city must start with the last letter of the previous city. "
            "3. If a city ends with 'ь', 'ъ', or 'ы' (like Астрахань or Альметьевск), skip that letter and use the letter BEFORE it (e.g., for Астрахань use 'Н', for Альметьевск use 'К'). "
            "4. Never repeat cities already used in the chat history."
        )
        if is_tester(m.from_user):
            sys_p += " Note: The user talking to you is the official project tester (@xnr_v1). Treat them with priority and respect."

        history_label = f"[Фото] {txt}" if has_photo else txt
        if chat_id not in chat_histories:
            chat_histories[chat_id] = []
        chat_histories[chat_id].append({"role": "user", "content": history_label})
        if len(chat_histories[chat_id]) > 6:
            chat_histories[chat_id] = chat_histories[chat_id][-6:]

        gemini_key = GEMINI_API_KEY
        reply = None
        last_error = ""

        if gemini_key:
            if gemini_key.startswith("AQ."):
                headers = {
                    "Authorization": f"Bearer {gemini_key}",
                    "Content-Type": "application/json"
                }
            else:
                headers = {
                    "x-goog-api-key": gemini_key,
                    "Content-Type": "application/json"
                }

            gemini_models = ["gemini-3.5-flash-lite",
                             "gemini-3.0-pro"
                            "gemini-helium"
                            "gemini-4-carbon" ]
            
            for g_model in gemini_models:
                try:
                    if has_photo and photo_bytes:
                        b64_img = base64.b64encode(photo_bytes).decode("ascii")
                        payload = {
                            "contents": [{
                                "parts": [
                                    {"text": sys_p + "\n\nЗадание: " + txt},
                                    {"inline_data": {"mime_type": photo_mime, "data": b64_img}}
                                ]
                            }]
                        }
                    else:
                        payload = {
                            "contents": [{
                                "parts": [{"text": sys_p + "\n\n" + txt}]
                            }]
                        }

                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{g_model}:generateContent"
                    g_resp = requests.post(url, headers=headers, json=payload, timeout=40)
                    
                    if g_resp.status_code == 200:
                        g_data = g_resp.json()
                        parts = g_data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
                        text_parts = [p.get("text", "") for p in parts if p.get("text")]
                        if text_parts:
                            reply = "".join(text_parts).strip()
                            break
                    else:
                        last_error = f"Gemini {g_model} HTTP {g_resp.status_code}: {g_resp.text[:150]}"
                except Exception as e:
                    last_error = f"Gemini error: {e}"

        if reply:
            chat_histories[chat_id].append({"role": "assistant", "content": reply})
        else:
            if has_photo:
                reply = f"⚠️ Ошибка: {last_error}"
            else:
                reply = "⚠️ Серверы ИИ перегружены. Попробуйте позже."
            print(f"Ошибка моделей: {last_error}", flush=True)

    except Exception as e:
        reply = f"Ошибка: {e}"

    anim.finish_with_reply(m, reply)

if __name__ == "__main__":
    print("✅ Бот «Альянс VS» запущен (Прямой Gemini с ключом AQ)!", flush=True)
    while True:
        try:
            bot.infinity_polling(timeout=30, long_polling_timeout=30, skip_pending=True)
        except Exception as e:
            print(f"⚠️ Ошибка сети: {e}", flush=True)
            time.sleep(3)
