import os
import re
import asyncio
import json
import sys
from html import escape
from pathlib import Path
from urllib.parse import urlparse, parse_qs
import requests
from bs4 import BeautifulSoup
import anthropic
from telegram import Update
from telegram.error import BadRequest
from telegram.ext import Application, MessageHandler, filters, ContextTypes

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}

ARTICLE_SELECTORS = [
    "#article-body-content", ".news_cnt_detail_wrap", ".detail_editor", ".conPost",
    "#dic_area", "#articleBodyContents", "#articeBody", "#articleBody",
    ".article_body", ".news_body", "#newsct_article", "article",
    ".article-body", "#article_content", ".article-content",
    "#article-view-content-div", ".article_txt", ".view_text"
]

class ArticleUnavailable(ValueError):
    pass


def article_candidates(url):
    candidates = [url]
    parsed = urlparse(url)
    if parsed.hostname in ('www.businesspost.co.kr', 'businesspost.co.kr', 'm.businesspost.co.kr'):
        number = parse_qs(parsed.query).get('num', [''])[0]
        if number.isdigit():
            candidates += [f'https://www.businesspost.co.kr/BP?command=article_view&num={number}',
                           f'https://m.businesspost.co.kr/BP?command=mobile_view&num={number}']
    return list(dict.fromkeys(candidates))


def fetch_article(url):
    for candidate in article_candidates(url):
        try:
            return fetch_article_page(candidate)
        except (requests.RequestException, ArticleUnavailable) as exc:
            print(f"Article fetch failed: {urlparse(candidate).hostname} ({type(exc).__name__})")
    raise ArticleUnavailable('No readable article body')


def fetch_article_page(url):
    res = requests.get(url, headers=HEADERS, timeout=10)
    res.raise_for_status()
    res.encoding = "utf-8"
    soup = BeautifulSoup(res.text, "html.parser")
    page_title = soup.title.get_text(' ', strip=True).casefold() if soup.title else ''
    page_text = soup.get_text(' ', strip=True).casefold()
    if any(marker in page_title for marker in ('403', 'access denied', 'request blocked', 'just a moment')) or (
        'the request could not be satisfied' in page_text and 'cloudfront' in page_text
    ):
        raise ArticleUnavailable('Access error page')

    og_title = soup.find("meta", property="og:title")
    title = og_title["content"].strip() if og_title and og_title.get("content") else ""

    for tag in soup(["script", "style", "header", "footer", "nav", "aside", "iframe"]):
        tag.decompose()

    content_el = None
    for sel in ARTICLE_SELECTORS:
        content_el = soup.select_one(sel)
        if content_el:
            break

    if content_el is None:
        raise ArticleUnavailable('Article body not found')
    text = content_el.get_text(separator=" ", strip=True)
    text = re.sub(r'\S+@\S+\.\S+', '', text)
    text = re.sub(r'\[.*?기자.*?\]', '', text)
    text = re.sub(r'[가-힣]+ 기자', '', text)
    text = re.sub(r'[가-힣]+ 특파원', '', text)
    text = re.sub(r'©.*?(?=\s)', '', text)
    text = re.sub(r'무단\s*전재.*?(?=\s)', '', text)
    text = re.sub(r'\s+', ' ', text).strip()

    if len(text) < 100:
        raise ArticleUnavailable('Article body too short')
    return title, text[:3000]

def summarize(title, body, url):
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY, timeout=40, max_retries=1)

    prompt = f"""다음 기사를 읽고 아래 형식으로만 출력해. 다른 설명 없이 형식 그대로만.

규칙:
- 핵심 키워드는 2개 이내로 작성
- 핵심 내용은 3~5개. 정보가 적으면 더 적게 쓰고 개수를 채우기 위해 반복하지 않기
- 중요한 기업 이벤트를 먼저 쓰고 수치·일정·계약 상대방은 원문대로 유지
- 각 항목은 짧고 자연스러운 한국어 문장으로 작성. 과장·투자 권유·원문에 없는 해석 금지
- 기사에 담긴 전망이나 주장은 발표 주체를 밝혀 확정 사실과 구분
- HTML은 <b>만 사용하고 본문 속 &, <, >는 각각 &amp;, &lt;, &gt;로 이스케이프
- 마크다운 코드 블록이나 별표 강조는 사용하지 않기
- 번호 사이 빈 줄 한 칸씩

제목: {title}
본문: {body}

=== 출력 형식 (HTML, 이 형식 그대로) ===
🔜 <b>{title}</b>

핵심 키워드 · 키워드1, 키워드2

<b>주요 내용</b>
1. 가장 중요한 기업 이벤트와 핵심 수치.

2. 구체적인 내용과 배경.

3. 원문에서 확인되는 일정이나 후속 계획.
(원문에 근거가 있는 항목만 출력하고 이 안내 문장은 생략)"""

    msg = client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=800,
        messages=[{"role": "user", "content": prompt}]
    )
    return msg.content[0].text.strip() + "\n\n" + escape(url)


def article_reply(title, body, url):
    if ANTHROPIC_API_KEY:
        try:
            return summarize(title, body, url), "model"
        except anthropic.APIError as exc:
            print(f"Summary provider unavailable: {type(exc).__name__}", flush=True)
    sentences = re.split(r'(?<=[.!?。])\s+', body.strip())
    excerpt = " ".join(sentences[:2])[:350]
    return f"<b>{escape(title or '기사')}</b>\n\n원문 발췌\n{escape(excerpt)}\n\n{escape(url)}", "excerpt"


def check_summary():
    records = json.loads((Path(__file__).resolve().parents[2] / 'data/hourly_sent_articles.json').read_bytes())
    urls = [row['url'] for row in reversed(records) if urlparse(row['url']).hostname == 'n.news.naver.com']
    for url in urls[:5]:
        try:
            title, body = fetch_article(url)
        except ArticleUnavailable:
            continue
        result, mode = article_reply(title, body, url)
        if not result.strip() or escape(url) not in result:
            raise RuntimeError("Article reply incomplete")
        print(f"SUMMARY_CHECK={mode}", flush=True)
        return
    raise RuntimeError("Recent public articles unavailable")

async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text or ""
    urls = re.findall(r'https?://[^\s]+', text)
    if not urls:
        return

    status = await update.message.reply_text("기사의 핵심 내용을 정리하고 있습니다.")
    try:
        title, body = await asyncio.to_thread(fetch_article, urls[0])
        if not title and not body:
            await status.edit_text("기사 본문을 불러오지 못했습니다. 원문 링크가 열리는지 확인해 주세요.")
            return
        result, _ = await asyncio.to_thread(article_reply, title, body, urls[0])
        try:
            await status.edit_text(result, parse_mode="HTML", disable_web_page_preview=True)
        except BadRequest as exc:
            if 'parse entities' not in str(exc).lower():
                raise
            await status.edit_text(BeautifulSoup(result, 'html.parser').get_text(), disable_web_page_preview=True)
    except ArticleUnavailable:
        await status.edit_text(
            '이 기사는 현재 자동 요약이 어려워 원문 링크로 안내드립니다.\n\n' + escape(urls[0]),
            parse_mode="HTML", disable_web_page_preview=True)
    except Exception as e:
        print(f"링크 요약 실패: {type(e).__name__}")
        await status.edit_text("기사 요약을 완료하지 못했습니다. 잠시 후 링크를 다시 보내 주세요.")

def main():
    app = Application.builder().token(os.environ["TELEGRAM_BOT_TOKEN"]).build()
    app.add_handler(MessageHandler(filters.TEXT & filters.Regex(r'https?://'), on_message))
    print("링크 요약 봇 실행 중...")
    app.run_polling()

if __name__ == "__main__":
    if sys.argv[1:] == ["--check-summary"]:
        check_summary()
    else:
        main()
