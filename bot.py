import json
import os
import re
import time
import requests
from bs4 import BeautifulSoup

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
CHAT_ID = os.environ.get("CHAT_ID", "")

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
    "Connection": "keep-alive"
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


def send_telegram_message(text):
    if not BOT_TOKEN or not CHAT_ID:
        print("Не заданы BOT_TOKEN или CHAT_ID")
        return
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False
    }
    resp = requests.post(url, data=payload, timeout=10)
    if resp.status_code != 200:
        print(f"Ошибка Telegram API: {resp.text}")


def is_trash(title):
    title_lower = title.lower()
    return any(word in title_lower for word in STOP_WORDS)


def parse_price_value(price_text):
    digits = re.sub(r"[^\d]", "", price_text or "")
    return int(digits) if digits else None


def parse_olx():
    session = requests.Session()
    response = session.get(OLX_URL, headers=HEADERS, timeout=15, allow_redirects=True)
    if response.status_code != 200:
        print(f"Ошибка OLX: статус {response.status_code} (URL: {response.url})")
        return []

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

    return found_items


def main():
    seen_ads = load_seen_ads()
    first_run = len(seen_ads) == 0
    items = parse_olx()
    new_count = 0

    for item in reversed(items):
        if item["link"] not in seen_ads:
            seen_ads.add(item["link"])
            new_count += 1
            if not first_run or new_count <= 5:
                msg = (
                    f"💻 <b>Новий RedmiBook на OLX!</b>\n\n"
                    f"📌 <b>{item['title']}</b>\n"
                    f"💰 Ціна: <b>{item['price']}</b>\n"
                    f"📍 {item['location']}\n\n"
                    f"🔗 <a href='{item['link']}'>Відкрити оголошення</a>"
                )
                send_telegram_message(msg)
                time.sleep(1)

    if new_count > 0 or not os.path.exists(DB_FILE):
        save_seen_ads(seen_ads)
    print(f"Готово. Новых объявлений: {new_count}")


if __name__ == "__main__":
    main()
    
