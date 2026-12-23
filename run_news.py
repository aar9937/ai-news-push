import os
from pathlib import Path

p = Path('main.py')
s = p.read_text(encoding='utf-8')
run_mode = (os.getenv('RUN_MODE') or 'digest').strip().lower()

# Repair Google News RSS summary extraction.
s = s.replace(
    'summary=summary,\n            link=getattr(entry, "link", ""),',
    'summary=clean_text(getattr(entry, "summary", "")),\n            link=getattr(entry, "link", ""),',
    1,
)

# Do not drop relevant articles solely due to a fixed AI score cutoff.
s = s.replace(
    '        if int(a.get("score", 0)) >= min_score\n        and a.get("applicability") != "LOW"',
    '        if a.get("applicability") != "LOW"',
    1,
)
s = s.replace(
    '        f"{badge} <b>중요도 {score}</b> · {app}",\n',
    '',
    1,
)

old_loader = '''def load_topics():
    topics = load_json(CONFIG_FILE, [])
    if not isinstance(topics, list) or not topics:
        raise ValueError("topics.json에 주제가 없습니다.")
    return topics'''
new_loader = '''def load_topics():
    topics = load_json(CONFIG_FILE, [])
    if not isinstance(topics, list) or not topics:
        raise ValueError("topics.json에 주제가 없습니다.")
    extra_topics = load_json("extra_topics.json", [])
    if isinstance(extra_topics, list):
        topics.extend(extra_topics)
    if RUN_MODE == "manual":
        for topic in topics:
            topic["lookback_hours"] = 720
    return topics'''
if old_loader in s:
    s = s.replace(old_loader, new_loader, 1)

# Broaden future-industry search discovery.
needle = '    encoded = urllib.parse.quote(term)\n    url = (\n        f"https://news.google.com/rss/search?q={encoded}"'
replacement = '''    discovery_term = term
    broad_future_terms = (
        "유망기업", "미래산업", "스타트업", "로보틱스", "AI반도체",
        "인공지능 기업", "피지컬 AI", "Physical AI", "투자 협업",
    )
    if any(k.lower() in term.lower() for k in broad_future_terms):
        discovery_term = f"{term} OR 선정 OR 투자 OR 협업 OR 사업화"
    encoded = urllib.parse.quote(discovery_term)
    url = (
        f"https://news.google.com/rss/search?q={encoded}"'''
if needle in s:
    s = s.replace(needle, replacement, 1)

# Naver official API Hub first; if its credentials are missing/invalid or the
# endpoint errors, fall back to Naver's public news RSS search feed.
start = s.find('def fetch_naver_news(')
end = s.find('\ndef fetch_official_feed(', start)
if start >= 0 and end > start:
    naver_func = '''def fetch_naver_news(term, lookback_hours, sent_fingerprints, sent_titles):
    cutoff = datetime.now(KST) - timedelta(hours=lookback_hours)
    results = []
    items = []
    if NAVER_CLIENT_ID and NAVER_CLIENT_SECRET:
        try:
            headers = {"X-NCP-APIGW-API-KEY-ID": NAVER_CLIENT_ID, "X-NCP-APIGW-API-KEY": NAVER_CLIENT_SECRET}
            params = {"query": term, "display": min(100, max(10, ARTICLES_PER_SEARCH_TERM * 5)), "sort": "date"}
            response = requests.get("https://naverapihub.apigw.ntruss.com/search/v1/news", headers=headers, params=params, timeout=20)
            response.raise_for_status()
            items = response.json().get("items", [])
            print(f"    Naver API HUB {term}: {len(items)} raw")
        except Exception as exc:
            print(f"    [Naver API HUB 실패, RSS 대체] {term}: {exc}")
    if not items:
        try:
            response = requests.get("https://newssearch.naver.com/search.naver", params={"where": "rss", "query": term}, headers={"User-Agent": "Mozilla/5.0 (compatible; NewsBot/1.0)"}, timeout=20)
            response.raise_for_status()
            parsed = feedparser.parse(response.content)
            for entry in parsed.entries:
                items.append({"title": getattr(entry, "title", ""), "description": getattr(entry, "summary", ""), "originallink": getattr(entry, "link", ""), "link": getattr(entry, "link", ""), "pubDate": getattr(entry, "published", ""), "_published_parsed": getattr(entry, "published_parsed", None)})
            print(f"    Naver RSS {term}: {len(items)} raw")
        except Exception as exc:
            print(f"    [Naver RSS 실패] {term}: {exc}")
            return []
    for item in items:
        title = clean_text(item.get("title", ""))
        if not title or is_blocked_title(title) or candidate_is_old_duplicate(title, sent_fingerprints, sent_titles):
            continue
        published_dt = None
        try:
            parsed = item.get("_published_parsed")
            if parsed:
                published_dt = datetime(*parsed[:6], tzinfo=ZoneInfo("UTC")).astimezone(KST)
            elif item.get("pubDate"):
                published_dt = parsedate_to_datetime(item.get("pubDate", "")).astimezone(KST)
        except Exception:
            pass
        if published_dt and published_dt < cutoff:
            continue
        link = item.get("originallink") or item.get("link") or ""
        domain = urlparse(link).netloc.replace("www.", "")
        results.append(make_article(title=title, source=domain or "네이버 뉴스", summary=item.get("description", ""), link=link, published_dt=published_dt, matched_term=term, source_type="naver_news", is_official=False))
        if len(results) >= ARTICLES_PER_SEARCH_TERM:
            break
    return results
'''
    s = s[:start] + naver_func + s[end:]

# Deterministic relevance gates: broad RSS searches are discovery only. An
# article must also satisfy the concrete intent of its category before send.
score_start = s.find('def score_articles(')
score_end = s.find('\ndef score_badge(', score_start)
if score_start >= 0 and score_end > score_start:
    deterministic_score = '''def score_articles(topic, articles, profile):
    if not articles:
        return []
    result = []
    seen = set()
    topic_name = clean_text(topic.get("name", ""))
    postal_topic = "한국우편사업진흥원" in topic_name
    relocation_words = ("지방이전", "지방 이전", "공공기관 이전", "2차 공공기관", "이전 대상", "이전 후보", "혁신도시", "본사 이전", "기관 이전")

    # Category-specific hard gates. This prevents a search keyword that merely
    # appears incidentally in an unrelated story from reaching Telegram.
    market_down_topic = "급락·시장기회" in topic_name
    deposit_topic = "예금·적금·금리" in topic_name
    local_topic = "송도·인천" in topic_name
    event_topic = "행사·축제·공연" in topic_name
    down_words = ("급락", "폭락", "하락", "급변", "낙폭")
    market_assets = ("원달러", "환율", "달러", "엔화", "금값", "금 가격", "코스피", "코스닥", "나스닥", "s&p", "비트코인", "가상자산", "유가", "wti")
    deposit_words = ("예금", "적금", "특판", "우대금리", "수신금리", "예적금")
    local_places = ("인천", "송도", "연수구", "미추홀구", "남동구", "부평구", "계양구", "서구", "청라", "영종", "부천", "중동")
    local_impacts = ("gtx", "지하철", "철도", "버스", "도로", "개통", "교통", "개발", "착공", "준공", "역세권", "공공시설", "생활정책", "지원", "임차", "주거", "주택", "재개발", "재건축")
    event_places = ("인천", "서울", "경기", "고양", "일산", "수원", "부천", "김포", "파주", "성남", "용인", "안양", "군포", "과천", "광명", "하남")
    event_words = ("축제", "드론쇼", "불꽃", "공연", "페스티벌", "행사")

    for article in articles:
        title = clean_text(article.get("title", ""))
        summary = clean_text(article.get("summary", article.get("description", "")))
        link = article.get("link", "")
        key = (title.lower().strip(), link.split("?")[0])
        if not title or key in seen or is_blocked_title(title):
            continue
        seen.add(key)
        raw_text = title + " " + summary
        text_blob = raw_text.lower()
        # User preference: exclude baseball news, including Doosan Bears.
        if any(term in text_blob for term in ("두산베어스", "두산 베어스", "doosan bears", "프로야구", "kbo리그", "kbo 리그", "야구선수", "야구 경기", "야구 경기", "야구단")):
            continue
        if any(x in text_blob for x in ("광고", "협찬", "체험단", "구인구직", "채용공고")):
            continue
        # Exclude relationship gossip, TV-recap and private-life sensational stories.
        if any(x in title.lower() for x in ("연애", "남친", "여친", "불륜", "유산까지", "국제결혼 준비", "사건반장", "이별 통보", "결혼 폭로")):
            continue
        # Promote substantive local projects with a confirmed date, budget,
        # capacity or measurable regional impact.
        local_project_terms = ("불꽃축제", "공항 확장", "터미널 확장", "철도 개통", "역세권 개발", "재개발", "재건축", "산업단지 조성")
        local_project_facts = ("사업비", "억원", "개최", "착공", "개통", "수용 능력", "관람석", "투자")
        if any(x in title.lower() for x in local_project_terms) and any(x in raw_text for x in local_project_facts):
            article["_priority_local_project"] = True
        headline = title.lower()
        if any(x in headline for x in ("성과공유회", "성과 공유회", "성과보고회", "성과 보고회", "우수사례 발표", "시상식", "대상 수상", "최우수상", "방문객 몰려", "김광규")):
            continue
        if "부동산" in topic_name:
            policy = ("대출규제", "대출 규제", "주택담보대출", "주담대", "dsr", "ltv", "dti", "전세대출", "특례대출", "디딤돌", "버팀목", "양도세", "취득세", "토지거래허가", "규제지역", "주택공급", "임대차보호법", "가계부채", "조정대상지역", "투기과열지구", "계약갱신청구권")
            places = local_places + ("서울", "금정역", "군포", "수도권")
            facts = ("실거래", "거래량", "매매가격", "아파트값", "집값", "분양가", "청약", "정비구역", "재개발", "재건축", "gtx", "착공", "개통", "입주물량", "전셋값")
            if any(x in headline for x in ("연예인", "배우", "가수", "방송인", "유튜버", "산 이유", "집 공개", "집에 울던")):
                continue
            if not (any(x in headline for x in policy) or (any(x in headline for x in places) and any(x in headline for x in facts))):
                continue
        if "유망기업·미래산업 기회" in topic_name or "미래산업·유망기술" in topic_name:
            if any(x in headline for x in ("성과공유", "성과 공유", "협의체 출범", "스타트업 발굴", "스타트업 투자 확대", "혁신기술 협업 확대", "업무협약", "네트워킹", "간담회", "스타트업 지원", "스타트업 선정")):
                continue
            concrete = ("실적", "매출", "영업이익", "주가 급등", "주가 상승", "수주", "상용화", "양산", "투자 확정", "투자 결정", "공장 착공", "허가", "승인", "계약 체결", "수요 급증")
            if not any(x in headline for x in concrete):
                continue
        if event_topic and any(x in headline for x in ("성료", "폐막", "매출", "방문객", "수상", "성과")):
            continue
        if postal_topic:
            if "한국우편사업진흥원" not in raw_text or not any(word in raw_text for word in relocation_words):
                continue
        if market_down_topic:
            if not ((any(x in text_blob for x in down_words) and any(x in text_blob for x in market_assets)) or (any(x in headline for x in ("엔비디아", "nvidia")) and any(x in headline for x in ("급등", "상승", "실적", "수주")))):
                continue
        if deposit_topic:
            # General central-bank/bond/stock-market rate commentary is not an
            # actionable deposit/savings item.
            if not any(x in text_blob for x in deposit_words):
                continue
        if local_topic:
            # A local name alone is insufficient (e.g. an unrelated traffic
            # safety ceremony). Require a concrete resident-impact subject too.
            if not any(x in text_blob for x in local_places) or not any(x in text_blob for x in local_impacts):
                continue
            if any(x in text_blob for x in ("교통사고 예방 캠페인", "어린이보호구역 캠페인", "업무협약식", "기관장 동정")):
                continue
        if event_topic:
            # Only actual upcoming/current 수도권 events; an article merely
            # mentioning '축제' elsewhere or a corporate sponsorship is noise.
            if not any(x in text_blob for x in event_places) or not any(x in text_blob for x in event_words):
                continue
            if any(x in text_blob for x in ("la한인", "미국 로스앤젤레스", "후원사로 참여", "임직원", "판로", "수출")):
                continue

        enriched = article.copy()
        enriched.update({"score": 60, "urgency": "NORMAL", "applicability": "GENERAL", "ai_summary": summary[:160] if summary else title, "why": "제목·기사 요약 및 주제 일치 기준 자동 선별", "action": ""})
        result.append(enriched)
    return result
'''
    s = s[:score_start] + deterministic_score + s[score_end:]

# Remove Gemini configuration and prevent accidental API invocation.
s = s.replace('GEMINI_API_KEY', 'GEMINI_API_KEY_DISABLED')
if run_mode == 'manual':
    s = s.replace('HISTORY_DAYS = 7', 'HISTORY_DAYS = 30', 1)

p.write_text(s, encoding='utf-8')
code = compile(s, 'main.py', 'exec')
exec(code, {'__name__': '__main__', '__file__': 'main.py'})
