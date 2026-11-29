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
    "?search%5Bfilter_float_price:to%5D=15000&search%5Border%5D=created_at:desc"
)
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


def load_seen_ads():
    if os.path.exists(DB_FILE):
        with open(DB_FILE, "r", encoding="utf-8") as f:
            try:
                return set(json.load(f))
            except json.JSONDecodeError:
                return set()
    return set()


def save_seen_ads(seen_set):
    with open(DB_FILE, "w", encoding="utf-8") as f:
        json.dump(list(seen_set), f, ensure_ascii=False, indent=2)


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
    """Збирає фото, повний опис, характеристики OLX, доставку та дату зі сторінки оголошення."""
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

        # Заголовок
        h_tag = soup.find("h4", {"data-cy": "ad_title"}) or soup.find("h1")
        if h_tag and h_tag.get_text(strip=True):
            details["title"] = h_tag.get_text(strip=True)

        # Повний опис
        desc_div = soup.find("div", {"data-cy": "ad_description"})
        if desc_div:
            raw_desc = desc_div.get_text("\n", strip=True)
            raw_desc = re.sub(r"^Опис\s*\n?", "", raw_desc, flags=re.IGNORECASE)
            details["description"] = raw_desc.strip()

        # Дата публікації
        posted_span = soup.find("span", {"data-cy": "ad-posted-at"})
        if posted_span:
            details["location_date"] = posted_span.get_text(strip=True)

        # OLX Доставка
        page_text_lower = soup.get_text(" ", strip=True).lower()
        if "olx доставка" in page_text_lower or "купити з доставкою" in page_text_lower:
            details["olx_delivery"] = True

        # Усі параметри зі сторінки оголошення (Діагональ, ОЗП, Стан, Марка тощо)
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

        # Фотографії з галереї (до 10 штук)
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


def analyze_with_gemini(details):
    """Аналізує фото + текст + параметри OLX та виявляє підводні камені."""
    if not GEMINI_API_KEY:
        return {
            "clean_title": details["title"],
            "specs": ["Не додано GEMINI_API_KEY для ШІ-аналізу"],
            "condition": "Перегляньте опис продавця.",
            "pitfalls": "ШІ-перевірка вимкнена."
        }

    params_text = "\n".join(details["params_raw"]) if details["params_raw"] else "Немає"

    prompt = (
        "Ти досвідчений перекуп та інженер з ремонту ноутбуків. Уважно вивчи ВСІ надані фотографії, заголовок, параметри OLX та опис продавця.\n"
        "Поверни відповідь СТРОГО у форматі валідного JSON без markdown-обгорток:\n"
        "{\n"
        '  "clean_title": "Точна назва моделі ноутбука (наприклад: Xiaomi RedmiBook Pro 14s)",\n'
        '  "specs": ["пункт 1", "пункт 2", ...],\n'
        '  "condition": "1-2 коротких речення про реальний косметичний та технічний стан",\n'
        '  "pitfalls": "1-2 коротких речення про можливі підводні камені, розбіжності між фото й описом, вартість/складність ремонту чи ризики покупки"\n'
        "}\n\n"
        "Інструкції:\n"
        "1. specs: витягни максимум реальних характеристик із фото (скріншоти Windows 'Про систему', наклейки знизу корпуса/на коробці, клавіатура), параметрів OLX та тексту. Приклади пунктів: '2021 рік', 'AMD Ryzen 5 5500U', '16 ГБ оперативної памʼяті', '512 ГБ SSD', 'Екран 14″', 'Сканер відбитка пальця', 'Акумулятор: 3–4 години'. До 6 коротких пунктів без води.\n"
        "2. condition: чесно опиши стан (косметика, бита матриця, засвіти, сколи, відсутність зарядки чи коробки).\n"
        "3. pitfalls: обов'язково порівняй фото з текстом! Наприклад: чи співпадає модель/процесор на коробці з тим, що в Windows; чи є сліди удару на корпусі біля розбитого екрана; чи не залочена BIOS/Windows; чи дорого коштує заміна матриці (напр. 2.5K матриця на RedmiBook Pro дорога); чи китайська розкладка клавіатури без гравіювання. Якщо все чисто — вкажи на що звернути увагу при перевірці на пошті.\n\n"
        f"Заголовок: {details['title']}\n"
        f"Ціна: {details['price']}\n"
        f"Параметри OLX:\n{params_text}\n\n"
        f"Опис продавця:\n{details['description'][:2500]}"
    )

    parts = [{"text": prompt}]

    # Передаємо до 5 фотографій, щоб ШІ бачив і екран, і наклейки, і коробку, і корпус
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

    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={GEMINI_API_KEY}"
    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {"temperature": 0.2}
    }

    try:
        resp = requests.post(url, json=payload, timeout=30)
        if resp.status_code == 200:
            data = resp.json()
            raw_text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
            raw_text = re.sub(r"^```json\s*|\s*```$", "", raw_text, flags=re.MULTILINE).strip()
            parsed = json.loads(raw_text)
            if isinstance(parsed, dict) and "specs" in parsed:
                return parsed
        else:
            print(f"Помилка Gemini API ({resp.status_code}): {resp.text[:200]}")
    except Exception as e:
        print(f"Помилка розбору відповіді Gemini: {e}")

    return {
        "clean_title": details["title"],
        "specs": ["Характеристики вказані в описі нижче"],
        "condition": "Деталі стану дивіться в описі продавця.",
        "pitfalls": "Перевірте характеристики та стан матриці на фото перед замовленням."
    }


def build_telegram_caption(item, details, ai_data):
    model_title = html.escape(str(ai_data.get("clean_title") or details["title"]))
    price = html.escape(details["price"])
    link = html.escape(item["link"], quote=True)

    specs_list = ai_data.get("specs", [])[:6]
    specs_lines = "\n".join(f"• {html.escape(str(s))}" for s in specs_list)

    condition_text = html.escape(str(ai_data.get("condition", "Не вказано")))
    pitfalls_text = html.escape(str(ai_data.get("pitfalls", "Уточнюйте деталі у продавця.")))

    delivery_line = "📦 OLX Доставка доступна" if details["olx_delivery"] else "📦 OLX Доставка не вказана"
    date_str = html.escape(details["location_date"])

    tags = details["tags"][:2] if details["tags"] else ["Xiaomi"]
    if not any("xiaomi" in t.lower() for t in tags):
        tags.insert(0, "Xiaomi")
    tags_line = " · ".join(html.escape(t) for t in tags[:2])

    raw_seller_desc = details["description"] or "Опис відсутній."

    header_block = (
        f"💻ЗНАЙДЕНО НОУТБУК💻\n"
        f"<b>{model_title}</b>\n"
        f"💰 {price}\n"
        f"📋 Характеристики\n"
        f"{specs_lines}\n"
        f"⚠️ Стан\n"
        f"{condition_text}\n"
        f"🕵️ Підводні камені\n"
        f"{pitfalls_text}\n"
        f"{delivery_line}\n"
        f"📅 Оголошення: {date_str}\n"
        f"🏷️ {tags_line}\n"
        f"🔗 <a href='{link}'>Переглянути оголошення на OLX</a>\n"
        f"😶‍🌫️ Переглянути опис продавця\n"
    )

    # Ліміт підпису до медіагрупи в Telegram — 1024 символи
    max_desc_len = max(50, 990 - len(header_block))
    escaped_desc = html.escape(raw_seller_desc[:max_desc_len])
    if len(raw_seller_desc) > max_desc_len:
        escaped_desc += "..."

    return f"{header_block}<tg-spoiler>{escaped_desc}</tg-spoiler>"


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

    for card in cards:
        a_tag = card.find("a", href=True)
        if not a_tag:
            continue
        link = a_tag["href"]
        if not link.startswith("http"):
            link = "https://www.olx.ua" + link
        if ".html" in link:
            link = link.split(".html")[0] + ".html"

        title_tag = card.find("h6") or card.find("h4")
        title = title_tag.get_text(strip=True) if title_tag else "Без назви"

        price_tag = card.find("p", {"data-testid": "ad-price"})
        price = price_tag.get_text(strip=True) if price_tag else "Ціна не вказана"
        price_num = parse_price_value(price)

        if price_num is not None and price_num > MAX_PRICE:
            continue

        loc_tag = card.find("p", {"data-testid": "location-date"})
        location_date = loc_tag.get_text(strip=True) if loc_tag else ""

        if is_trash(title):
            continue

        if not any(k in title.lower() for k in ["redmi", "редми", "редмі"]):
            continue

        found_items.append({
            "title": title,
            "price": price,
            "location": location_date,
            "link": link
        })

    return found_items, session


def main():
    seen_ads = load_seen_ads()
    first_run = len(seen_ads) == 0
    items, session = parse_olx()
    new_count = 0

    for item in reversed(items):
        if item["link"] not in seen_ads:
            seen_ads.add(item["link"])
            new_count += 1
            if not first_run or new_count <= 3:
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
    print(f"Готово. Нових оголошень: {new_count}")


if __name__ == "__main__":
    main()
        
