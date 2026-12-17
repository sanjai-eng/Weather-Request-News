"""
Daily Brief: weather + top 2 international news + top 2 India news, sent by email.
No news API key needed: news comes from public RSS feeds. Standard library only.

=====================  WORKFLOW YAML (GitHub needs this as its own file)  =====================
Create  .github/workflows/daily.yml  in your repo and paste this block
(GitHub web UI: Add file -> Create new file -> type the path above):

name: Daily Brief
on:
  schedule:
    - cron: "30 1 * * *"   # UTC. 01:30 UTC = 07:00 AM IST. Edit to change the time.
  workflow_dispatch:
jobs:
  send:
    runs-on: ubuntu-latest
    timeout-minutes: 5
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: python app.py
        env:
          GMAIL_USER: ${{ secrets.GMAIL_USER }}
          GMAIL_APP_PASSWORD: ${{ secrets.GMAIL_APP_PASSWORD }}
          MAIL_TO: ${{ secrets.MAIL_TO }}
          CITY: Chennai
          LATITUDE: "13.0827"
          LONGITUDE: "80.2707"

Repo secrets needed (Settings -> Secrets and variables -> Actions):
  GMAIL_USER, GMAIL_APP_PASSWORD (Gmail App Password), MAIL_TO
===============================================================================================
"""

import os
import re
import html
import json
import smtplib
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from zoneinfo import ZoneInfo

# ---------- Load .env for local runs (GitHub Actions uses repo secrets instead) ----------
def load_env(path=".env"):
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), path)
    if not os.path.exists(p):
        return
    with open(p, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = v.strip().strip('"').strip("'")
            if v:  # skip empty values, never override real environment variables
                os.environ.setdefault(k.strip(), v)


load_env()

# ---------- Config ----------
LAT = float(os.getenv("LATITUDE", "13.0827"))  # Chennai default
LON = float(os.getenv("LONGITUDE", "80.2707"))
CITY = os.getenv("CITY", "Chennai")
TZ = os.getenv("TIMEZONE", "Asia/Kolkata")

GMAIL_USER = os.environ["GMAIL_USER"]
GMAIL_APP_PASSWORD = os.environ["GMAIL_APP_PASSWORD"]
MAIL_TO = os.getenv("MAIL_TO", GMAIL_USER)

# Public RSS feeds, no key required. First working feed in each list is used.
FEEDS = {
    "world": [
        ("BBC News", "https://feeds.bbci.co.uk/news/world/rss.xml"),
        ("Al Jazeera", "https://www.aljazeera.com/xml/rss/all.xml"),
    ],
    "india": [
        ("The Hindu", "https://www.thehindu.com/news/national/feeder/default.rss"),
        ("Times of India", "https://timesofindia.indiatimes.com/rssfeedstopstories.cms"),
    ],
}

WMO = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Rime fog", 51: "Light drizzle", 53: "Drizzle",
    55: "Heavy drizzle", 61: "Light rain", 63: "Rain", 65: "Heavy rain",
    80: "Rain showers", 81: "Heavy showers", 82: "Violent showers",
    95: "Thunderstorm", 96: "Thunderstorm, hail", 99: "Severe thunderstorm, hail",
}


def http_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 daily-brief/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read()


# ---------- Weather (Open-Meteo, no key needed) ----------
def fetch_weather():
    params = {
        "latitude": LAT, "longitude": LON, "timezone": TZ, "forecast_days": 1,
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,"
                   "precipitation,wind_speed_10m,weather_code",
        "daily": "temperature_2m_max,temperature_2m_min,"
                 "precipitation_probability_max,uv_index_max",
    }
    url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(params)
    d = json.loads(http_get(url))
    c, day = d["current"], d["daily"]
    return [
        ("Condition", WMO.get(c["weather_code"], f"Code {c['weather_code']}")),
        ("Temperature", f"{c['temperature_2m']} °C (feels {c['apparent_temperature']} °C)"),
        ("High / Low", f"{day['temperature_2m_max'][0]} °C / {day['temperature_2m_min'][0]} °C"),
        ("Humidity", f"{c['relative_humidity_2m']} %"),
        ("Wind", f"{c['wind_speed_10m']} km/h"),
        ("Rain chance", f"{day['precipitation_probability_max'][0]} %"),
        ("UV index (max)", f"{day['uv_index_max'][0]}"),
    ]


# ---------- News (public RSS, no key) ----------
def clean(text):
    text = re.sub(r"<[^>]+>", "", html.unescape(text or ""))
    return re.sub(r"\s+", " ", text).strip()


def fetch_news(region, limit=2):
    for source, url in FEEDS[region]:
        try:
            root = ET.fromstring(http_get(url))
            items = root.findall(".//item")[:limit]
            out = []
            for it in items:
                title = clean(it.findtext("title"))
                desc = clean(it.findtext("description"))
                link = (it.findtext("link") or "").strip()
                if title and link:
                    out.append((title, desc[:200], link, source))
            if out:
                return out
        except Exception as e:
            print(f"News feed failed ({source}): {e}")
    return []


# ---------- Email HTML ----------
def weather_table(rows):
    body = "".join(
        f"<tr><td style='padding:8px 12px;border:1px solid #ddd;background:#f6f8fa'><b>{html.escape(k)}</b></td>"
        f"<td style='padding:8px 12px;border:1px solid #ddd'>{html.escape(v)}</td></tr>"
        for k, v in rows
    )
    return f"<table style='border-collapse:collapse;width:100%;font-size:14px'>{body}</table>"


def news_block(title, items):
    if not items:
        return f"<h3>{title}</h3><p style='color:#888'>Unavailable right now.</p>"
    rows = "".join(
        f"<tr><td style='padding:10px 12px;border:1px solid #ddd'>"
        f"<a href='{html.escape(u)}' style='font-weight:bold;color:#0b5cad;text-decoration:none'>{html.escape(t)}</a><br>"
        f"<span style='font-size:13px;color:#444'>{html.escape(d)}</span><br>"
        f"<span style='font-size:12px;color:#888'>{html.escape(s)}</span></td></tr>"
        for t, d, u, s in items
    )
    return f"<h3>{title}</h3><table style='border-collapse:collapse;width:100%'>{rows}</table>"


def build_email():
    now = datetime.now(ZoneInfo(TZ)).strftime("%A, %d %b %Y")
    return f"""
    <div style="font-family:Arial,sans-serif;max-width:640px;margin:auto">
      <h2>Daily Brief – {html.escape(now)}</h2>
      <h3>Weather in {html.escape(CITY)}</h3>
      {weather_table(fetch_weather())}
      {news_block("Top International News", fetch_news("world"))}
      {news_block("Top India News", fetch_news("india"))}
    </div>
    """, now


def send_email(html_body, date_str):
    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"Daily Brief – {CITY} – {date_str}"
    msg["From"] = GMAIL_USER
    msg["To"] = MAIL_TO
    msg.attach(MIMEText(html_body, "html"))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(GMAIL_USER, GMAIL_APP_PASSWORD)
        s.send_message(msg)


if __name__ == "__main__":
    body, date_str = build_email()
    send_email(body, date_str)
    print("Email sent.")
