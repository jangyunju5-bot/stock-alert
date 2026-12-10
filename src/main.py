"""
해외주식 장기투자용 알림 시스템
- realtime : 15분마다. SEC 공시 / 주가 급변 / 목표가 도달 / 핵심 키워드 뉴스 → 즉시 알림
- daily    : 매일 07:30 KST. 종가·뉴스 요약·내부자 매수/매도 내역·경쟁사 → 아침 브리핑
- weekly   : 매주 토요일. 밸류에이션·실적 일정·투자 논리 점검 → 주간 리포트
- test     : 알림 연결 테스트

사용법: python src/main.py [realtime|daily|weekly|test]
"""
import datetime as dt
import hashlib
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from urllib.parse import quote
from zoneinfo import ZoneInfo

import feedparser
import requests
import yaml

KST = ZoneInfo("Asia/Seoul")
ET_TZ = ZoneInfo("America/New_York")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT, "watchlist.yml")
STATE_PATH = os.path.join(ROOT, "state", "seen.json")

NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "").strip()
NTFY_TOKEN = os.environ.get("NTFY_TOKEN", "").strip()
SEC_UA = os.environ.get("SEC_USER_AGENT", "").strip() or "StockAlert admin@example.com"
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
DRY_RUN = os.environ.get("DRY_RUN") == "1"   # 1이면 알림을 보내지 않고 화면에만 출력

MAX_SEEN = 600

# ---------------------------------------------------------------- 공시 분류
EIGHT_K_ITEMS = {
    "1.01": "중요 계약 체결", "1.02": "중요 계약 해지", "1.05": "사이버보안 사고",
    "2.01": "인수·매각 완료", "2.02": "실적 발표", "2.03": "채무 발생",
    "2.05": "구조조정 비용", "2.06": "자산 손상", "3.01": "상장 요건 미달",
    "4.02": "재무제표 신뢰성 문제", "5.02": "임원·이사 변동", "5.03": "정관 변경",
    "5.07": "주총 결과", "7.01": "투자자 공정공시(Reg FD)", "8.01": "기타 중요사항",
    "9.01": "재무제표·첨부자료",
}
EIGHT_K_URGENT = {"1.01", "1.02", "1.05", "2.01", "2.02", "2.05", "2.06", "3.01", "4.02", "5.02"}

FORMS = {
    "8-K": ("수시공시", 4), "10-Q": ("분기보고서", 4), "10-K": ("연간보고서", 4),
    "6-K": ("해외기업 수시공시", 4), "20-F": ("해외기업 연간보고서", 4),
    "SC 13D": ("5% 이상 지분 취득(경영참여)", 5), "SC 13D/A": ("5% 지분 변동(경영참여)", 5),
    "SCHEDULE 13D": ("5% 이상 지분 취득(경영참여)", 5), "SCHEDULE 13D/A": ("5% 지분 변동(경영참여)", 5),
    "SC 13G": ("5% 이상 지분 보유(단순투자)", 4), "SC 13G/A": ("5% 지분 변동(단순투자)", 3),
    "SCHEDULE 13G": ("5% 이상 지분 보유(단순투자)", 4), "SCHEDULE 13G/A": ("5% 지분 변동(단순투자)", 3),
    "DEF 14A": ("주총 안건(위임장)", 3),
}


# ================================================================ 공통 유틸
def load_config():
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_state():
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)


def now_kst():
    return dt.datetime.now(KST)


def today_et():
    return dt.datetime.now(ET_TZ).strftime("%Y-%m-%d")


def truncate_bytes(text, limit=3800):
    b = text.encode("utf-8")
    if len(b) <= limit:
        return text
    return b[:limit].decode("utf-8", errors="ignore") + "\n…(이하 생략)"


def notify(title, message, priority=3, tags=None, click=None):
    """ntfy로 푸시 알림 전송 (JSON 방식 → 한글 제목 지원)"""
    payload = {"topic": NTFY_TOPIC, "title": title,
               "message": truncate_bytes(message), "priority": int(priority)}
    if tags:
        payload["tags"] = tags
    if click:
        payload["click"] = click
    if DRY_RUN or not NTFY_TOPIC:
        print(f"\n[알림 미리보기] P{priority} {title}\n{message}\n")
        return
    headers = {"Authorization": f"Bearer {NTFY_TOKEN}"} if NTFY_TOKEN else {}
    for attempt in range(3):
        try:
            r = requests.post(NTFY_SERVER, json=payload, headers=headers, timeout=15)
            r.raise_for_status()
            return
        except requests.RequestException as e:
            print(f"ntfy 전송 실패({attempt + 1}/3): {e}")
            time.sleep(2)


def http_get(url, sec=False, timeout=20):
    headers = {"User-Agent": SEC_UA if sec else "Mozilla/5.0 (StockAlert)"}
    r = requests.get(url, headers=headers, timeout=timeout)
    r.raise_for_status()
    return r


def ai_chat(prompt, cfg, max_tokens=700):
    """GitHub Models(무료)로 한국어 요약. 실패하면 None → 원문으로 대체"""
    s = cfg.get("settings", {})
    if not s.get("ai_summary") or not GITHUB_TOKEN:
        return None
    try:
        r = requests.post(
            "https://models.github.ai/inference/chat/completions",
            headers={"Authorization": f"Bearer {GITHUB_TOKEN}", "Content-Type": "application/json"},
            json={"model": s.get("ai_model", "openai/gpt-4o-mini"),
                  "temperature": 0.2, "max_tokens": max_tokens,
                  "messages": [
                      {"role": "system", "content":
                       "당신은 장기 가치투자자를 돕는 애널리스트입니다. 한국어로, 격식체로, 간결하게 답합니다. "
                       "주어진 정보에 없는 사실은 지어내지 않습니다. 매수·매도 권유는 하지 않습니다."},
                      {"role": "user", "content": prompt}]},
            timeout=40)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"].strip()
    except Exception as e:  # noqa: BLE001
        print(f"AI 요약 실패(원문으로 대체): {e}")
        return None


def remember(state, key, item_id):
    lst = state.setdefault("seen", {}).setdefault(key, [])
    lst.append(item_id)
    if len(lst) > MAX_SEEN:
        del lst[: len(lst) - MAX_SEEN]


def is_seen(state, key, item_id):
    return item_id in state.get("seen", {}).get(key, [])


def daily_counter(state, name):
    d = state.setdefault("daily", {})
    today = today_et()
    if d.get("date") != today:
        state["daily"] = d = {"date": today}
    return d, name


# ================================================================ 데이터 수집
def sec_filings(cik):
    data = http_get(f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json", sec=True).json()
    rec = data["filings"]["recent"]
    out = []
    for i in range(min(len(rec["accessionNumber"]), 60)):
        acc = rec["accessionNumber"][i]
        doc = rec["primaryDocument"][i]
        out.append({
            "acc": acc, "form": rec["form"][i], "date": rec["filingDate"][i],
            "items": rec.get("items", [""] * 60)[i] or "",
            "desc": rec.get("primaryDocDescription", [""] * 60)[i] or "",
            "doc": doc,
            "url": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{doc}",
            "raw_url": f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{doc.split('/')[-1]}",
        })
    return out


def parse_form4(raw_url):
    """Form 4 XML에서 내부자 이름·거래유형·금액 추출"""
    xml = http_get(raw_url, sec=True).text
    root = ET.fromstring(xml)
    owner = (root.findtext(".//reportingOwner/reportingOwnerId/rptOwnerName") or "").strip()
    title = (root.findtext(".//reportingOwnerRelationship/officerTitle") or "").strip()
    plan = (root.findtext(".//aff10b5One") or "").strip().lower() in ("1", "true")
    txs = []
    for t in root.findall(".//nonDerivativeTable/nonDerivativeTransaction"):
        code = (t.findtext(".//transactionCoding/transactionCode") or "").strip()
        try:
            shares = float(t.findtext(".//transactionShares/value") or 0)
            price = float(t.findtext(".//transactionPricePerShare/value") or 0)
        except ValueError:
            shares, price = 0.0, 0.0
        txs.append({"code": code, "shares": shares, "value": shares * price})
    buy = sum(x["value"] for x in txs if x["code"] == "P")
    sell = sum(x["value"] for x in txs if x["code"] == "S")
    return {"owner": owner, "title": title, "plan": plan, "buy": buy, "sell": sell}


def fetch_news(stock, hours=24):
    q = stock.get("news_query") or stock["ticker"]
    feeds = [
        f"https://news.google.com/rss/search?q={quote(q + ' when:1d')}&hl=en-US&gl=US&ceid=US:en",
        f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={stock['ticker']}&region=US&lang=en-US",
    ]
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)
    items, titles = [], set()
    for url in feeds:
        try:
            feed = feedparser.parse(http_get(url).content)
        except Exception as e:  # noqa: BLE001
            print(f"뉴스 수집 실패 {url[:50]}: {e}")
            continue
        for e in feed.entries:
            title = (e.get("title") or "").strip()
            source = ""
            if " - " in title:  # 구글뉴스: "제목 - 언론사"
                title, source = title.rsplit(" - ", 1)
            source = source or (e.get("source", {}) or {}).get("title", "") or "Yahoo Finance"
            norm = re.sub(r"[^a-z0-9]", "", title.lower())[:80]
            if not norm or norm in titles:
                continue
            ts = e.get("published_parsed")
            published = dt.datetime(*ts[:6], tzinfo=dt.timezone.utc) if ts else None
            if published and published < cutoff:
                continue
            titles.add(norm)
            items.append({"id": hashlib.md5(norm.encode()).hexdigest()[:12], "title": title,
                          "source": source, "link": e.get("link", ""), "published": published})
    items.sort(key=lambda x: x["published"] or cutoff, reverse=True)
    return items


def keyword_hits(title, keywords):
    t = title.lower()
    return [k for k in keywords if re.search(r"\b" + re.escape(k.lower()) + r"\b", t)]


def quote_price(ticker):
    import yfinance as yf
    fi = yf.Ticker(ticker).fast_info
    last = float(fi["last_price"])
    prev = float(fi["previous_close"])
    return {"last": last, "prev": prev, "chg": (last / prev - 1) * 100 if prev else 0.0,
            "high52": float(fi.get("year_high") or 0), "low52": float(fi.get("year_low") or 0)}


def fmt_money(v):
    if v >= 1e9:
        return f"${v / 1e9:.2f}B"
    if v >= 1e6:
        return f"${v / 1e6:.1f}M"
    return f"${v:,.0f}"


def yahoo_link(ticker):
    return f"https://finance.yahoo.com/quote/{ticker}"


# ================================================================ realtime
def run_realtime(cfg, state):
    s = cfg.get("settings", {})
    kws = s.get("urgent_keywords", [])
    cap = int(s.get("realtime_news_daily_cap", 5))
    move_pct = float(s.get("price_move_alert_pct", 7))
    q_start, q_end = s.get("quiet_hours_kst", [1, 6])
    quiet = q_start <= now_kst().hour < q_end

    for st in cfg["stocks"]:
        t = st["ticker"]
        started = state.setdefault("started", [])
        first_run = t not in started

        # ---- 1) SEC 공시
        if st.get("cik"):
            try:
                filings = sec_filings(st["cik"])
                key = f"sec:{t}"
                first_sec = key not in state.get("seen", {})   # 첫 수집 성공 시 기존 공시는 건너뜀
                state.setdefault("seen", {}).setdefault(key, [])
                for f in reversed(filings):
                    if is_seen(state, key, f["acc"]):
                        continue
                    remember(state, key, f["acc"])
                    if first_sec:
                        continue
                    handle_filing(t, st, f, cfg)
            except Exception as e:  # noqa: BLE001
                print(f"[{t}] SEC 조회 실패: {e}")

        # ---- 2) 주가 급변 / 목표가 도달
        try:
            p = quote_price(t)
            d, _ = daily_counter(state, t)
            if abs(p["chg"]) >= move_pct and not d.get(f"move:{t}"):
                d[f"move:{t}"] = True
                up = p["chg"] > 0
                notify(f"{'📈' if up else '📉'} {t} {p['chg']:+.1f}% 급{'등' if up else '락'}",
                       f"현재가 ${p['last']:.2f} (전일 ${p['prev']:.2f})\n"
                       f"52주 범위 ${p['low52']:.2f} ~ ${p['high52']:.2f}\n"
                       f"원인을 뉴스·공시에서 확인해 보세요.",
                       priority=5, tags=["warning"], click=yahoo_link(t))
            fv = st.get("fair_value")
            if fv:
                buy_below = float(fv) * (1 - float(st.get("margin_of_safety", 0.25)))
                if p["last"] <= buy_below and not d.get(f"target:{t}"):
                    d[f"target:{t}"] = True
                    notify(f"🎯 {t} 매수 검토 구간 진입",
                           f"현재가 ${p['last']:.2f} ≤ 검토가 ${buy_below:.2f}\n"
                           f"(적정가치 ${float(fv):.2f}, 안전마진 {float(st.get('margin_of_safety', 0.25)) * 100:.0f}%)\n"
                           f"투자 논리가 여전히 유효한지 먼저 점검해 보세요.",
                           priority=5, tags=["dart"], click=yahoo_link(t))
        except Exception as e:  # noqa: BLE001
            print(f"[{t}] 주가 조회 실패: {e}")

        # ---- 3) 핵심 키워드 뉴스
        try:
            news = fetch_news(st, hours=6)
            key = f"news:{t}"
            first_news = key not in state.get("seen", {})
            if news:
                state.setdefault("seen", {}).setdefault(key, [])
            d, _ = daily_counter(state, t)
            for n in reversed(news):
                if is_seen(state, key, n["id"]):
                    continue
                remember(state, key, n["id"])
                if first_news:
                    continue
                hits = keyword_hits(n["title"], kws)
                if not hits or d.get(f"newscount:{t}", 0) >= cap:
                    continue
                d[f"newscount:{t}"] = d.get(f"newscount:{t}", 0) + 1
                ko = ai_chat(f"다음 영어 뉴스 제목을 자연스러운 한국어 한 문장으로 번역만 하세요:\n{n['title']}",
                             cfg, max_tokens=120)
                body = (f"{ko}\n\n" if ko else "") + f"{n['title']}\n— {n['source']}\n키워드: {', '.join(hits)}"
                notify(f"📰 {t} 주요 뉴스", body, priority=3 if quiet else 4,
                       tags=["newspaper"], click=n["link"])
        except Exception as e:  # noqa: BLE001
            print(f"[{t}] 뉴스 처리 실패: {e}")

        if first_run:
            started.append(t)
            notify(f"✅ {t} 감시 시작",
                   f"{st.get('name', t)} 알림 시스템이 연결되었습니다.\n"
                   f"이제부터 새로 나오는 공시·급변·핵심 뉴스를 알려드립니다.\n"
                   f"(기존 공시·뉴스는 건너뛰었습니다)", priority=3, tags=["white_check_mark"])

    state["heartbeat"] = now_kst().strftime("%Y-%m-%d")  # 하루 1회 기록 → 저장소 활동 유지


def handle_filing(t, st, f, cfg):
    form = f["form"]
    if form == "4":  # 내부자 거래는 매수·매도 모두 아침 브리핑에서 모아 보여드립니다
        return
    if form not in FORMS:
        return
    label, prio = FORMS[form]
    lines = [f"{form} · {label} · {f['date']}"]
    if form == "8-K" and f["items"]:
        codes = [c.strip() for c in f["items"].split(",") if c.strip()]
        lines.append("항목: " + ", ".join(f"{c} {EIGHT_K_ITEMS.get(c, '')}".strip() for c in codes))
        prio = 5 if any(c in EIGHT_K_URGENT for c in codes) else 4
    if f["desc"]:
        lines.append(f["desc"])
    lines.append("원문은 알림을 눌러 확인하세요.")
    notify(f"📑 {t} SEC 공시: {label}", "\n".join(lines), priority=prio,
           tags=["page_facing_up"], click=f["url"])


# ================================================================ daily
def run_daily(cfg, state):
    s = cfg.get("settings", {})
    kws = s.get("urgent_keywords", [])
    n_news = int(s.get("daily_news_count", 5))
    date_str = now_kst().strftime("%m/%d")

    for st in cfg["stocks"]:
        t = st["ticker"]
        lines = []

        # 가격
        try:
            p = quote_price(t)
            off_high = (p["last"] / p["high52"] - 1) * 100 if p["high52"] else 0
            lines.append(f"💵 종가 ${p['last']:.2f} ({p['chg']:+.2f}%)")
            lines.append(f"   52주 고점 대비 {off_high:+.1f}% · 범위 ${p['low52']:.0f}~${p['high52']:.0f}")
        except Exception as e:  # noqa: BLE001
            lines.append(f"💵 가격 조회 실패 ({e.__class__.__name__})")

        # 경쟁사
        comps = []
        for c in st.get("competitors", []) or []:
            try:
                comps.append(f"{c} {quote_price(c)['chg']:+.1f}%")
            except Exception:  # noqa: BLE001
                comps.append(f"{c} -")
        if comps:
            lines.append("🏁 경쟁사: " + " · ".join(comps))

        # 뉴스
        news = fetch_news(st, hours=24)
        news.sort(key=lambda n: len(keyword_hits(n["title"], kws)), reverse=True)
        top = news[:n_news]
        if top:
            headlines = "\n".join(f"- {n['title']} ({n['source']})" for n in top)
            summary = ai_chat(
                f"{st.get('name', t)}({t}) 관련 최근 24시간 뉴스 제목입니다.\n{headlines}\n\n"
                "1) 핵심 내용을 3줄 이내 불릿으로 요약하고, "
                "2) 장기 투자자 관점에서 '기업가치에 영향이 있는 소식인지' 한 줄로 평가하세요. "
                "제목에 없는 내용은 추측하지 마세요.", cfg)
            lines.append("")
            if summary:
                lines.append("🧠 AI 요약")
                lines.append(summary)
                lines.append("")
            lines.append(f"📰 주요 뉴스 {len(top)}건")
            for i, n in enumerate(top, 1):
                lines.append(f"{i}. {n['title']} — {n['source']}")
        else:
            lines.append("\n📰 지난 24시간 주요 뉴스 없음")

        # 내부자 거래 (당일 접수 Form 4: 매수·매도 모두)
        if st.get("cik"):
            try:
                cutoff = today_et()  # 브리핑 시각(미 동부 17:30) 기준 당일 접수분 → 중복 없이 하루 1회
                buys, sells, plan_cnt = [], [], 0
                for f in [x for x in sec_filings(st["cik"]) if x["form"] == "4" and x["date"] >= cutoff][:15]:
                    info = parse_form4(f["raw_url"])
                    who = info["owner"] + (f" ({info['title']})" if info["title"] else "")
                    if info["buy"] > 0:
                        buys.append(f"{who} {fmt_money(info['buy'])}")
                    if info["sell"] > 0:
                        sells.append(f"{who} {fmt_money(info['sell'])}")
                        plan_cnt += info["plan"]
                    time.sleep(0.2)
                if buys or sells:
                    lines.append("")
                    lines.append("👤 내부자 거래 (신규 신고분)")
                    if buys:
                        lines.append(f"🟢 장내 매수 {len(buys)}건 — 임원의 자기 돈 매수는 긍정 신호로 봅니다")
                        lines.extend(f"   · {x}" for x in buys[:5])
                    if sells:
                        lines.append(f"🔻 매도 {len(sells)}건" +
                                     (f" (이 중 {plan_cnt}건은 사전계획 매도 10b5-1)" if plan_cnt else ""))
                        lines.extend(f"   · {x}" for x in sells[:5])
            except Exception as e:  # noqa: BLE001
                print(f"[{t}] 내부자 거래 조회 실패: {e}")

        notify(f"☀️ {t} 아침 브리핑 ({date_str})", "\n".join(lines),
               priority=3, tags=["sunny"], click=yahoo_link(t))


# ================================================================ weekly
def run_weekly(cfg, state):
    import yfinance as yf
    for st in cfg["stocks"]:
        t = st["ticker"]
        lines = []
        try:
            tk = yf.Ticker(t)
            info = tk.info or {}
            price = info.get("currentPrice") or info.get("regularMarketPrice")
            mcap = info.get("marketCap")
            fcf = info.get("freeCashflow")

            def num(k, fmt="{:.1f}"):
                v = info.get(k)
                return fmt.format(v) if isinstance(v, (int, float)) else "-"

            lines.append("📐 밸류에이션")
            lines.append(f"   주가 ${price:.2f} · 시가총액 {fmt_money(mcap) if mcap else '-'}" if price else "   주가 -")
            lines.append(f"   PER {num('trailingPE')} · 선행 PER {num('forwardPE')} · PBR {num('priceToBook')}")
            if fcf and mcap:
                lines.append(f"   FCF 수익률 {fcf / mcap * 100:.2f}% (FCF {fmt_money(fcf)})")
            lines.append(f"   매출성장 {num('revenueGrowth', '{:.0%}')} · 순이익률 {num('profitMargins', '{:.0%}')}")
            if info.get("targetMeanPrice"):
                lines.append(f"   애널리스트 평균 목표가 ${info['targetMeanPrice']:.2f} "
                             f"({info.get('numberOfAnalystOpinions', '?')}명, 의견 {info.get('recommendationKey', '-')})")

            fv = st.get("fair_value")
            if fv and price:
                lines.append(f"   내 적정가치 ${float(fv):.2f} 대비 현재가 {(price / float(fv) - 1) * 100:+.1f}%")
            else:
                lines.append("   ※ 적정가치 미설정 — watchlist.yml에 입력하시면 비교해 드립니다.")

            # 일정
            lines.append("")
            lines.append("🗓 일정")
            try:
                cal = tk.calendar or {}
                ed = cal.get("Earnings Date") if isinstance(cal, dict) else None
                if ed:
                    lines.append(f"   다음 실적 발표: {ed[0] if isinstance(ed, list) else ed}")
                exd = cal.get("Ex-Dividend Date") if isinstance(cal, dict) else None
                if exd:
                    lines.append(f"   배당락일: {exd}")
            except Exception:  # noqa: BLE001
                lines.append("   일정 조회 실패")
        except Exception as e:  # noqa: BLE001
            lines.append(f"밸류에이션 조회 실패 ({e.__class__.__name__})")

        # 투자 논리 점검
        lines.append("")
        thesis = st.get("thesis") or []
        if thesis:
            lines.append("✅ 투자 논리 점검 — 이번 주에도 유효한가요?")
            lines.extend(f"   {i}. {x}" for i, x in enumerate(thesis, 1))
        else:
            lines.append("✍️ 투자 논리 미작성 — watchlist.yml의 thesis에 매수 이유 3가지를 적어두세요.")

        notify(f"📊 {t} 주간 리포트 ({now_kst().strftime('%m/%d')})", "\n".join(lines),
               priority=3, tags=["bar_chart"], click=yahoo_link(t))


# ================================================================ main
def main():
    mode = (sys.argv[1] if len(sys.argv) > 1 else "realtime").lower()
    cfg = load_config()
    state = load_state()
    if not NTFY_TOPIC and not DRY_RUN:
        print("⚠️ NTFY_TOPIC 시크릿이 없습니다. 알림은 화면에만 출력됩니다.")

    if mode == "test":
        notify("🔔 알림 테스트", f"연결 성공! ({now_kst():%Y-%m-%d %H:%M} KST)\n"
               f"감시 종목: {', '.join(s['ticker'] for s in cfg['stocks'])}", priority=3, tags=["bell"])
    elif mode == "realtime":
        run_realtime(cfg, state)
        save_state(state)
    elif mode == "daily":
        run_daily(cfg, state)
    elif mode == "weekly":
        run_weekly(cfg, state)
    else:
        sys.exit(f"알 수 없는 모드: {mode}")


if __name__ == "__main__":
    main()
