"""Bot Discord theo dõi vàng: tin tức, lịch kinh tế Mỹ, tín hiệu xu hướng.
Chạy trên GitHub Actions; khóa lấy từ Secrets.
"""
import json, os, time
from datetime import datetime, timezone, timedelta

import feedparser
import requests
import yfinance as yf

WEBHOOK = os.environ["DISCORD_WEBHOOK"]
STATE_FILE = "gold_bot_state.json"
VN = timezone(timedelta(hours=7))
NEWS_URL = ("https://news.google.com/rss/search?q=(gold+OR+XAUUSD+OR+Federal+Reserve)+"
            "(site:reuters.com+OR+site:cnbc.com+OR+site:kitco.com+OR+site:fxstreet.com)"
            "+when:6h&hl=en-US&gl=US&ceid=US:en")
CAL_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
KEYWORDS = ["fed ", "fomc", "powell", "rate cut", "rate hike", "cpi", "inflation",
            "payroll", "war", "attack", "sanction", "tariff", "central bank"]


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"seen": [], "signal": None}


def save_state(state):
    state["seen"] = state["seen"][-500:]
    with open(STATE_FILE, "w") as f:
        json.dump(state, f)


def send(text):
    r = requests.post(WEBHOOK, json={"content": text}, timeout=20)
    r.raise_for_status()


def check_news(state):
    feed = feedparser.parse(NEWS_URL)
    new = [e for e in feed.entries
           if e.link not in state["seen"]
           and any(k in e.title.lower() + " " for k in KEYWORDS)][:8]
    if not new:
        return
    prompt = ("Dưới đây là tiêu đề các bản tin liên quan đến vàng. Tóm tắt bằng tiếng Việt "
              "thành tối đa 4 gạch đầu dòng ngắn, gộp tin trùng nhau. Chỉ dùng thông tin "
              "có trong tiêu đề, không suy đoán thêm.\n\n" + "\n".join(e.title for e in new))
    r = requests.post("https://generativelanguage.googleapis.com/v1beta/models/"
                      "gemini-3.5-flash-lite:generateContent",
                      headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]},
                      json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=60)
    r.raise_for_status()
    summary = r.json()["candidates"][0]["content"]["parts"][0]["text"]
    send(("📰 Tóm tắt tin vàng\n" + summary)[:1900])
    state["seen"].extend(e.link for e in new)


def check_calendar(state, cache):
    # Chỉ tải lịch mỗi giờ để không bị chặn
    if time.time() - cache.get("at", 0) > 3600:
        r = requests.get(CAL_URL, timeout=20)
        r.raise_for_status()
        cache.update(at=time.time(), events=r.json())
    now = datetime.now(timezone.utc)
    for ev in cache["events"]:
        if ev.get("country") != "USD" or ev.get("impact") != "High":
            continue
        when = datetime.fromisoformat(ev["date"])
        key = ev["title"] + ev["date"]
        if timedelta(0) < when - now <= timedelta(minutes=60) and key not in state["seen"]:
            send(f"⏰ Sắp công bố: {ev['title']}\n"
                 f"Lúc {when.astimezone(VN):%H:%M %d/%m} (giờ VN)\n"
                 f"Dự báo: {ev.get('forecast') or '-'} | Kỳ trước: {ev.get('previous') or '-'}\n"
                 "Giá có thể biến động mạnh, cân nhắc đứng ngoài.")
            state["seen"].append(key)


def check_signal(state):
    df = yf.Ticker("GC=F").history(period="60d", interval="1h")
    df = df.iloc[:-1]  # bỏ nến chưa đóng
    if len(df) < 200:
        return
    close = df["Close"]
    ema50 = close.ewm(span=50, adjust=False).mean().iloc[-1]
    ema200 = close.ewm(span=200, adjust=False).mean().iloc[-1]
    diff = close.diff()
    gain = diff.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-diff.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rsi = (100 - 100 / (1 + gain / loss)).iloc[-1]
    atr = (df["High"] - df["Low"]).rolling(14).mean().iloc[-1]
    price = close.iloc[-1]

    if price > ema50 > ema200 and rsi < 70:
        signal = "NGHIÊNG MUA"
    elif price < ema50 < ema200 and rsi > 30:
        signal = "NGHIÊNG BÁN"
    else:
        signal = "ĐỨNG NGOÀI"

    if signal != state["signal"]:
        send(f"📊 Vàng (hợp đồng tương lai GC=F, khung H1): {signal}\n"
             f"Giá: {price:.1f} | RSI: {rsi:.0f}\n"
             f"EMA50: {ema50:.1f} | EMA200: {ema200:.1f}\n"
             f"Biên độ TB 1 giờ: {atr:.1f}\n"
             "Tín hiệu kỹ thuật tham khảo, không phải dự đoán chắc chắn.")
        state["signal"] = signal

def check_brief(state, cache):
    now = datetime.now(VN)
    manual = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    today = f"{now:%Y-%m-%d}"
    if not manual and (now.hour < 7 or state.get("brief") == today):
        return
    lines = [f"🌅 Bản tin sáng {now:%d/%m}"]
    for ev in cache["events"]:
        when = datetime.fromisoformat(ev["date"])
        if ev.get("country") == "USD" and ev.get("impact") == "High" and when > now:
            lines.append(f"• {when.astimezone(VN):%d/%m %H:%M} {ev['title']} | "
                         f"Dự báo: {ev.get('forecast') or '-'} | Kỳ trước: {ev.get('previous') or '-'}")
    if len(lines) == 1:
        lines.append("Lịch tuần này chưa còn số liệu Mỹ quan trọng nào.")
    if today <= "2027-01-27":  # kỳ họp Fed 26-27/1/2027
        try:
            price = yf.Ticker("ZQG27.CBT").history(period="5d")["Close"].iloc[-1]
            url = "https://markets.newyorkfed.org/api/rates/unsecured/effr/last/1.json"
            effr = requests.get(url, timeout=20).json()["refRates"][0]["percentRate"]
            move = (100 - price - effr) / 0.25
            word = "tăng" if move >= 0 else "giảm"
            lines.append(f"Fed họp 26-27/1: khả năng {word} 0,25% khoảng "
                         f"{min(abs(move), 1):.0%} (bot tự ước tính)")
        except Exception as ex:
            lines.append("Chưa tính được xác suất Fed.")
            print(f"Lỗi Fed: {type(ex).__name__}")
    for name, code in [("Dầu WTI", "CL=F"), ("Dầu Brent", "BZ=F")]:
        try:
            c = yf.Ticker(code).history(period="5d")["Close"]
            lines.append(f"🛢️ {name}: {c.iloc[-1]:.2f} USD ({c.iloc[-1] / c.iloc[-2] - 1:+.1%})")
        except Exception as ex:
            print(f"Lỗi dầu: {type(ex).__name__}")
    send("\n".join(lines)[:1900])
    state["brief"] = today

def main():
    state, cache = load_state(), {}
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        send("✅ Bot vàng đã chạy trên GitHub.")
    failed = 0
    for name, job in [("lịch", lambda: check_calendar(state, cache)),
                      ("tin", lambda: check_news(state)),
                      ("tín hiệu", lambda: check_signal(state)), ("bản tin", lambda: check_brief(state, cache))]:
        try:
            job()
        except Exception as ex:  # một nguồn lỗi không làm dừng bot
            failed += 1
            print(f"Lỗi {name}: {type(ex).__name__}")
    save_state(state)
    if failed == 3:
        raise SystemExit("Cả 3 phần đều lỗi")
def check_geo(state):
    now = datetime.now(VN)
    manual = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    session = "Á" if 7 <= now.hour < 12 else "Mỹ" if now.hour >= 20 else None
    key = f"{now:%Y-%m-%d} {session}"
    if not manual and (session is None or state.get("geo") == key):
        return
    feed = feedparser.parse("https://news.google.com/rss/search?q=(oil+OR+Brent+OR+WTI)+"
                            "(Iran+OR+Russia+OR+OPEC+OR+Israel+OR+sanctions+OR+Hormuz+OR+attack)"
                            "+when:12h&hl=en-US&gl=US&ceid=US:en")
    titles = [e.title for e in feed.entries[:15]]
    if not titles:
        return
    prompt = ("Tóm tắt bằng tiếng Việt, tối đa 5 gạch đầu dòng, các tin địa chính trị ảnh hưởng "
              "giá dầu Brent và WTI, gộp tin trùng. Cuối mỗi dòng ghi (có thể đẩy giá tăng), "
              "(có thể đẩy giá giảm) hoặc (chưa rõ). Chỉ dùng thông tin trong tiêu đề, "
              "không viết lời mở đầu.\n\n" + "\n".join(titles))
    r = requests.post("https://generativelanguage.googleapis.com/v1beta/models/"
                      "gemini-3.5-flash-lite:generateContent",
                      headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]},
                      json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=60)
    r.raise_for_status()
    title = f"🌍 Địa chính trị và dầu - phiên {session}" if session else "🌍 Địa chính trị và dầu"
    send((title + "\n" + r.json()["candidates"][0]["content"]["parts"][0]["text"])[:1900])
    if session:
        state["geo"] = key
save_state_truoc_geo = save_state


def save_state(state):
    try:
        check_geo(state)
    except Exception as ex:
        print(f"Lỗi địa chính trị: {type(ex).__name__}")
    save_state_truoc_geo(state)
if __name__ == "__main__":
    main()
