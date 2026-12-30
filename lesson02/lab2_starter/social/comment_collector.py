"""Rendered-DOM-only progressive comment collection; no private API calls."""
import asyncio
import hashlib
import json
from datetime import datetime, timezone
from playwright.async_api import TimeoutError as PlaywrightTimeout

COMMENT_EXTRA_COLUMNS = ["parent_comment_id", "is_reply", "content_type", "media_urls", "first_observed_at_utc"]
COVERAGE_COLUMNS = ["displayed_comment_total", "comment_coverage_percent", "comment_stop_reason",
                    "comment_rounds", "comment_end_marker", "comment_unexpanded_controls",
                    "comment_collection_error"]

# Only known reply controls in the comment tree; never generic 'reply' buttons.
CONTROL_SELECTOR = '.comments-container .reply-container .show-more'
LAYOUT_JS = r"""() => {
    const root = [...document.querySelectorAll('.comments-container')].find(e => e.getClientRects().length);
    if (!root) {
        const empty = [...document.querySelectorAll('#noteContainer .comments-el .no-comments .no-comments-text')]
            .some(e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden' && e.innerText.trim());
        return {found:false, empty, total:'', end:empty, controls:[], bottom:empty};
    }
    let scroller = root;
    while (scroller && !(scroller.clientHeight > 0 && /auto|scroll/.test(getComputedStyle(scroller).overflowY)))
        scroller = scroller.parentElement;
    const rect = scroller?.getBoundingClientRect();
    const controls = [...root.querySelectorAll('.reply-container .show-more')]
      .filter(e => e.getClientRects().length && /^(展开|查看更多|加载更多).*回复/.test((e.innerText||'').trim()))
      .map(e => {const r=e.getBoundingClientRect(); return {
        key:(e.closest('.parent-comment')?.querySelector('.comment-item')?.id || '') + '|' + e.innerText.trim(),
        in_view: !!rect && r.top >= rect.top && r.bottom <= rect.bottom,
        text:e.innerText.trim(), index:[...document.querySelectorAll('.comments-container .reply-container .show-more')].indexOf(e)};});
    const totalText = root.querySelector('.total')?.innerText || '';
    const match = totalText.replace(/,/g,'').match(/共\s*(\d+)\s*条评论/);
    const end = [...root.querySelectorAll('*')].some(e => !e.children.length && !e.closest('.comment-item') &&
        e.getClientRects().length && /^(?:-\s*)?THE END(?:\s*-)?$|^没有更多(?:评论)?了?$|^暂无评论$/.test((e.innerText||'').trim()));
    if(scroller) scroller.setAttribute('data-pilot-comment-scroll','true');
    return {found:true, scroller:!!scroller, total:match ? Number(match[1]) : '', end, controls,
        top:scroller?.scrollTop || 0, height:scroller?.scrollHeight || 0,
        bottom:scroller ? scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight-3 : true};
}"""


async def collect_comments(page, note_id, read_rows, check_access, checkpoint,
                           mode='all', max_seconds=1800, idle_rounds=8, delay_ms=1500,
                           resume_controller=None, max_records=None, expand_replies=True):
    """Return accumulated rows plus honest coverage; save after every observation.

    An end marker is evidence about this web view, not proof of all platform comments.
    Failed controls get at most three attempts per observed population size.
    """
    records = {}
    attempts = {}
    started = asyncio.get_running_loop().time()
    idle = 0
    last_progress = None
    state = dict(displayed_comment_total='', comment_coverage_percent='', comment_stop_reason='running',
                 comment_rounds=0, comment_end_marker=False, comment_unexpanded_controls=0,
                 comment_collection_error='')

    def save():
        total = state['displayed_comment_total']
        state['comment_coverage_percent'] = round(100*len(records)/total, 2) if total else ''
        saved_state = dict(state)
        if resume_controller:
            saved_state['_resume'] = resume_controller.metadata()
        checkpoint(list(records.values()), saved_state)

    try:
        if resume_controller:
            await resume_controller.start()
        while True:
            await check_access(page)
            if resume_controller:
                await resume_controller.verify_document()
            now = datetime.now(timezone.utc).isoformat()
            for row in await read_rows(page, note_id, now, skip_ids=[r['comment_id'] for r in records.values() if r['comment_id']]):
                # IDs are authoritative. Fallback dedup is flagged by the empty ID.
                key = row['comment_id'] or 'fallback:' + hashlib.sha256(json.dumps(
                    [row.get(k) for k in ('comment_author_id', 'content', 'comment_published_text',
                                         'parent_comment_id', 'media_urls')], ensure_ascii=False).encode()).hexdigest()
                if key not in records:
                    row['position'] = len(records)+1
                    records[key] = row
                else:
                    old = records[key]
                    for name, value in row.items():
                        if name not in ('position', 'first_observed_at_utc') and value not in ('', '[]', None):
                            old[name] = value
            layout = await page.evaluate(LAYOUT_JS)
            if not expand_replies:
                layout['controls'] = []
            state.update(displayed_comment_total=layout['total'], comment_end_marker=layout['end'],
                         comment_unexpanded_controls=len(layout['controls']))
            state['comment_rounds'] += 1
            if resume_controller:
                resume_controller.bookmark = await resume_controller.capture()
            progress = (len(records), layout.get('top'), layout.get('height'))
            idle = idle+1 if progress == last_progress else 0
            last_progress = progress
            save()
            if state['comment_rounds'] == 1 or state['comment_rounds'] % 10 == 0:
                print(f"  comments={len(records)}/{layout['total'] or '?'} round={state['comment_rounds']}", flush=True)
            if mode == 'snapshot':
                state['comment_stop_reason'] = 'snapshot_only'
                break
            if max_records and len(records) >= max_records:
                state['comment_stop_reason'] = 'requested_limit_reached'
                break
            if layout.get('empty'):
                state['comment_stop_reason'] = 'page_empty_observed'
                break
            if not layout['found']:
                state['comment_stop_reason'] = 'comment_container_not_found'
                break
            if layout['end'] and layout['bottom'] and not layout['controls'] and idle >= 2:
                state['comment_stop_reason'] = 'page_end_observed'
                break
            action = resume_controller.take_request() if resume_controller else None
            if action == 'stop':
                state.update(comment_stop_reason='user_stopped', comment_collection_error='Stopped by user; do not advance batch')
                break
            budget_reached = max_seconds and asyncio.get_running_loop().time()-started >= max_seconds
            if action == 'pause' or budget_reached:
                if not resume_controller:
                    state['comment_stop_reason'] = 'time_budget_reached'
                    break
                state['comment_stop_reason'] = 'paused_budget' if budget_reached else 'paused_user'
                if not await resume_controller.pause(save, check_access):
                    state.update(comment_stop_reason='user_stopped', comment_collection_error='Stopped by user; do not advance batch')
                    break
                state['comment_stop_reason'] = 'running'
                started = asyncio.get_running_loop().time()
                idle, last_progress = 0, None
                continue
            if idle >= idle_rounds:
                state['comment_stop_reason'] = 'no_progress_not_proven_complete'
                break
            controls = [c for c in layout['controls'] if attempts.get((c['key'], len(records)), 0) < 3]
            control = next((c for c in controls if c['in_view']), None)
            if control is None and layout['bottom'] and controls:
                control = controls[0]
            if control:
                key = (control['key'], len(records))
                attempts[key] = attempts.get(key, 0)+1
                button = page.locator(CONTROL_SELECTOR).nth(control['index'])
                try:
                    await button.scroll_into_view_if_needed(timeout=5000)
                    await check_access(page)
                    await button.click(timeout=5000)
                except PlaywrightTimeout:
                    # Virtual lists may replace a reply control after the layout
                    # snapshot. Re-observe this document; never reload/replay it.
                    await check_access(page)
                    if resume_controller:
                        await resume_controller.verify_document()
                    print('Reply control timeout; access checked, re-observing the same document.',flush=True)
            elif layout.get('scroller'):
                await page.locator('[data-pilot-comment-scroll="true"]').evaluate(
                    '(el) => el.scrollBy(0, Math.max(120, el.clientHeight * 0.75))')
            else:
                state['comment_stop_reason'] = 'comment_scroller_not_found'
                break
            await page.wait_for_timeout(delay_ms)
    except Exception as exc:
        state['comment_stop_reason'] = 'access_or_page_error'
        state['comment_collection_error'] = str(exc)[:1000]
    finally:
        if resume_controller:
            resume_controller.status = 'finished' if state['comment_stop_reason']=='page_end_observed' else 'stopped'
        save()
    return list(records.values()), state
