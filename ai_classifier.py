"""CPU-only reset classifier v2. Existing monitor interfaces are preserved."""
import functools
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.request import Request, urlopen

MODEL = 'cross-encoder/nli-MiniLM2-L6-H768'
REVISION = 'b95119ce93d3e065de6214e38cd4a97b0f2f2c6d'
CACHE = Path.home() / '.cache' / 'reset-monitor-ai-v1'
LABELS = {
    'planned': 'AI usage limits will be reset.',
    'completed': 'AI usage limits have been reset.',
    'hint': 'A future reset of AI usage limits is hinted at.',
    'change': 'AI usage limits or credits are being increased or changed.',
    'negative': 'There will be no reset of AI usage limits.',
    'ordinary': 'This is a regular product announcement unrelated to usage limits.',
}
KO = {'planned': '리셋 예고', 'completed': '리셋 완료', 'hint': '리셋 암시',
      'change': '한도 변경', 'negative': '리셋 부정', 'ordinary': '일반 게시물'}
DISABLED = False

# Avoid treating a routine timer, local software reset, or a question as a special reset.
RESET = re.compile(r'\b(?:reset(?:s|ting)?|refill(?:s|ing|ed)?|replenish(?:es|ing|ed)?|refresh(?:es|ing|ed)?)\b', re.I)
TIME = re.compile(r'\b(?:tomorrow|tonight|today|later|soon|next\s+(?:hour|day|week)|this\s+(?:evening|morning|afternoon)|in\s+\d+\s+(?:hours?|minutes?)|by\s+eod|incoming|will|going to|about to|scheduled|\d{1,2}(?::\d{2})?\s*(?:am|pm))\b', re.I)
QUOTA = re.compile(r'\b(?:usage|quotas?|allowances?|rate limits?|weekly limits?|limits?|credits?|global reset|full reset|reset again|reset for (?:everyone|all users))\b', re.I)
NEG = re.compile(r"\b(?:no (?:new |more |further )?reset|not (?:a |going to )?reset(?:ting)?|won't reset|will not reset|no plans? to reset|don't expect (?:a )?reset|do not expect (?:a )?reset|not (?:be )?reset|will never reset|no reset planned|reset (?:is |was )?cancel(?:led|ed))\b", re.I)
ROUTINE = re.compile(r'\b(?:automatically|every (?:\d+\s+)?(?:hours?|days?|weeks?)|on a rolling basis|normal reset|regular reset|reset timer|password|cache|session|factory|settings|configuration|database|repository|branch|device|router)\b', re.I)
UNCERTAIN = re.compile(r'\b(?:might|may|could|maybe|consider(?:ing)?|hope|hopefully|if|whether|wish|should we|can we|can you|please|rumou?r|unconfirmed|not sure)\b', re.I)
PAST = re.compile(r'\b(?:has|have|had|was|were) (?:already |just )?(?:been )?reset\b|\b(?:already|just) reset\b|\breset (?:is )?(?:done|complete|completed|live)\b', re.I)
ACTIVE = re.compile(r'\b(?:we|i)\s+(?:will\s+|are\s+going\s+to\s+|are\s+|am\s+)?(?:reset(?:ting)?|refill(?:ing)?|replenish(?:ing)?|refresh(?:ing)?)\b|\b(?:global|full) reset\b|\b(?:usage |rate |weekly )?(?:limits?|quotas?|credits?)\s+(?:will\s+be\s+|will\s+|are\s+being\s+)?(?:reset|refilled|replenished|refreshed)\b|\breset(?:ting)?\s+(?:the\s+)?(?:usage |rate |weekly )?(?:limits?|quotas?|credits?)\b|\breset (?:incoming|for (?:everyone|all users))\b', re.I)


def clauses(text):
    t = re.sub(r'\s+', ' ', (text or '').replace('’', "'")).strip()
    # Split between sentences, but keep punctuation on questions and keep decimal points.
    return [s.strip() for s in re.split(r'(?<=[.!?;])\s+|\s+(?:but|however)\s+', t, flags=re.I) if s.strip()]


def explicit_plan(text):
    """A conservative override for direct announcements, not predictions."""
    parts = clauses(text)
    for s in parts:
        if '?' in s or NEG.search(s) or ROUTINE.search(s) or UNCERTAIN.search(s) or PAST.search(s):
            continue
        if RESET.search(s) and TIME.search(s) and QUOTA.search(s) and ACTIVE.search(s):
            return True
    return False


def inference_passages(text):
    full = ' '.join((text or '').split())[:5000]
    # Only add relevant sentences, at most three. The whole post is always included.
    selected = [s for s in clauses(full) if re.search(r'\b(?:reset\w*|quota\w*|limits?|credits?|milestone|celebrat\w*|surprise|gift|replenish\w*|refresh\w*|refill\w*|tomorrow|tonight)\b', s, re.I)]
    return list(dict.fromkeys([full, *selected[:3]]))


def clean_env():
    return {k: v for k, v in os.environ.items() if not any(x in k.upper() for x in ('TOKEN', 'SECRET', 'WEBHOOK', 'PASSWORD', 'API_KEY', 'MENTION'))}


def ensure_dependencies():
    deps = CACHE / 'deps'
    marker = deps / '.ready'
    if not marker.exists():
        deps.mkdir(parents=True, exist_ok=True)
        subprocess.run([sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check', '--quiet', '--target', str(deps), 'numpy==1.26.4', 'onnxruntime==1.20.1', 'tokenizers==0.21.0'], check=True, timeout=110, env=clean_env())
        marker.touch()
    return deps


def download_file(name):
    target = CACHE / Path(name).name
    if not target.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix('.part')
        url = f'https://huggingface.co/{MODEL}/resolve/{REVISION}/{name}'
        with urlopen(Request(url, headers={'User-Agent': 'ResetMonitorAI/2.0'}), timeout=20) as response, tmp.open('wb') as f:
            while chunk := response.read(1024 * 1024):
                f.write(chunk)
        tmp.replace(target)
    return target


def worker():
    sys.path.insert(0, str(CACHE / 'deps'))
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer
    task = json.loads(sys.stdin.read())
    tokenizer = Tokenizer.from_file(str(download_file('tokenizer.json')))
    tokenizer.enable_truncation(max_length=384, strategy='only_first')
