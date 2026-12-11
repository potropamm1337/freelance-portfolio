"""
Парсер каталогу книг books.toscrape.com → Excel + CSV.

books.toscrape.com — навчальний сайт, створений спеціально для тренування парсингу.

Що вміє:
  * обходить усі сторінки каталогу (пагінація);
  * за прапорцем --details заходить у картку кожної книги (паралельно, у кілька потоків)
    і бере категорію, точний залишок на складі, UPC та опис;
  * повтор запитів при помилках мережі, ввічлива пауза між запитами;
  * зберігає красиву таблицю Excel (фільтри, закріплена шапка, умовне форматування)
    і CSV для імпорту в будь-яку систему.

Запуск:
  pip install -r requirements.txt
  python parser.py                 # тільки список (швидко)
  python parser.py --details       # з даними з карток товарів
  python parser.py --pages 5 --out books.xlsx
"""
from __future__ import annotations

import argparse
import csv
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, asdict, field
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from openpyxl import Workbook
from openpyxl.formatting.rule import ColorScaleRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

BASE = "https://books.toscrape.com/"
RATINGS = {"One": 1, "Two": 2, "Three": 3, "Four": 4, "Five": 5}

log = logging.getLogger("parser")


@dataclass
class Book:
    title: str
    price_gbp: float
    rating: int
    in_stock: bool
    url: str
    category: str = ""
    stock_qty: int | None = None
    upc: str = ""
    description: str = field(default="", repr=False)


class Client:
    """HTTP-клієнт з повторами та паузою між запитами."""

    def __init__(self, delay: float = 0.2, retries: int = 3, timeout: int = 20):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = "Mozilla/5.0 (portfolio-parser-demo)"
        self.delay, self.retries, self.timeout = delay, retries, timeout

    def soup(self, url: str) -> BeautifulSoup:
        for attempt in range(1, self.retries + 1):
            try:
                r = self.s.get(url, timeout=self.timeout)
                r.raise_for_status()
                r.encoding = "utf-8"
                time.sleep(self.delay)
                return BeautifulSoup(r.text, "html.parser")
            except requests.RequestException as e:
                log.warning("Спроба %s/%s не вдалася для %s: %s", attempt, self.retries, url, e)
                time.sleep(attempt * 1.5)
        raise RuntimeError(f"Не вдалося завантажити {url}")


def parse_list(client: Client, max_pages: int | None) -> list[Book]:
    books: list[Book] = []
    url = urljoin(BASE, "catalogue/page-1.html")
    page = 0
    while url and (max_pages is None or page < max_pages):
        page += 1
        s = client.soup(url)
        for card in s.select("article.product_pod"):
            a = card.select_one("h3 a")
            price = float(re.sub(r"[^\d.]", "", card.select_one(".price_color").text))
            rating_cls = card.select_one(".star-rating")["class"][1]
            books.append(Book(
                title=a["title"].strip(),
                price_gbp=price,
                rating=RATINGS.get(rating_cls, 0),
                in_stock="In stock" in card.select_one(".availability").text,
                url=urljoin(url, a["href"]),
            ))
        nxt = s.select_one("li.next a")
        url = urljoin(url, nxt["href"]) if nxt else None
        log.info("Сторінка %s: усього %s книг", page, len(books))
    return books


def enrich(client: Client, book: Book) -> Book:
    s = client.soup(book.url)
    crumbs = s.select("ul.breadcrumb li a")
    book.category = crumbs[-1].text.strip() if len(crumbs) >= 3 else ""
    table = {th.text.strip(): td.text.strip() for th, td in zip(s.select("table th"), s.select("table td"))}
    book.upc = table.get("UPC", "")
    m = re.search(r"\((\d+) available\)", table.get("Availability", ""))
    book.stock_qty = int(m.group(1)) if m else 0
    desc = s.select_one("#product_description ~ p")
    book.description = desc.text.strip() if desc else ""
    return book


def save_csv(books: list[Book], path: str) -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(asdict(books[0]).keys()), delimiter=";")
        w.writeheader()
        for b in books:
            w.writerow(asdict(b))


def save_xlsx(books: list[Book], path: str, details: bool) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Книги"
    cols = [("Назва", 52), ("Ціна, £", 10), ("Рейтинг", 10), ("В наявності", 13)]
    if details:
        cols += [("Категорія", 20), ("Залишок, шт", 13), ("UPC", 20)]
    cols += [("Посилання", 60)]
    ws.append([c[0] for c in cols])

    for b in books:
        row = [b.title, b.price_gbp, b.rating, "так" if b.in_stock else "ні"]
        if details:
            row += [b.category, b.stock_qty, b.upc]
        row += [b.url]
        ws.append(row)

    head_fill = PatternFill("solid", fgColor="1F2A2E")
    for i, (_, width) in enumerate(cols, start=1):
        c = ws.cell(row=1, column=i)
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = head_fill
        c.alignment = Alignment(vertical="center")
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.row_dimensions[1].height = 24
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    last = ws.max_row
    for r in range(2, last + 1):
        ws.cell(row=r, column=2).number_format = "£#,##0.00"
        link = ws.cell(row=r, column=len(cols))
        link.hyperlink = link.value
        link.font = Font(color="1A5FB4", underline="single")
    ws.conditional_formatting.add(
        f"C2:C{last}",
        ColorScaleRule(start_type="num", start_value=1, start_color="F8D7DA",
                       mid_type="num", mid_value=3, mid_color="FFF3CD",
                       end_type="num", end_value=5, end_color="D4EDDA"),
    )

    # Зведення
    st = wb.create_sheet("Зведення")
    st.append(["Показник", "Значення"])
    prices = [b.price_gbp for b in books]
    st.append(["Усього книг", len(books)])
    st.append(["Середня ціна, £", round(sum(prices) / len(prices), 2)])
    st.append(["Мінімальна ціна, £", min(prices)])
    st.append(["Максимальна ціна, £", max(prices)])
    for stars in range(5, 0, -1):
        st.append([f"Рейтинг {stars}★", sum(1 for b in books if b.rating == stars)])
    if details:
        cats: dict[str, int] = {}
        for b in books:
            cats[b.category] = cats.get(b.category, 0) + 1
        st.append([])
        st.append(["Топ-10 категорій", "Книг"])
        for name, n in sorted(cats.items(), key=lambda x: -x[1])[:10]:
            st.append([name, n])
    for c in st[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = head_fill
    st.column_dimensions["A"].width = 28
    st.column_dimensions["B"].width = 14
    wb.save(path)


def main() -> None:
    ap = argparse.ArgumentParser(description="Парсер books.toscrape.com")
    ap.add_argument("--pages", type=int, default=None, help="скільки сторінок каталогу обійти (типово всі)")
    ap.add_argument("--details", action="store_true", help="заходити в картку кожної книги")
    ap.add_argument("--threads", type=int, default=8, help="потоків для карток товарів")
    ap.add_argument("--out", default="books.xlsx", help="файл Excel")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s", datefmt="%H:%M:%S")
    started = time.time()
    client = Client()
    books = parse_list(client, args.pages)

    if args.details:
        log.info("Збираю дані з %s карток у %s потоків…", len(books), args.threads)
        done = 0
        with ThreadPoolExecutor(max_workers=args.threads) as pool:
            futures = [pool.submit(enrich, client, b) for b in books]
            for f in as_completed(futures):
                f.result()
                done += 1
                if done % 100 == 0:
                    log.info("Оброблено %s/%s", done, len(books))

    save_xlsx(books, args.out, args.details)
    save_csv(books, args.out.rsplit(".", 1)[0] + ".csv")
    log.info("Готово: %s книг за %.0f с → %s", len(books), time.time() - started, args.out)


if __name__ == "__main__":
    main()
