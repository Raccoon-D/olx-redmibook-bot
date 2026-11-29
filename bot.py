import base64
import html
import json
import os
import re
import time
import requests
from bs4 import BeautifulSoup

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

OLX_URL = (
    "https://www.olx.ua/uk/elektronika/noutbuki-i-aksesuary/noutbuki/q-redmibook/"
    "?search%5Bfilter_float_price:from%5D=0&search%5Bfilter_float_price:to%5D=15000"
    "&search%5Border%5D=created_at:desc"
)
MIN_PRICE = 0
MAX_PRICE = 15000
DB_FILE = "seen_ads.json"

STOP_WORDS = [
    "чохол", "чехол", "сумка", "рюкзак", "накладка", "кейс",
    "зарядка", "зарядне", "зарядное", "блок живлення", "блок питания", "адаптер", "кабель",
    "клавіатура", "клавиатура", "тачпад", "шлейф", "петлі", "петли", "корпус", "кришка",
    "матриця", "матрица", "екран", "экран", "дисплей", "батарея", "аккумулятор", "акумулятор",
    "кулер", "вентилятор", "материнська", "материнская", "плата", "на запчастини", "на запчасти",
    "розбірка", "разборка", "не робочий", "нерабочий", "під ремонт", "под ремонт", "наклейка", "плівка"
]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
    "Referer": "https://www.olx.ua/uk/",
}

_RESOLVED_GEMINI_MODEL = None


def normalize_ad_key(url):
    """Повертає стабільний ключ оголошення (ID наприкінці або чистий URL без параметрів), щоб уникнути дублів."""
    if not url:
        return ""
    clean_url = url.split("?")[0].split("#")[0].strip()
    if ".html" in clean_url:
        clean_url = clean_url.split(".html")[0] + ".html"
    clean_url = re.sub(r"^https?://(m\.)?olx\.ua", "https://www.olx.ua", clean_url, flags=re.IGNORECASE)
    match = re.search(r"-(ID[A-Za-z0-9]+)\.html$", clean_url)
    if match:
        return match.group(1)
    return clean_url


def load_seen_ads():
    if os.path.exists(DB_FILE):
        with open(DB_FILE, "r", encoding="utf-8") as f:
            try:
                data = json.load(f)
                if isinstance(data, list):
                    normalized = [normalize_ad_key(x) for x in data if x]
                    return list(dict.fromkeys(normalized))
            except json.JSONDecodeError:
                return []
    return []


def save_seen_ads(seen_list):
    unique_list = list(dict.fromkeys(x for x in seen_list if x))
    with open(DB_FILE, "w", encoding="utf-8") as f:
        json.dump(unique_list, f, ensure_ascii=False, indent=2)


def is_trash(title):
    title_lower = title.lower()
    return any(word in title_lower for word in STOP_WORDS)


def parse_price_value(price_text):
    digits = re.sub(r"[^\d]", "", price_text or "")
    return int(digits) if digits else None


def clean_photo_url(url):
    if not url:
        return None
    if url.startswith("//"):
        url = "https:" + url
    url = re.sub(r";s=\d+x\d+", ";s=1000x700", url)
    return url


def fetch_ad_details(session, url, fallback_title, fallback_price, fallback_loc):
    details = {
        "title": fallback_title,
        "price": fallback_price,
        "location_date": fallback_loc,
        "description": "",
        "photos": [],
        "olx_delivery": False,
        "params_raw": [],
        "tags": []
    }
    try:
        resp = session.get(url, headers=HEADERS, timeout=15)
        if resp.status_code != 200:
            return details

        soup = BeautifulSoup(resp.text, "html.parser")

        h_tag = soup.find("h4", {"data-cy": "ad_title"}) or soup.find("h1")
        if h_tag and h_tag.get_text(strip=True):
            details["title"] = h_tag.get_text(strip=True)

        desc_div = soup.find("div", {"data-cy": "ad_description"})
        if desc_div:
            raw_desc = desc_div.get_text("\n", strip=True)
            raw_desc = re.sub(r"^Опис\s*\n?", "", raw_desc, flags=re.IGNORECASE)
            details["description"] = raw_desc.strip()

        posted_span = soup.find("span", {"data-cy": "ad-posted-at"})
        if posted_span:
            details["location_date"] = posted_span.get_text(strip=True)

        page_text_lower = soup.get_text(" ", strip=True).lower()
        if "olx доставка" in page_text_lower or "купити з доставкою" in page_text_lower:
            details["olx_delivery"] = True

        for ul in soup.find_all("ul"):
            for li in ul.find_all("li"):
                txt = li.get_text(" ", strip=True)
                if ":" in txt and len(txt) < 80:
                    details["params_raw"].append(txt)
                    key, val = txt.split(":", 1)
                    key_l = key.strip().lower()
                    val_s = val.strip()
                    if any(k in key_l for k in ["марка", "бренд", "стан"]):
                        if val_s and val_s not in details["tags"]:
                            details["tags"].append(val_s)

        seen_photos = set()
        for img in soup.find_all("img"):
            src = img.get("src") or img.get("data-src") or ""
            if "apollo.olxcdn.com" in src or "ireland.apollo.olxcdn.com" in src:
                full_src = clean_photo_url(src)
                if full_src and full_src not in seen_photos:
                    seen_photos.add(full_src)
                    details["photos"].append(full_src)
                if len(details["photos"]) >= 10:
                    break

    except Exception as e:
        print(f"Помилка завантаження деталей {url}: {e}")

    return details


def extract_basic_specs_fallback(details):
    full_text = f"{details['title']}\n{details['description']}\n" + "\n".join(details["params_raw"])
    specs = []

    cpu_match = re.search(
        r"(ryzen\s*[3579]\s*\d{4}[a-z]*|core\s*i[3579][-\s]*\d{4,5}[a-z]*|intel\s*i[3579][-\s]*\d{4,5}[a-z]*)",
        full_text,
        re.IGNORECASE
    )
    if cpu_match:
        specs.append(f"Процесор: {cpu_match.group(1).strip()}")

    ram_match = re.search(r"(\b(?:4|8|12|16|24|32)\s*(?:gb|гб)\b)", full_text, re.IGNORECASE)
    if ram_match:
        specs.append(f"ОЗП: {ram_match.group(1).upper()}")

    ssd_match = re.search(r"(\b(?:128|256|500|512|1000|1024)\s*(?:gb|гб)\b|\b1\s*(?:tb|тб)\b)", full_text, re.IGNORECASE)
    if ssd_match:
        specs.append(f"Накопичувач: {ssd_match.group(1).upper()}")

    diag_match = re.search(r"(\b1[3456](?:\.\d)?\s*(?:дюйм|\"|″|''))", full_text, re.IGNORECASE)
    if diag_match:
        specs.append(f"Екран: {diag_match.group(1).strip()}")

    return specs


def resolve_gemini_model():
    global _RESOLVED_GEMINI_MODEL
    if _RESOLVED_GEMINI_MODEL:
        return _RESOLVED_GEMINI_MODEL

    candidates = []
    try:
        resp = requests.get(
            f"https://generativelanguage.googleapis.com/v1beta/models?key={GEMINI_API_KEY}",
            timeout=15
        )
        if resp.status_code == 200:
            models = resp.json().get("models", [])
            supported = []
            for m in models:
                methods = m.get("supportedGenerationMethods", [])
                name = m.get("name", "")
                if "generateContent" in methods and name.startswith("models/"):
                    short_name = name.split("/", 1)[1]
                    if "gemini" in short_name and "embedding" not in short_name:
                        supported.append(short_name)

            preferred = [n for n in supported if "flash" in n and "lite" not in n]
            lite = [n for n in supported if "flash-lite" in n]
            others = [n for n in supported if n not in preferred and n not in lite]
            candidates = preferred + lite + others
            if candidates:
                print(f"Доступні моделі Gemini: {', '.join(candidates[:5])}")
    except Exception as e:
        print(f"Не вдалося отримати список моделей Gemini: {e}")

    if not candidates:
        candidates = ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-1.5-flash"]

    _RESOLVED_GEMINI_MODEL = candidates[0]
    return _RESOLVED_GEMINI_MODEL


def analyze_with_gemini(details):
    if not GEMINI_API_KEY:
        return {
            "clean_title": details["title"],
            "specs": extract_basic_specs_fallback(details),
            "condition": "",
            "pitfalls": ""
        }

    params_text = "\n".join(details["params_raw"]) if details["params_raw"] else "Немає"

    prompt = (
        "Ти суворий інженер з ремонту та перекупу ноутбуків. Проаналізуй фото, заголовок, параметри OLX та опис продавця.\n"
        "Поверни відповідь СТРОГО у форматі валідного JSON без markdown-обгорток:\n"
        "{\n"
        '  "clean_title": "Точна модель ноутбука",\n'
        '  "specs": ["реальний факт 1", "реальний факт 2"],\n'
        '  "condition": "реальний стан з фото/тексту або порожній рядок",\n'
        '  "pitfalls": "ТІЛЬКИ реальні підозрілі знахідки або порожній рядок"\n'
        "}\n\n"
        "СУВОРІ ПРАВИЛА:\n"
        "1. specs: ТІЛЬКИ конкретні характеристики з фото (вікно Windows 'Про систему', наклейки, клавіатура) або тексту (рік, CPU, RAM, SSD, GPU, екран, батарея). Якщо реальних цифр немає — поверни []. Без фраз типу 'Характеристики вказані в описі'.\n"
        "2. condition: 1-2 коротких речення ТІЛЬКИ якщо продавець вказав дефекти/стан або дефект видно на фото. Інакше \"\".\n"
        "3. pitfalls: ТІЛЬКИ якщо реально помітив щось важливе або підозріле (розбіжність заліза на фото/коробці й у системі, бита матриця/збитий кут/петлі, китайська розкладка, пароль BIOS, відсутність SSD/зарядки, підозріло низька ціна). Якщо нічого підозрілого немає — ОБОВ'ЯЗКОВО \"\". Без банальних порад.\n\n"
        f"Заголовок: {details['title']}\n"
        f"Ціна: {details['price']}\n"
        f"Параметри OLX:\n{params_text}\n\n"
        f"Опис продавця:\n{details['description'][:2500]}"
    )

    parts = [{"text": prompt}]

    for photo_url in details["photos"][:5]:
        try:
            img_resp = requests.get(photo_url, timeout=8)
            if img_resp.status_code == 200 and len(img_resp.content) < 4_000_000:
                b64_data = base64.b64encode(img_resp.content).decode("utf-8")
                parts.append({
                    "inline_data": {
                        "mime_type": "image/jpeg",
                        "data": b64_data
                    }
                })
        except Exception:
            pass

    model_name = resolve_gemini_model()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={GEMINI_API_KEY}"
    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {"temperature": 0.15}
    }

    try:
        resp = requests.post(url, json=payload, timeout=30)
        if resp.status_code == 200:
            data = resp.json()
            raw_text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
            raw_text = re.sub(r"^```json\s*|\s*```$", "", raw_text, flags=re.MULTILINE).strip()
            parsed = json.loads(raw_text)
            if isinstance(parsed, dict):
                return parsed
        else:
            print(f"Помилка Gemini API ({resp.status_code}) для {model_name}: {resp.text[:300]}")
    except Exception as e:
        print(f"Помилка розбору відповіді Gemini: {e}")

    return {
        "clean_title": details["title"],
        "specs": extract_basic_specs_fallback(details),
        "condition": "",
        "pitfalls": ""
    }


def build_telegram_caption(item, details, ai_data):
    model_title = html.escape(str(ai_data.get("clean_title") or details["title"]).strip())
    price = html.escape(details["price"])
    link = html.escape(item["link"], quote=True)

    lines = [
        "💻ЗНАЙДЕНО НОУТБУК💻",
        f"<b>{model_title}</b>",
        f"💰 {price}"
    ]

    raw_specs = [str(s).strip() for s in ai_data.get("specs", []) if str(s).strip()]
    bad_phrases = ("вказані в описі", "дивіться в описі", "не вказано", "немає даних")
    clean_specs = [s for s in raw_specs if not any(bp in s.lower() for bp in bad_phrases)][:6]

    if clean_specs:
        lines.append("📋 Характеристики")
        for s in clean_specs:
            lines.append(f"• {html.escape(s)}")

    condition_raw = str(ai_data.get("condition", "")).strip()
    if condition_raw and not any(bp in condition_raw.lower() for bp in bad_phrases):
        lines.append("⚠️ Стан")
        lines.append(html.escape(condition_raw))

    pitfalls_raw = str(ai_data.get("pitfalls", "")).strip()
    banal_phrases = ("перевірте перед", "уточніть у продавця", "перевірте характеристики", "не виявлено")
    if pitfalls_raw and not any(bp in pitfalls_raw.lower() for bp in banal_phrases):
        lines.append("🕵️ Підводні камені")
        lines.append(html.escape(pitfalls_raw))

    delivery_line = "📦 OLX Доставка доступна" if details["olx_delivery"] else "📦 OLX Доставка не вказана"
    lines.append(delivery_line)

    if details["location_date"]:
        lines.append(f"📅 Оголошення: {html.escape(details['location_date'])}")

    tags = details["tags"][:2] if details["tags"] else ["Xiaomi"]
    if not any("xiaomi" in t.lower() for t in tags):
        tags.insert(0, "Xiaomi")
    tags_line = " · ".join(html.escape(t) for t in tags[:2])
    lines.append(f"🏷️ {tags_line}")

    lines.append(f"🔗 <a href='{link}'>Переглянути оголошення на OLX</a>")

    raw_seller_desc = details["description"].strip()
    if raw_seller_desc:
        lines.append("😶‍🌫️ Переглянути опис продавця")
        header_block = "\n".join(lines) + "\n"
        max_desc_len = max(50, 990 - len(header_block))
        escaped_desc = html.escape(raw_seller_desc[:max_desc_len])
        if len(raw_seller_desc) > max_desc_len:
            escaped_desc += "..."
        return f"{header_block}<tg-spoiler>{escaped_desc}</tg-spoiler>"

    return "\n".join(lines)


def send_telegram_post(caption, photos):
    if not BOT_TOKEN or not CHAT_ID:
        print("Не задані BOT_TOKEN або CHAT_ID")
        return

    if photos:
        url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMediaGroup"
        media = []
        for idx, photo_url in enumerate(photos[:10]):
            entry = {
                "type": "photo",
                "media": photo_url
            }
            if idx == 0:
                entry["caption"] = caption
                entry["parse_mode"] = "HTML"
            media.append(entry)

        resp = requests.post(url, json={"chat_id": CHAT_ID, "media": media}, timeout=25)
        if resp.status_code == 200:
            return
        print(f"Помилка sendMediaGroup ({resp.text}), пробую одне фото...")

        url_photo = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"
        resp_p = requests.post(
            url_photo,
            data={"chat_id": CHAT_ID, "photo": photos[0], "caption": caption, "parse_mode": "HTML"},
            timeout=15
        )
        if resp_p.status_code == 200:
            return

    url_msg = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    resp_m = requests.post(
        url_msg,
        data={"chat_id": CHAT_ID, "text": caption, "parse_mode": "HTML", "disable_web_page_preview": True},
        timeout=15
    )
    if resp_m.status_code != 200:
        print(f"Помилка Telegram API: {resp_m.text}")


def parse_olx():
    session = requests.Session()
    response = session.get(OLX_URL, headers=HEADERS, timeout=15, allow_redirects=True)
    if response.status_code != 200:
        print(f"Помилка OLX: статус {response.status_code}")
        return [], session

    soup = BeautifulSoup(response.text, "html.parser")
    cards = soup.find_all("div", {"data-cy": "l-card"})
    found_items = []
    seen_in_page = set()

    for card in cards:
        a_tag = card.find("a", href=True)
        if not a_tag:
            continue
        link = a_tag["href"]
        if not link.startswith("http"):
            link = "https://www.olx.ua" + link
        if ".html" in link:
            link = link.split(".html")[0] + ".html"

        ad_key = normalize_ad_key(link)
        if not ad_key or ad_key in seen_in_page:
            continue
        seen_in_page.add(ad_key)

        title_tag = card.find("h6") or card.find("h4")
        title = title_tag.get_text(strip=True) if title_tag else "Без назви"

        price_tag = card.find("p", {"data-testid": "ad-price"})
        price = price_tag.get_text(strip=True) if price_tag else "Ціна не вказана"
        price_num = parse_price_value(price)

        if price_num is not None and (price_num < MIN_PRICE or price_num > MAX_PRICE):
            continue

        loc_tag = card.find("p", {"data-testid": "location-date"})
        location_date = loc_tag.get_text(strip=True) if loc_tag else ""

        if is_trash(title):
            continue

        if not any(k in title.lower() for k in ["redmi", "редми", "редмі"]):
            continue

        found_items.append({
            "key": ad_key,
            "title": title,
            "price": price,
            "location": location_date,
            "link": link
        })

    return found_items, session


def main():
    seen_ads = load_seen_ads()
    seen_set = set(seen_ads)
    items, session = parse_olx()
    new_count = 0

    for item in reversed(items):
        ad_key = item["key"]
        if ad_key and ad_key not in seen_set:
            seen_set.add(ad_key)
            seen_ads.append(ad_key)
            new_count += 1
            details = fetch_ad_details(
                session,
                item["link"],
                item["title"],
                item["price"],
                item["location"]
            )
            ai_data = analyze_with_gemini(details)
            caption = build_telegram_caption(item, details, ai_data)
            send_telegram_post(caption, details["photos"])
            time.sleep(2)

    if new_count > 0 or not os.path.exists(DB_FILE):
        save_seen_ads(seen_ads)
    print(f"Готово. Нових оголошень надіслано: {new_count}")


if __name__ == "__main__":
    main()
                      
