"""Accumulate only rendered search cards while scrolling their result list."""
import asyncio

SCROLL_LAYOUT = r"""() => {
  const visible = e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
  const root = document.querySelector('.search-layout__main') || document;
  const card = [...root.querySelectorAll('.feeds-container .note-item, .search-feed .note-item, .search-result-list .note-item')].find(visible);
  if (!card) return {found:false};
  let scroller = card.parentElement;
  while (scroller && !(scroller.clientHeight > 0 && scroller.scrollHeight > scroller.clientHeight + 2 &&
         /auto|scroll/.test(getComputedStyle(scroller).overflowY))) scroller = scroller.parentElement;
  scroller = scroller || document.scrollingElement;
  document.querySelectorAll('[data-pilot-search-scroll]').forEach(e => e.removeAttribute('data-pilot-search-scroll'));
  scroller.setAttribute('data-pilot-search-scroll', 'true');
  return {found:true, top:scroller.scrollTop, height:scroller.scrollHeight, viewport:scroller.clientHeight,
          bottom:scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight-3,
          selector:scroller.tagName.toLowerCase()+'.'+String(scroller.className)};
}"""


async def scroll_result_cards(page, term, limit, snapshot_reader, convert_cards, access_check,
                              term_reader, checkpoint, max_seconds=1200, idle_rounds=10,
                              delay_ms=2000):
    cards, seen, rounds = [], set(), []
    reason, error, idle, previous = 'running', '', 0, None
    start = asyncio.get_running_loop().time()
    try:
        while True:
            await access_check(page)
            if term_reader(page.url) != term:
                raise RuntimeError('Search page or keyword changed; stopping')
            if await page.locator('#noteContainer:visible').count():
                raise RuntimeError('A note is open; return to the search result list')
            snapshot = await snapshot_reader(page)
            additions = 0
            for card in convert_cards(snapshot['cards'], page.url, term, limit):
                if card['note_id'] in seen:
                    continue
                card['rank'] = len(cards)+1
                cards.append(card)
                seen.add(card['note_id'])
                additions += 1
                if len(cards) >= limit:
                    break
            layout = await page.evaluate(SCROLL_LAYOUT)
            progress = (len(cards), layout.get('top'), layout.get('height'))
            idle = idle+1 if previous == progress else 0
            previous = progress
            rounds.append(dict(round=len(rounds)+1, count=len(cards), added=additions,
                detected_card_nodes=snapshot['detected_card_nodes'], rejected=snapshot['rejected'], layout=layout))
            checkpoint(cards, dict(status='running', rounds=rounds, stop_reason=reason))
            if additions or len(rounds) % 10 == 0:
                print(f"Search round={len(rounds)} unique={len(cards)}/{limit} added={additions}", flush=True)
            if len(cards) >= limit:
                reason = 'requested_limit_reached'
                break
            if not layout['found']:
                reason = 'result_list_not_found'
                break
            if idle >= idle_rounds:
                reason = 'no_progress_not_proven_exhaustive'
                break
            if asyncio.get_running_loop().time()-start >= max_seconds:
                reason = 'time_budget_reached'
                break
            await page.locator('[data-pilot-search-scroll="true"]').evaluate(
                '(el) => el.scrollBy(0, Math.max(150, el.clientHeight*0.8))')
            await page.wait_for_timeout(delay_ms)
    except Exception as exc:
        reason, error = 'access_or_page_error', str(exc)
    state = dict(status='stopped' if error else 'completed', rounds=rounds,
                 stop_reason=reason, detail=error, candidate_count=len(cards),
                 rank_basis='first_observed_card_order_after_note_id_dedup', requested_limit=limit)
    checkpoint(cards, state)
    return cards, state
