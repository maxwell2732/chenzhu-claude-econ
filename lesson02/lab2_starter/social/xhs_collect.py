"""课堂版：小红书笔记评论采集（第 2 课）

在作者课题组试采脚本的基础上精简。你自己扫码登录；脚本点选排序（点不到时由你手动选）；脚本只读取浏览器里显示出来的内容，
不调用平台私有接口；遇到验证码或风控提示即停止，不绕过。默认 3 篇笔记，每篇 30 条一级评论。

    python xhs_collect.py --term 助农直播
    python xhs_collect.py --term 助农直播 --notes 10 --per-note 20 --replies

需要：pip install playwright && python -m playwright install chromium
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse

from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeout

from comment_collector import collect_comments
from search_collector import scroll_result_cards

# 登录状态存在项目文件夹之外，避免误提交
PROFILE_DIR = Path.home() / ".xhs_course_profile"
DELAY_MS = 5000          # 每次滚动之间至少 5 秒
MAX_TOTAL = 200          # 单次运行的评论总量上限


def is_note_url(url: str) -> bool:
    parsed = urlparse(url)
    return (
        parsed.scheme == "https"
        and (parsed.hostname or "").lower() in {"www.xiaohongshu.com", "xiaohongshu.com"}
        and parsed.username is None and parsed.password is None
        and parsed.port in (None, 443)
        and bool(re.fullmatch(r"/(explore|discovery/item|search_result)/[A-Za-z0-9]+/?", parsed.path))
    )


class LoginRequired(RuntimeError):
    pass


async def check_access_once(page) -> None:
    for selector in (".captcha-container", ".verify-container", "iframe[src*='captcha']"):
        for locator in await page.locator(selector).all():
            if await locator.is_visible():
                raise RuntimeError(f"Access restriction: visible verification ({selector})")
    body = await page.locator("body").inner_text(timeout=5000)
    for marker in ("安全验证", "请完成验证", "拖动滑块", "访问过于频繁", "访问频繁",
                   "访问受限", "访问异常", "请求频繁", "网络环境存在风险", "验证你不是机器人"):
        if marker in body:
            raise RuntimeError(f"Access restriction: {marker}")
    for selector in (".login-container", ".login-modal", ".login-mask"):
        for locator in await page.locator(selector).all():
            if await locator.is_visible():
                raise LoginRequired(f"Login required: {selector}")
    for marker in ("登录后查看", "登录后继续", "扫码登录", "手机号登录", "请先登录"):
        if marker in body:
            raise LoginRequired(f"Login required: {marker}")


async def check_access(page, wait_login: bool = True) -> None:
    deadline = asyncio.get_running_loop().time() + 900
    announced = False
    while True:
        try:
            await check_access_once(page)
            if announced:
                print("Manual login completed; continuing.", flush=True)
            return
        except LoginRequired:
            if not wait_login or asyncio.get_running_loop().time() >= deadline:
                raise
            if not announced:
                print("Waiting up to 15 minutes for manual QR login in Chromium.", flush=True)
                announced = True
            await page.wait_for_timeout(1000)


async def search_card_snapshot(page) -> dict:
    """Accept note cards inside the result feed, never arbitrary page anchors."""
    return await page.evaluate(r"""() => {
        const visible = el => el.getClientRects().length > 0 &&
            getComputedStyle(el).visibility !== 'hidden' && getComputedStyle(el).display !== 'none';
        const noteURL = href => {
            try { const u = new URL(href, location.href);
                return u.protocol === 'https:' && ['www.xiaohongshu.com','xiaohongshu.com'].includes(u.hostname) &&
                    /^\/(explore|discovery\/item|search_result)\/[A-Za-z0-9]+\/?$/.test(u.pathname);
            } catch { return false; }
        };
        const resultMain = document.querySelector('.search-layout__main');
        const excluded = el => {
            for (let p = el; p && p !== resultMain; p = p.parentElement) {
                if (p.matches('aside, [role="complementary"]')) return true;
                if (/(^|[\s_-])(ai|aigc|citation|reference|recommend|related|chat)(?=$|[\s_-])/i
                    .test(String(p.className) + ' ' + p.id)) return true;
            }
            return false;
        };
        const ancestors = el => {
            const chain = [];
            for (let p = el; p && chain.length < 7; p = p.parentElement)
                chain.push(p.tagName.toLowerCase() + (p.id ? '#'+p.id : '') + '.' + String(p.className).trim().replace(/\s+/g,'.'));
            return chain;
        };
        const nodes = [...document.querySelectorAll('section.note-item, div.note-item')];
        const cards = [], rejected = [];
        nodes.forEach((card, index) => {
            const feed = card.closest('.feeds-container, .search-feed, .search-result-list, [data-testid="search-results"]');
            const cover = card.querySelector('a.cover[href]');
            let reason = '';
            if (!visible(card)) reason = 'hidden';
            else if (resultMain && !resultMain.contains(card)) reason = 'outside_main_result_list';
            else if (excluded(card)) reason = 'ai_reference_or_sidebar';
            else if (!feed || !visible(feed)) reason = 'outside_result_feed';
            else if (!cover || !noteURL(cover.href)) reason = 'no_note_cover_link';
            const links = [...card.querySelectorAll('a[href]')].filter(a => noteURL(a.href));
            const ids = new Set(links.map(a => new URL(a.href).pathname.split('/').filter(Boolean).pop()));
            if (!reason && ids.size !== 1) reason = 'ambiguous_note_links';
            if (reason) { rejected.push({dom_index:index+1, reason}); return; }
            cards.push({href:cover.href, text:card.innerText.trim(), dom_index:index+1,
                card_selector:card.tagName.toLowerCase()+'.note-item', container_classes:String(feed.className),
                ancestors:ancestors(card)});
        });
        const noteAnchors = [...document.querySelectorAll('a[href]')].filter(a => visible(a) && noteURL(a.href));
        return {cards, rejected, detected_card_nodes:nodes.length, visible_note_anchors:noteAnchors.length,
            main_result_selector:resultMain ? '.search-layout__main' : 'legacy_feed',
            outside_card_note_anchors:noteAnchors.filter(a => !a.closest('section.note-item, div.note-item')).length,
            active_tabs:[...document.querySelectorAll('[aria-selected="true"], .search-type .active, .search-tab .active')]
                .filter(visible).map(el=>(el.innerText || '').trim()),
            filter_controls:[...document.querySelectorAll('[class*="filter"]')].filter(visible)
                .map(el=>({classes:String(el.className),text:(el.innerText || '').trim().slice(0,500)})).slice(0,20),
            anchor_ancestor_samples:cards.length ? [] : noteAnchors.slice(0,15).map(ancestors)};
    }""")


def candidate_cards(raw_cards: list[dict], source_url: str, term: str, limit: int) -> list[dict]:
    cards = []
    seen = set()
    timestamp = datetime.now(timezone.utc).isoformat()
    for card in raw_cards:
        url = urljoin(source_url, card["href"])
        if not is_note_url(url):
            continue
        note_id = urlparse(url).path.rstrip("/").split("/")[-1]
        if note_id in seen:
            continue
        seen.add(note_id)
        cards.append(dict(
            rank=len(cards) + 1,
            note_id=note_id,
            term=term,
            card_text=card["text"].replace("\n", " ")[:300],
            url=url,
            search_page=source_url,
            retrieved_at_utc=timestamp,
            card_dom_index=card["dom_index"],
            card_selector=card["card_selector"],
            container_classes=card["container_classes"],
        ))
        if len(cards) >= limit:
            break
    return cards


def search_page_term(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in {"www.xiaohongshu.com", "xiaohongshu.com"}:
        return ""
    if parsed.path.rstrip("/") not in {"/search_result", "/search_result_ai"}:
        return ""
    keyword = parse_qs(parsed.query).get("keyword", [""])[0]
    # The AI-search route currently percent-encodes the keyword twice.
    return unquote(keyword).strip()


async def wait_note_ready(page, wait_login=True, max_seconds=60):
    """Wait through slow document transitions; never reload or ignore access errors."""
    deadline = asyncio.get_running_loop().time() + max_seconds
    while True:
        try:
            await check_access(page, wait_login)
            await page.locator('#detail-desc:visible, #detail-title:visible, .note-content .date:visible').first.wait_for(timeout=5000)
            return
        except PlaywrightTimeout:
            if asyncio.get_running_loop().time() >= deadline:
                raise
            await page.wait_for_timeout(1000)


def key_of(href: str) -> str:
    """把评论者主页链接换成不可直接识别的短编号；不保存昵称和链接。"""
    m = re.search(r"/user/profile/([^/?#]+)", href or "")
    return hashlib.sha256(("lab2" + m.group(1)).encode()).hexdigest()[:12] if m else ""


DATE_RE = re.compile(r"(刚刚|\d+\s*分钟前|\d+\s*小时前|昨天(\s*\d{1,2}:\d{2})?|前天(\s*\d{1,2}:\d{2})?|"
                     r"\d+\s*天前|(\d{4}-)?\d{1,2}-\d{1,2})")


def date_only(raw: str) -> str:
    """只保留时间部分，丢掉页面上跟在后面的 IP 属地。"""
    m = DATE_RE.search(raw or "")
    return re.sub(r"(\d)\s+(分钟|小时|天)", r"\1\2", m.group(0)) if m else ""


ROWS_JS = r"""(els, known) => els.filter(el => !known.includes(el.id) && el.getClientRects().length).map(el => {
  const own = n => n.closest('.comment-item') === el;
  const pick = s => [...el.querySelectorAll(s)].filter(own);
  const text = s => (pick(s)[0]?.innerText || '').trim();
  return {
    comment_id: el.id || '',
    content: pick('.content').map(n => n.innerText.trim()).join('\n'),
    profile: (pick('.author a[href*="/user/profile/"], .author-wrapper a[href*="/user/profile/"], .avatar a[href*="/user/profile/"]')[0]?.href) || '',
    date_text: text('time, .date, .time, .comment-date'),
    likes: text('.like .count'),
    author_tag: pick('.author .tag, .author-wrapper .tag').some(n => n.innerText.trim() === '作者'),
    has_image: pick('.comment-picture img').length > 0,
    has_emoji: pick('.content img').length > 0,
    is_reply: el.classList.contains('comment-item-sub') || !!el.closest('.reply-container'),
  };
})"""


async def visible_text(page, text):
    for loc in await page.get_by_text(text, exact=True).all():
        if await loc.is_visible():
            return loc
    return None


async def first_cards(page):
    return [c["href"].split("?")[0] for c in (await search_card_snapshot(page))["cards"][:5]]


async def choose_sort(page, label: str, wait: int) -> str:
    """点“筛选”里的排序项；点不到就等你手动选，最后一次点击 wait 秒后继续。返回写进记录的说明。"""
    if label == "综合":
        return "综合（默认）"
    await page.wait_for_timeout(2000)
    before = await first_cards(page)
    try:
        button = await visible_text(page, "筛选")
        if button is None:
            raise RuntimeError("没有找到“筛选”")
        await button.hover()
        await page.wait_for_timeout(1000)
        option = await visible_text(page, label)
        if option is None:
            await button.click()
            await page.wait_for_timeout(1000)
            option = await visible_text(page, label)
        if option is None:
            raise RuntimeError(f"筛选面板里没有找到“{label}”")
        await option.click()
        await page.mouse.move(5, 5)
        print(f"已点选“{label}”，{wait} 秒后开始读取。", flush=True)
        await page.wait_for_timeout(wait * 1000)
        changed = before != await first_cards(page)
        note = f"脚本点选“{label}”，" + ("结果列表已变化" if changed else "结果列表没有变化，请核对是否生效")
    except (RuntimeError, PlaywrightTimeout) as exc:
        print(f"自动选排序没有成功（{exc}）。请手动选“{label}”，选好后 {wait} 秒开始。", flush=True)
        await page.evaluate("() => { window.__lastClick = 0; "
                            "document.addEventListener('click', () => window.__lastClick = Date.now(), true); }")
        clicked = False
        for _ in range(120):
            await page.wait_for_timeout(1000)
            if await page.evaluate("(s) => window.__lastClick > 0 && Date.now() - window.__lastClick >= s * 1000", wait):
                clicked = True
                break
        changed = before != await first_cards(page)
        note = ("手动选择" if clicked else "等待超时，可能仍是默认排序") + ("，结果列表已变化" if changed else "，结果列表没有变化，请核对")
    print("排序：" + note, flush=True)
    return note


def parse_likes(text: str):
    if text == "赞":
        return 0
    return int(text) if text.isdigit() else text


def make_reader(replies: bool):
    async def read_rows(page, note_id, now, skip_ids=None):
        raw = await page.locator(".comments-container .comment-item").evaluate_all(ROWS_JS, list(skip_ids or []))
        rows = []
        for r in raw:
            if r["is_reply"] and not replies:
                continue
            rows.append(dict(
                note_id=note_id, comment_id=r["comment_id"], user_key=key_of(r["profile"]),
                comment_text=r["content"].strip(), comment_time_raw=date_only(r["date_text"]),
                likes=parse_likes(r["likes"]), is_author_reply=r["author_tag"],
                is_reply=r["is_reply"], has_image=r["has_image"], has_emoji=r["has_emoji"],
                collected_at=datetime.fromisoformat(now).astimezone().isoformat(),  # 本地时间
                content=r["content"].strip(), position=0))
        return rows
    return read_rows


def term_of(url: str) -> str:
    u = urlparse(url)
    if u.path.rstrip("/") not in ("/search_result", "/search_result_ai"):
        return ""
    k = parse_qs(u.query).get("keyword", [""])[0]
    return unquote(k).strip()


def to_cards(raw_cards, source_url, term, limit):
    cards = []
    for c in raw_cards:
        url = urljoin(source_url, c["href"])
        if is_note_url(url):
            cards.append(dict(note_id=urlparse(url).path.rstrip("/").split("/")[-1], url=url))
    return cards


async def first_text(page, selector):
    for loc in await page.locator(selector).all():
        if await loc.is_visible():
            return (await loc.inner_text()).strip()
    return ""


async def run(args, context) -> None:
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    raw_path = Path("data/raw") / f"xhs_{stamp}.json"
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    records, notes_log, stop = [], [], "完成"

    def save_raw(extra=()):
        if not records and not extra:
            return
        temp = raw_path.with_suffix(".tmp")
        data = [{k: v for k, v in r.items() if k not in ("content", "position")} for r in [*records, *extra]]
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(raw_path)

    sort_note = "未执行到排序这一步"
    page = context.pages[0] if context.pages else await context.new_page()
    try:
        await page.goto("https://www.xiaohongshu.com/explore", wait_until="domcontentloaded")
        print("如果页面要求登录，请在打开的浏览器里扫码（最多等 15 分钟）。", flush=True)
        await page.wait_for_timeout(3000)
        await check_access(page)
        await page.goto(f"https://www.xiaohongshu.com/search_result?keyword={quote(args.term)}",
                        wait_until="domcontentloaded")
        await check_access(page)
        matches = [p for p in context.pages if term_of(p.url) == args.term]
        if not matches:
            raise RuntimeError("没有找到该关键词的搜索结果页")
        page = matches[-1]
        sort_note = await choose_sort(page, args.sort, args.wait)
        await check_access(page)

        cards, state = await scroll_result_cards(
            page, args.term, args.notes, search_card_snapshot, to_cards, check_access, term_of,
            lambda *a: None, max_seconds=180, idle_rounds=4, delay_ms=DELAY_MS)
        print(f"读到 {len(cards)} 篇笔记链接（{state['stop_reason']}）", flush=True)
        if not cards:
            raise RuntimeError("没有读到笔记卡片：" + state.get("detail", state["stop_reason"]))

        for i, card in enumerate(cards, 1):
            room = min(args.per_note, MAX_TOTAL - len(records))
            if room <= 0:
                stop = f"达到总量上限 {MAX_TOTAL}"
                break
            await page.wait_for_timeout(DELAY_MS)
            print(f"[{i}/{len(cards)}] 打开笔记 {card['note_id']}", flush=True)
            await page.goto(card["url"], wait_until="domcontentloaded")
            await wait_note_ready(page)
            await page.wait_for_timeout(3000)
            title = await first_text(page, "#detail-title")
            if not title:
                desc = " ".join((await first_text(page, "#detail-desc")).split())
                title = f"（无标题）{desc[:30]}"
            note_time = date_only(await first_text(page, ".note-content .date"))

            def checkpoint(rows, _state):
                save_raw([dict(r, note_title=title, note_time=note_time) for r in rows[:room]])

            rows, cov = await collect_comments(
                page, card["note_id"], make_reader(args.replies), check_access, checkpoint,
                max_seconds=args.seconds, delay_ms=DELAY_MS,
                max_records=room, expand_replies=args.replies)
            rows = rows[:room]
            records.extend(dict(r, note_title=title, note_time=note_time) for r in rows)
            save_raw()
            notes_log.append((card["note_id"], title, cov["displayed_comment_total"], len(rows),
                              cov["comment_stop_reason"]))
            print(f"    页面显示 {cov['displayed_comment_total'] or '?'} 条，采到 {len(rows)} 条，"
                  f"停止原因：{cov['comment_stop_reason']}", flush=True)
            if cov["comment_stop_reason"] == "access_or_page_error":
                stop = "访问或页面错误：" + cov["comment_collection_error"]
                break
    except Exception as exc:
        stop = f"中止：{type(exc).__name__}: {str(exc)[:300]}"
    finally:
        save_raw()
        lines = [f"# 采集记录 {stamp}", "",
                 f"- 关键词：{args.term}",
                 f"- 排序：{sort_note}",
                 f"- 计划：{args.notes} 篇，每篇至多 {args.per_note} 条，{'含' if args.replies else '不含'}回复",
                 f"- 实际：{len(notes_log)} 篇，{len(records)} 条；原始文件 {raw_path if records else '无'}",
                 f"- 结束状态：{stop}", "",
                 "| 笔记 ID | 标题 | 页面显示评论数 | 采到 | 停止原因 |", "| --- | --- | --- | --- | --- |"]
        lines += [f"| {a} | {b.replace('|', ' ')} | {c or '?'} | {d} | {e} |" for a, b, c, d, e in notes_log]
        Path("COLLECTION_LOG.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"\n结束状态：{stop}\n共 {len(records)} 条评论 → {raw_path if records else '（未写原始文件）'}\n记录见 COLLECTION_LOG.md", flush=True)


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="课堂版小红书评论采集")
    p.add_argument("--term", required=True, help="搜索关键词")
    p.add_argument("--notes", type=int, default=3, help="笔记篇数（上限 10）")
    p.add_argument("--per-note", type=int, default=30, help="每篇评论条数")
    p.add_argument("--replies", action="store_true", help="同时展开并采集回复")
    p.add_argument("--sort", default="最多评论", help="排序：最多评论 / 最多点赞 / 最新 / 综合")
    p.add_argument("--wait", type=int, default=10, help="选好排序后等待的秒数")
    p.add_argument("--seconds", type=int, default=180, help="每篇最长滚动时间")
    a = p.parse_args(argv)
    a.notes = max(1, min(a.notes, 10))
    return a


async def main() -> None:
    args = parse_args()
    async with async_playwright() as pw:
        context = await pw.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR), headless=False, locale="zh-CN")
        try:
            await run(args, context)
        finally:
            await context.close()


if __name__ == "__main__":
    asyncio.run(main())
