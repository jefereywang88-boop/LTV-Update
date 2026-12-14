from datetime import datetime, timedelta, timezone
import re
import time
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
import requests

AJAX_URL = "https://www.ltv.com.tw/wp-admin/admin-ajax.php"
REFERER_URL = "https://www.ltv.com.tw/mod%E7%AF%80%E7%9B%AE%E8%A1%A8/"

TARGET_CHANNEL_ID = "f8daa5070f037733"
TARGET_CHANNEL_NAME = "龍華電影台"
TARGET_HEADER_TEXT = "電影"

TAIPEI_TZ = timezone(timedelta(hours=8))
TARGET_TZ = timezone(timedelta(hours=-7))  # Fixed UTC-7 (BC year-round)
OUTPUT_FILE = "lunghwa_epg.xml"

DAYS_AHEAD = 14
REQUEST_DELAY_SEC = 0.5

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Referer": REFERER_URL,
    "X-Requested-With": "XMLHttpRequest",
}

DATE_RE = re.compile(r"(\d{4})/(\d{1,2})/(\d{1,2})")
RANGE_RE = re.compile(r"(\d{2}):(\d{2})\s*-\s*(\d{2}):(\d{2})")


def find_movie_column(soup: BeautifulSoup):
    for col in soup.find_all("div", class_="timetable-column"):
        header = col.find("div", class_="timetable-column-header")
        if header:
            header_text = header.get_text(" ", strip=True)
            if header_text == TARGET_HEADER_TEXT or (
                TARGET_HEADER_TEXT in header_text and "洋片" not in header_text
            ):
                return col
    return None


def parse_day_html(html: str, fallback_date) -> list[tuple[datetime, datetime, str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    col = find_movie_column(soup)
    if not col:
        return []

    results = []
    for item in col.find_all("div", class_="timetable-item"):
        name_el = item.find("div", class_="timetable-name")
        time_el = item.find("div", class_="timetable-time")
        if not name_el or not time_el:
            continue

        title = re.sub(r"\s*\[(普|護|輔12|輔15|限)\]\s*$", "", name_el.get_text(" ", strip=True)).strip()
        range_text = time_el.get_text(" ", strip=True)
        rm = RANGE_RE.search(range_text)
        if not title or not rm:
            continue

        year, month, day = fallback_date.year, fallback_date.month, fallback_date.day
        desc = ""

        popup = item.find("div", class_="timetable-popup")
        if popup:
            p_time = popup.find("div", class_="timetable-time")
            if p_time:
                p_time_clean = re.sub(r"\s+", " ", p_time.get_text(" ", strip=True)).strip()
                dm = DATE_RE.search(p_time_clean)
                if dm:
                    year, month, day = int(dm.group(1)), int(dm.group(2)), int(dm.group(3))
                prm = RANGE_RE.search(p_time_clean)
                if prm:
                    rm = prm

            p_desc = popup.find("div", class_="timetable-desc")
            if p_desc:
                first_p = p_desc.find("p")
                if first_p and first_p.previous_sibling:
                    raw_desc = "".join(
                        str(sib) for sib in p_desc.children if getattr(sib, "name", None) != "p"
                    )
                    desc = re.sub(
                        r"\s+", " ", BeautifulSoup(raw_desc, "html.parser").get_text(" ", strip=True)
                    ).strip()
                else:
                    desc = re.sub(r"\s+", " ", p_desc.get_text(" ", strip=True)).strip()

        sh, sm, eh, em = int(rm.group(1)), int(rm.group(2)), int(rm.group(3)), int(rm.group(4))
        start_dt = datetime(year, month, day, sh, sm, tzinfo=TAIPEI_TZ)
        stop_dt = datetime(year, month, day, eh, em, tzinfo=TAIPEI_TZ)
        if stop_dt <= start_dt:
            stop_dt += timedelta(days=1)

        results.append((start_dt, stop_dt, title, desc))

    return results


def main():
    today_taipei = datetime.now(TAIPEI_TZ).date()
    all_entries = []

    with requests.Session() as session:
        session.get(REFERER_URL, headers=HEADERS, timeout=30)

        for offset in range(-1, DAYS_AHEAD):
            target_day = today_taipei + timedelta(days=offset)
            payload = {
                "action": "timetable",
                "type": "50",
                "play_date": target_day.strftime("%Y-%m-%d"),
            }
            resp = session.post(AJAX_URL, data=payload, headers=HEADERS, timeout=30)
            resp.raise_for_status()
            resp.encoding = "utf-8"

            day_entries = parse_day_html(resp.text, target_day)
            all_entries.extend(day_entries)
            time.sleep(REQUEST_DELAY_SEC)

    seen = set()
    unique_entries = []
    for start_dt, stop_dt, title, desc in sorted(all_entries, key=lambda x: x[0]):
        key = (start_dt, title)
        if key not in seen:
            seen.add(key)
            unique_entries.append((start_dt, stop_dt, title, desc))

    if not unique_entries:
        raise RuntimeError("No schedule entries parsed from admin-ajax.php timetable response.")

    tv = ET.Element(
        "tv",
        {
            "generator-info-name": "LungHwa-Movie-Ajax-Scraper",
            "source-info-url": REFERER_URL,
        },
    )

    channel_el = ET.SubElement(tv, "channel", {"id": TARGET_CHANNEL_ID})
    dn_el = ET.SubElement(channel_el, "display-name")
    dn_el.text = TARGET_CHANNEL_NAME

    for start_taipei, stop_taipei, title, desc in unique_entries:
        start_str = start_taipei.astimezone(TARGET_TZ).strftime("%Y%m%d%H%M%S")
        stop_str = stop_taipei.astimezone(TARGET_TZ).strftime("%Y%m%d%H%M%S")

        prog_el = ET.SubElement(
            tv,
            "programme",
            {
                "start": start_str,
                "stop": stop_str,
                "channel": TARGET_CHANNEL_ID,
            },
        )
        title_el = ET.SubElement(prog_el, "title", {"lang": "zh"})
        title_el.text = title
        if desc:
            desc_el = ET.SubElement(prog_el, "desc", {"lang": "zh"})
            desc_el.text = desc

    tree = ET.ElementTree(tv)
    ET.indent(tree, space="  ")
    tree.write(OUTPUT_FILE, encoding="utf-8", xml_declaration=True)
    print(f"Wrote {len(unique_entries)} programmes to {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
