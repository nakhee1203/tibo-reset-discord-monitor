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
    tokenizer.enable_padding(pad_id=1, pad_token='<pad>')
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    opts.inter_op_num_threads = 1
    model = ort.InferenceSession(str(download_file('onnx/model_quint8_avx2.onnx')), sess_options=opts, providers=['CPUExecutionProvider'])
    scores = {k: 0.0 for k in LABELS}
    for passage in inference_passages(task['text']):
        enc = tokenizer.encode_batch([(passage, h) for h in LABELS.values()])
        arrays = {'input_ids': np.array([e.ids for e in enc], dtype=np.int64),
                  'attention_mask': np.array([e.attention_mask for e in enc], dtype=np.int64),
                  'token_type_ids': np.array([e.type_ids for e in enc], dtype=np.int64)}
        logits = model.run(None, {i.name: arrays[i.name] for i in model.get_inputs()})[0]
        # Official pinned config: contradiction=0, entailment=1, neutral=2.
        # Keep neutral in the denominator to preserve an abstention signal.
        exp = np.exp(logits - logits.max(axis=1, keepdims=True))
        entail = (exp / exp.sum(axis=1, keepdims=True))[:, 1]
        for k, v in zip(LABELS, entail):
            scores[k] = max(scores[k], float(v))
    print(json.dumps(scores))


def rank_scores(scores):
    if set(scores) != set(LABELS) or any(not isinstance(v, (int, float)) or not math.isfinite(v) or not 0 <= v <= 1 for v in scores.values()):
        raise ValueError('invalid model scores')
    ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
    label, score = ranked[0]
    return label, score, score - ranked[1][1]


@functools.lru_cache(maxsize=128)
def analyze(handle, text):
    global DISABLED
    if DISABLED or os.getenv('RESET_AI_ENABLED', 'true').lower() == 'false':
        return None
    try:
        ensure_dependencies()
        result = subprocess.run([sys.executable, str(Path(__file__).resolve()), '--worker'],
                                input=json.dumps({'handle': handle, 'text': text}), text=True,
                                capture_output=True, check=True, timeout=100, env=clean_env())
        scores = json.loads(result.stdout)
        label, score, gap = rank_scores(scores)
        print(f'AI @{handle}: {label} {score:.3f}, gap {gap:.3f}', flush=True)
        return label, score, gap
    except Exception as e:
        DISABLED = True
        print(f'AI unavailable ({type(e).__name__}); using rules.', flush=True)
        return None


def combine(base, text, result):
    """AI can surface overlooked signals, never suppress existing urgent alerts."""
    planned = explicit_plan(text)
    if result is None:
        note = 'AI 미사용/실패 — 기존 규칙 적용'
        strong = False
        label = None
    else:
        label, score, gap = result
        strong = score >= .78 and gap >= .20
        if score < .50:
            verdict = '판단 보류 (모든 후보의 근거 부족)'
        elif not strong:
            verdict = f'판단 보류 (최고 후보: {KO[label]})'
        else:
            verdict = KO[label]
        note = f'AI: {verdict} · 모델 점수 {score:.2f} · 1·2위 차이 {gap:.2f} (실제 리셋 확률 아님)'
    if planned:
        return 'HIGH', note + ' · 명시적 추가/예정 리셋 표현 우선 (대상·시각 원문 확인)'
    if base == 'COMPLETED' or NEG.search((text or '').replace('’', "'")):
        return base, note
    if strong and label in ('planned', 'hint', 'completed', 'change') and base == 'NORMAL':
        return 'MEDIUM', note + ' · AI 추가 감지, 원문 확인'
    if strong and label in ('ordinary', 'negative') and base == 'HIGH':
        return base, note + ' · AI와 기존 규칙 불일치: 알림 유지'
    return base, note


def tibo_main():
    import monitor
    original = monitor.classify
    def classify(text):
        risk, score, reasons = original(text)
        risk, note = combine(risk, text, analyze('thsottiaux', text))
        return risk, score, [*reasons, note]
    monitor.classify = classify
    return monitor.main()


def self_test():
    sample = "Took a while longer to propagate, but all done. Tomorrow, we reset again. Will just say that it will by by EOD and not a specific time to give a little more flexibility. Global reset tomorrow around 4pm PST. We're so back"
    assert explicit_plan(sample)
    assert combine('HIGH', sample, ('ordinary', .07, .01))[0] == 'HIGH'
    assert '판단 보류' in combine('HIGH', sample, ('ordinary', .07, .01))[1]
    assert combine('COMPLETED', sample, None)[0] == 'HIGH'
    assert combine('NORMAL', 'We will reset usage limits tonight.', None)[0] == 'HIGH'
    for text in ["We will not reset usage limits tomorrow.", 'Will we reset usage limits tomorrow?', 'We might reset usage limits tomorrow.', 'We will reset the database tomorrow.', 'Usage limits reset automatically every week.', 'Usage limits have been reset today.']:
        assert not explicit_plan(text), text
    assert combine('NORMAL', 'A surprise for users', ('hint', .85, .25))[0] == 'MEDIUM'
    assert combine('NORMAL', 'A surprise for users', ('hint', .85, .05))[0] == 'NORMAL'
    assert combine('HIGH', 'A possible reset', ('ordinary', .96, .55))[0] == 'HIGH'
    assert combine('NORMAL', 'No reset planned tomorrow.', ('planned', .99, .90))[0] == 'NORMAL'
    assert combine('COMPLETED', 'Usage limits have been reset.', ('planned', .99, .90))[0] == 'COMPLETED'
    assert len(inference_passages(sample)) <= 4
    scores = dict.fromkeys(LABELS, .02); scores['planned'] = .91; scores['hint'] = .6
    assert rank_scores(scores)[0] == 'planned'
    print('PASS: 18 rule / mock-score / passage checks (no model inference)')


if __name__ == '__main__':
    if '--worker' in sys.argv:
        worker()
    elif '--self-test' in sys.argv:
        self_test()
    elif '--model-test' in sys.argv:
        sample = 'Took a while longer to propagate, but all done. Tomorrow, we reset again. Global reset tomorrow around 4pm PST.'
        result = analyze('thsottiaux', sample)
        print(combine('HIGH', sample, result))
        raise SystemExit(0 if result is not None else 1)
    else:
        raise SystemExit(tibo_main())
