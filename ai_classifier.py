"""CPU-only reset classifier v3. Existing monitor interfaces are preserved."""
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
RESET = re.compile(r'\b(?:reset(?:s|ting)?|refill(?:s|ing|ed)?|replenish(?:es|ing|ed)?|refresh(?:es|ing|ed)?|restore(?:s|d|ing)?)\b', re.I)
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


# Separate direct announcements from hints. A post may contain both completion and a new plan.
DONE_ACTION = re.compile(r'\b(?:we|i)\s+(?:(?:have|had|just|already)\s+){1,3}(?:reset|refilled|replenished|refreshed|restored)\b|\b(?:we|i)\x27ve\s+(?:(?:just|already)\s+)?(?:reset|refilled|replenished|refreshed|restored)\b|\b(?:has|have|had|was|were)\s+(?:(?:just|already|now)\s+)?(?:been\s+)?(?:reset|refilled|replenished|refreshed|restored)\b|\b(?:limits?|quotas?|credits?|allowances?)\s+(?:are\s+)?(?:now\s+)?(?:reset|refilled|replenished|refreshed|restored)\s+(?:now|for everyone|for all users|successfully)\b|\b(?:limits?|quotas?|credits?|allowances?)\s+(?:are\s+)?now\s+(?:reset|refilled|replenished|refreshed|restored)\b|\b(?:limits?|quotas?|credits?|allowances?)\s+(?:have\s+been\s+|are\s+)(?:reset|refilled|replenished|refreshed|restored)\s*[.!]*$|\breset\s+(?:has\s+)?(?:landed|propagated|(?:been\s+)?completed|is\s+(?:live|done|complete|completed))\b|\b(?:global|full|quota|usage) reset\s+(?:done|complete|completed|live)\b|\breset\s+(?:is|was)\s+(?:fully\s+)?propagated\b', re.I)
DONE_CONTEXT = re.compile(r'\b(?:usage|quotas?|allowances?|rate limits?|weekly limits?|limits?|credits?|global reset|full reset|reset for (?:everyone|all users)|reset (?:has |is |was )?(?:landed|propagated|done|complete|completed|live))\b', re.I)
FUTURE_ONLY = re.compile(r'\b(?:will|tomorrow|tonight|later|soon|incoming|next\s+(?:hour|day|week)|going to|about to|scheduled|by\s+eod)\b', re.I)


def notice_status(text):
    planned = completed = False
    for s in clauses(text):
        if '?' in s or NEG.search(s) or ROUTINE.search(s) or UNCERTAIN.search(s):
            continue
        # A past-tense clause does not establish a new future reset.
        if RESET.search(s) and (TIME.search(s) or re.search(r"\b(?:we|i)'ll\b", s, re.I)) and QUOTA.search(s) and (ACTIVE.search(s) or re.search(r"\b(?:we|i)'ll\s+(?:reset|refill|replenish|refresh|restore)\b", s, re.I)) and not PAST.search(s) and not DONE_ACTION.search(s):
            planned = True
        if DONE_CONTEXT.search(s) and DONE_ACTION.search(s) and not FUTURE_ONLY.search(s):
            completed = True
    return 'both' if planned and completed else 'planned' if planned else 'completed' if completed else None


def explicit_plan(text):
    return notice_status(text) in ('planned', 'both')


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
    service = {'thsottiaux': 'ChatGPT and Codex', 'claudedevs': 'Claude and Claude Code', '_mohansolo': 'Google Antigravity'}.get(task['handle'].lower(), 'the AI service')
    hypotheses = {
        'planned': f'The author announces that users will receive fresh usage quotas for {service}.',
        'completed': f'The author says that user usage quotas for {service} have already been replenished.',
        'hint': f'The author suggests a possible upcoming special usage reset for {service}.',
        'change': f'The author announces a change to user usage limits or credits for {service}.',
        'negative': f'The author says there is no planned usage reset for {service}.',
        'ordinary': 'The post is unrelated to usage quotas and resets.',
    }
    for passage in inference_passages(task['text']):
        pairs = [(k, hypothesis) for k in LABELS for hypothesis in (LABELS[k], hypotheses[k])]
        enc = tokenizer.encode_batch([(passage, hypothesis) for _, hypothesis in pairs])
        arrays = {'input_ids': np.array([e.ids for e in enc], dtype=np.int64),
                  'attention_mask': np.array([e.attention_mask for e in enc], dtype=np.int64),
                  'token_type_ids': np.array([e.type_ids for e in enc], dtype=np.int64)}
        logits = model.run(None, {i.name: arrays[i.name] for i in model.get_inputs()})[0]
        # Official pinned config: contradiction=0, entailment=1, neutral=2.
        # Keep neutral in the denominator to preserve an abstention signal.
        exp = np.exp(logits - logits.max(axis=1, keepdims=True))
        entail = (exp / exp.sum(axis=1, keepdims=True))[:, 1]
        for (k, _), v in zip(pairs, entail):
            scores[k] = max(scores[k], float(v))
    print(json.dumps(scores))


def rank_scores(scores):
    if set(scores) != set(LABELS) or any(not isinstance(v, (int, float)) or not math.isfinite(v) or not 0 <= v <= 1 for v in scores.values()):
        raise ValueError('invalid model scores')
    ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
    label, score = ranked[0]
    return label, score, score - ranked[1][1]


@functools.lru_cache(maxsize=128)
def analyze(handle, text, force=False):
    global DISABLED
    if not force and notice_status(text):
        return None  # Direct announcements need no model download or inference.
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
    """Direct evidence takes priority; model-only signals can raise a review alert, never confirm a reset."""
    status = notice_status(text)
    if status:
        risk, verdict = {'both': ('HIGH', '리셋 완료 및 추가 리셋 예고'),
                         'planned': ('HIGH', '리셋 예고 공지'),
                         'completed': ('COMPLETED', '리셋 완료 공지')}[status]
        return risk, f'최종 판정: {verdict} · 원문 명시 (규칙 우선, AI 분석 불필요; 계정별 실제 반영은 별도 확인)'
    t = (text or '').replace('’', "'")
    if result is None:
        return base, '최종 판정: 기존 규칙 적용 · AI 미사용/실패'
    label, score, gap = result
    strong = score >= .78 and gap >= .20
    # Low raw entailment is common with NLI. Use a lower, evidence-gated review tier;
    # never present this threshold or the model score as a calibrated reset probability.
    evidence = bool(QUOTA.search(t) or re.search(r'\b(?:milestone|celebrat\w*|gift|surprise|fresh quotas?|fresh limits?)\b', t, re.I))
    supported = score >= .40 and gap >= .20 and evidence and label in ('planned', 'completed', 'hint', 'change')
    note = f'AI 후보: {KO[label]} · 모델 점수 {score:.2f} · 1·2위 차이 {gap:.2f} (실제 리셋 확률 아님)'
    if NEG.search(t) or base == 'COMPLETED' or ROUTINE.search(t):
        return base, '최종 판정: 기존 규칙 우선 · ' + note
    if (strong or supported) and label in ('planned', 'hint', 'completed', 'change'):
        risk = 'MEDIUM' if base == 'NORMAL' else base
        return risk, 'AI 보조 감지: ' + KO[label] + ' · 원문 확인 필요 · ' + note
    if strong and label in ('ordinary', 'negative'):
        return base, '최종 판정: 기존 규칙 유지 · ' + note
    return base, 'AI 참고만 (근거 부족) · 최종 판정은 기존 규칙 · ' + note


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
    samples = [
        ("Took a while longer to propagate, but all done. Tomorrow, we reset again. Global reset tomorrow around 4pm PST.", 'planned'),
        ("Usage limits have been reset. Tomorrow, we reset again.", 'both'),
        ("We've just reset Gemini quotas for everyone.", 'completed'),
        ('Gemini quotas have been refreshed!', 'completed'),
        ('Usage limits are now reset.', 'completed'),
        ('Global reset has landed.', 'completed'),
        ('Usage limits have been reset.', 'completed'),
        ('We will reset usage limits tonight.', 'planned'),
        ('We will not reset usage limits tomorrow.', None),
        ('Will we reset usage limits tomorrow?', None),
        ('We might reset usage limits tomorrow.', None),
        ('We will reset the database tomorrow.', None),
        ('Usage limits reset automatically every week.', None),
        ('No reset planned tomorrow.', None),
        ('We shipped a new Codex feature today.', None),
        ('We will reset usage limits tomorrow if we can.', None),
        ('Claude limits will not be reset.', None),
        ("We'll reset usage limits tonight.", 'planned'),
        ('Usage limits reset', None),
        ('Gemini quotas have been reset. Claude limits remain unchanged.', 'completed'),
    ]
    for text, expected in samples:
        assert notice_status(text) == expected, (text, notice_status(text), expected)
    assert combine('NORMAL', samples[2][0], None)[0] == 'COMPLETED'
    assert combine('COMPLETED', samples[1][0], None)[0] == 'HIGH'
    assert combine('HIGH', samples[0][0], ('ordinary', .07, .01))[0] == 'HIGH'
    assert combine('NORMAL', 'A surprise for users', ('hint', .85, .25))[0] == 'MEDIUM'
    assert combine('NORMAL', 'A surprise for users', ('hint', .85, .05))[0] == 'NORMAL'
    assert combine('NORMAL', 'Extra quota for Gemini users', ('change', .408, .35))[0] == 'MEDIUM'
    assert combine('NORMAL', 'A new product update', ('change', .408, .35))[0] == 'NORMAL'
    assert combine('NORMAL', 'No reset planned tomorrow.', ('planned', .99, .90))[0] == 'NORMAL'
    assert combine('HIGH', 'A possible reset', ('ordinary', .96, .55))[0] == 'HIGH'
    assert combine('COMPLETED', 'Usage limits have been reset.', ('planned', .99, .90))[0] == 'COMPLETED'
    assert analyze('thsottiaux', samples[0][0]) is None
    assert len(inference_passages(samples[0][0])) <= 4
    scores = dict.fromkeys(LABELS, .02); scores['planned'] = .91; scores['hint'] = .6
    assert rank_scores(scores)[0] == 'planned'
    print('PASS: 33 rule / mock-score / passage checks (no model inference)')


if __name__ == '__main__':
    if '--worker' in sys.argv:
        worker()
    elif '--self-test' in sys.argv:
        self_test()
    elif '--model-test' in sys.argv:
        sample = 'Took a while longer to propagate, but all done. Tomorrow, we reset again. Global reset tomorrow around 4pm PST.'
        result = analyze('thsottiaux', sample, force=True)
        print(combine('HIGH', sample, result))
        raise SystemExit(0 if result is not None else 1)
    else:
        raise SystemExit(tibo_main())
