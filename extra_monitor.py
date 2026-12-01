try:
    from ai_classifier import analyze, combine
except ImportError:
    print("AI module unavailable; using existing rules.")
    def analyze(handle, text):
        return None
    def combine(risk, text, result):
        return risk, "AI 미사용 — 기존 규칙 적용"
import html
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ACCOUNTS = {'ClaudeDevs': 'Claude / Claude Code', '_mohansolo': 'Google Antigravity'}
STATE = Path('extra-monitor-state.json')
UA = 'Mozilla/5.0 ResetMonitor/1.0 (RSS reader)'
STATUS = re.compile(r'https?://(?:www\.)?(?:x\.com|twitter\.com|fxtwitter\.com|fixupx\.com)/([\w]+)/status/(\d+)', re.I)


def matches(text, pattern):
    return bool(re.search(pattern, text, re.I))


def classify(handle, text):
    t = ' '.join(text.replace('’', "'").split())
    quota = matches(t, r'\b(?:quota(?:s)?|limits?|allowances?|usage|credits?|5.hour|five.hour|weekly)\b')
    reset = matches(t, r'\b(?:reset\w*|refresh\w*|refill\w*|replenish\w*|restore\w*)\b')
    saved = matches(t, r'\b(?:saved|banked|free|one.time|claim|redeem)\b')
    change = matches(t, r'\b(?:increas\w*|rais\w*|doubl\w*|boost\w*|extra|more|expand\w*|lift\w*|reduc\w*)\b')
    future = matches(t, r'\b(?:will|tomorrow|tonight|soon|incoming|later today|next hour|going to|about to|plan(?:ning)? to)\b')
    done = matches(t, r'\b(?:has been reset|have been reset|were reset|was reset|reset is live|reset everyone|already reset|just reset)\b')
    negative = matches(t, r"\b(?:no (?:new )?reset|not resetting|won't reset|will not reset|no plans? to reset|not a reset)\b")
    teaser = matches(t, r'\b(?:celebrat\w*|milestone|surprise|gift|thanksgiving|anniversary)\b') and future
    all_models = matches(t, r'\b(?:all (?:the )?models|across (?:all|every) models?|every model|both (?:model )?(?:groups|pools))\b')
    claude_gpt = matches(t, r'\b(?:claude|gpt(?:[- ]oss)?|non.gemini|third.party models?)\b')
    gemini = matches(t, r'\bgemini\b')
    if handle == '_mohansolo':
        if all_models:
            scope = '전체 모델 (Claude/GPT 포함 가능)' 
        elif claude_gpt and gemini:
            scope = 'Gemini 및 Claude/GPT 언급 — 세부 범위 확인'
        elif claude_gpt:
            scope = 'Claude/GPT 또는 외부 모델 언급 — 세부 범위 확인'
        elif gemini:
            scope = 'Gemini 언급 — Claude/GPT 초기화 확인 안 됨'
        else:
            scope = '모델 범위 미명시 — Claude/GPT 초기화 확인 안 됨'
    else:
        scope = 'Anthropic 자체 서비스 — Antigravity 한도와 별개'
    if negative:
        return 'NORMAL', '리셋 부정/제외 표현 — 원문 확인', scope
    if reset and (quota or all_models or saved):
        if saved and handle == 'ClaudeDevs':
            kind = '저장형/무료 리셋 가능성 — 적용 방법 확인'
        elif done:
            kind = '리셋 완료/적용 공지 가능성'
        elif future:
            kind = '리셋 예고 가능성'
        else:
            kind = '리셋 공지 가능성 — 적용 시점 확인'
        return 'HIGH', kind, scope
    if quota and change:
        return 'MEDIUM', '사용량 한도 변경 가능성 — 리셋과 별개일 수 있음', scope
    if (reset and future) or teaser or (quota and future):
        return 'MEDIUM', '리셋/한도 변경 암시 — 미확정', scope
    return 'NORMAL', '일반 게시물', scope


def clean(s):
    return ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', s or '')).split())


def parse_feed(raw, handle):
    root = ET.fromstring(raw)
    posts = {}
    for item in root.iter('item'):
        m = STATUS.search(item.findtext('link', '') or item.findtext('guid', ''))
        if not m or m.group(1).lower() != handle.lower():
            continue
        post_id = m.group(2)
        title = clean(item.findtext('title', ''))
        desc = clean(item.findtext('description', ''))
        text = max((title, desc), key=len)
        if text:
            posts[post_id] = text
    if not posts:
        raise ValueError('RSS has no usable posts from this account')
    return posts


def fetch(handle):
    for host in ('fxtwitter.com', 'fixupx.com'):
        try:
            req = Request(f'https://{host}/{handle}/feed.xml', headers={'User-Agent': UA, 'Accept': 'application/rss+xml, text/xml, */*'})
            with urlopen(req, timeout=18) as r:
                posts = parse_feed(r.read(8_000_000), handle)
            print(f'@{handle}: {len(posts)} posts from {host}')
            return posts
        except Exception as e:
            print(f'@{handle}: {host} failed ({type(e).__name__})')
    raise RuntimeError('Both RSS addresses failed (same provider)')


def send(handle, title, text, urgent=False, url=None):
    webhook = os.environ['DISCORD_WEBHOOK_URL'].strip()
    mention = os.getenv('DISCORD_MENTION', '').strip() if urgent else ''
    allowed = {'parse': []}
    if mention in ('@everyone', '@here'):
        allowed = {'parse': ['everyone']}
    elif (m := re.fullmatch(r'<@!?(\d+)>', mention)):
        allowed['users'] = [m.group(1)]
    elif (m := re.fullmatch(r'<@&(\d+)>', mention)):
        allowed['roles'] = [m.group(1)]
    else:
        mention = ''
    embed = {'title': title[:256], 'description': text[:4000], 'footer': {'text': f'@{handle} · 무료 RSS · 판정은 추정'}}
    if url:
        embed['url'] = url
    payload = {'username': ACCOUNTS[handle] + ' Monitor', 'content': mention, 'allowed_mentions': allowed, 'embeds': [embed], 'flags': 0 if urgent else 4096}
    req = Request(webhook + ('&' if '?' in webhook else '?') + 'wait=true', data=json.dumps(payload, ensure_ascii=False).encode(), headers={'Content-Type': 'application/json', 'User-Agent': UA}, method='POST')
    for attempt in range(3):
        try:
            with urlopen(req, timeout=20) as r:
                r.read()
            return
        except HTTPError as e:
            if e.code == 429 and attempt < 2:
                try:
                    delay = float(json.loads(e.read()).get('retry_after', 2))
                except Exception:
                    delay = 2
                time.sleep(max(1, min(delay, 30)))
                continue
            raise RuntimeError(f'Discord HTTP {e.code}') from None
        except Exception as e:
            raise RuntimeError(f'Discord request failed: {type(e).__name__}') from None


def save(state):
    temp = STATE.with_suffix('.tmp')
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temp.replace(STATE)


def process(handle, state):
    s = state.setdefault(handle, {})
    try:
        posts = fetch(handle)
    except Exception:
        s['failures'] = min(3, s.get('failures', 0) + 1)
        save(state)
        if s['failures'] == 3 and not s.get('warned'):
            send(handle, '⚠️ RSS 감시 장애', '3회 연속 새 게시물 조회 실패. 복구 후 재시도합니다.', True)
            s['warned'] = True
            save(state)
        return False
    if s.get('warned'):
        send(handle, '✅ RSS 연결 복구', '게시물을 다시 조회할 수 있습니다.')
    if s.get('failures') or s.get('warned'):
        s.update(failures=0, warned=False)
        save(state)
    ids = sorted(posts, key=int)
    if 'baseline' not in s:
        send(handle, '✅ 감시 시작', f'@{handle} RSS 연결 확인. 현재 게시물 {len(ids)}개. 이후 새 글을 전송합니다.')
        s.update(baseline=ids[-1], seen=[])
        save(state)
        return True
    seen = set(s.get('seen', []))
    # The fixed initial baseline plus recent IDs allows delayed posts to arrive out of order.
    for post_id in ids:
        if int(post_id) <= int(s['baseline']) or post_id in seen:
            continue
        risk, kind, scope = classify(handle, posts[post_id])
        risk, ai_note = combine(risk, posts[post_id], analyze(handle, posts[post_id]))
        kind = kind + '\n' + ai_note
        label = {'HIGH': '🚨 HIGH', 'MEDIUM': '🟠 MEDIUM', 'NORMAL': '📝 NORMAL'}[risk]
        kst = timezone(timedelta(hours=9))
        posted = datetime.fromtimestamp(((int(post_id) >> 22) + 1288834974657) / 1000, tz=kst)
        detected = datetime.now(kst)
        delay = max(0, int((detected - posted).total_seconds() / 60))
        body = f'**{kind}**\n대상: {scope}\n게시 시각: {posted:%Y-%m-%d %H:%M} KST\n감지 시각: {detected:%Y-%m-%d %H:%M} KST (약 {delay}분 차이)\n\n{posts[post_id][:3100]}'
        send(handle, f'{label} · {ACCOUNTS[handle]}', body, risk != 'NORMAL', f'https://x.com/{handle}/status/{post_id}')
        seen.add(post_id)
        s['seen'] = sorted(seen, key=int)[-500:]
        save(state)
    return True


def main():
    if not os.getenv('DISCORD_WEBHOOK_URL', '').strip():
        raise SystemExit('DISCORD_WEBHOOK_URL secret missing')
    state = json.loads(STATE.read_text(encoding='utf-8')) if STATE.exists() else {}
    ok = True
    for handle in ACCOUNTS:
        try:
            if not process(handle, state):
                ok = False
        except Exception as e:
            print(f'@{handle}: {type(e).__name__}: {e}')
            ok = False
    return 0 if ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
