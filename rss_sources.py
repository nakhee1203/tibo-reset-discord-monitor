"""Free RSS fallback shared by Tibo and extra monitors. No paid API."""
from __future__ import annotations
import html
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

FAIL_THRESHOLD = 6
WARNING_COOLDOWN = 6 * 3600
MAX_BYTES = 8_000_000
UA = 'Mozilla/5.0 ResetMonitor/4.0 (RSS reader)'
TEMPLATES = (
    'https://fxtwitter.com/{handle}/feed.xml',
    'https://fixupx.com/{handle}/feed.xml',
    'https://nitter.gq/{handle}/rss',
    'https://nitter.cf/{handle}/rss',
)
KNOWN_HOSTS = {'x.com', 'twitter.com', 'fxtwitter.com', 'fixupx.com', 'nitter.gq', 'nitter.cf'}


def tag(node):
    return node.tag.rsplit('}', 1)[-1]


def value(node, *names):
    for name in names:
        for child in node:
            if tag(child) == name:
                v = ''.join(child.itertext()).strip()
                if v:
                    return v
    return ''


def clean(text):
    return ' '.join(html.unescape(re.sub(r'<[^>]+>', ' ', text or '')).split())


def timestamp(value_, post_id):
    for parse in (parsedate_to_datetime, lambda s: datetime.fromisoformat(s.replace('Z', '+00:00'))):
        try:
            dt = parse(value_)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError, OverflowError, AttributeError):
            pass
    try:
        return datetime.fromtimestamp(((int(post_id) >> 22) + 1288834974657) / 1000, timezone.utc).isoformat()
    except (ValueError, OverflowError, OSError):
        return None


def parse_feed(raw, handle, source):
    root = ET.fromstring(raw)
    if tag(root) not in ('rss', 'feed', 'RDF'):
        raise ValueError('not an RSS/Atom feed')
    posts = {}
    allowed = KNOWN_HOSTS | {(urlsplit(source).hostname or '').lower()}
    for item in root.iter():
        if tag(item) not in ('item', 'entry'):
            continue
        links = [value(item, 'link'), value(item, 'guid', 'id')]
        links += [child.attrib.get('href', '') for child in item if tag(child) == 'link']
        post_id = None
        for link in links:
            u = urlsplit(link)
            host = (u.hostname or '').lower().removeprefix('www.')
            if u.scheme not in ('https', 'http') or host not in allowed:
                continue
            m = re.fullmatch(r'/([\w]+)/status/(\d{1,22})/?', u.path, re.I)
            if m and m.group(1).casefold() == handle.casefold():
                post_id = m.group(2)
                break
        if not post_id:
            continue
        title = clean(value(item, 'title'))
        desc = clean(value(item, 'description', 'content', 'summary', 'encoded'))
        text = max((title, desc), key=len)
        if not text:
            continue
        posts[post_id] = {'id': post_id, 'text': text,
                          'created_at': timestamp(value(item, 'pubDate', 'published', 'updated', 'date'), post_id),
                          'url': f'https://x.com/{handle}/status/{post_id}', 'source': source}
    if not posts:
        raise ValueError('no matching posts in feed')
    return sorted(posts.values(), key=lambda p: int(p['id']))


def fetch_posts(handle, preferred=None):
    urls = list(dict.fromkeys(([preferred] if preferred else []) + [t.format(handle=handle) for t in TEMPLATES]))
    errors = []
    for url in urls:
        host = urlsplit(url).hostname or 'RSS'
        try:
            req = Request(url, headers={'User-Agent': UA, 'Accept': 'application/rss+xml, application/atom+xml, text/xml, */*'})
            with urlopen(req, timeout=12) as response:
                raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError('feed too large')
            posts = parse_feed(raw, handle, url)
            print(f'@{handle}: {len(posts)} posts from {host}', flush=True)
            return posts
        except Exception as exc:
            reason = f'HTTP {exc.code}' if isinstance(exc, HTTPError) else type(exc).__name__
            errors.append(f'{host}: {reason}')
            print(f'@{handle}: {host} failed ({reason})', flush=True)
    raise RuntimeError('All RSS sources failed: ' + '; '.join(errors))


def can_warn(state, now=None):
    now = time.time() if now is None else now
    try:
        last = float(state.get('rss_last_warning_at', 0))
    except (TypeError, ValueError):
        last = 0
    return last <= 0 or now - last >= WARNING_COOLDOWN


def tibo_main():
    # Preserve deployed monitor.py and its AI wrapper. Override only RSS/health handling.
    import monitor
    import ai_classifier
    monitor.FAIL_THRESHOLD = FAIL_THRESHOLD
    monitor.fetch_posts = lambda: fetch_posts(monitor.USERNAME, monitor.FEED_URL)
    current = {}
    original_load = monitor.load_state
    original_discord = monitor.discord

    def load_state():
        state = original_load()
        current['state'] = state
        return state

    def discord(title, description, **kwargs):
        s = current.get('state')
        if s is not None and title.startswith('⚠️ Tibo Monitor · RSS 장애'):
            # Send a silent status message if the same account warned recently.
            urgent = can_warn(s)
            kwargs['ping'] = urgent
            original_discord('⚠️ Tibo Monitor · 전체 RSS 장애',
                             '모든 RSS 소스가 6회 연속 실패했습니다. 다음 실행에서 재시도합니다.\n\n' + description.split('오류:', 1)[-1], **kwargs)
            if urgent:
                s['rss_last_warning_at'] = time.time()
            return
        if title.startswith('✅ Tibo Monitor · RSS 복구'):
            return original_discord('✅ Tibo Monitor · RSS 복구', '사용 가능한 RSS 소스에서 게시물 조회가 복구되었습니다.', **kwargs)
        return original_discord(title, description, **kwargs)

    monitor.load_state = load_state
    monitor.discord = discord
    return ai_classifier.tibo_main()


if __name__ == '__main__':
    raise SystemExit(tibo_main())
