"""Optional CPU-only semantic classification. Existing rules remain the fallback."""
import functools
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.request import urlopen, Request

MODEL = 'cross-encoder/nli-MiniLM2-L6-H768'
REVISION = 'b95119ce93d3e065de6214e38cd4a97b0f2f2c6d'
CACHE = Path.home() / '.cache' / 'reset-monitor-ai-v1'
LABELS = {
    'planned': 'The author announces a future reset or replenishment of AI service usage quotas.',
    'completed': 'The author announces that AI service usage quotas have already been reset.',
    'hint': 'The author hints at a possible upcoming AI usage quota reset without confirming it.',
    'change': 'The author announces a change in AI usage limits or extra credits, not a quota reset.',
    'negative': 'The author denies an upcoming AI usage quota reset or says it will not happen.',
    'ordinary': 'The author discusses an unrelated topic or a normal product update, not a usage quota reset or change.',
}
KO = {'planned':'리셋 예고','completed':'리셋 완료','hint':'리셋 암시','change':'한도 변경','negative':'리셋 부정','ordinary':'일반 게시물'}
DISABLED = False


def clean_env():
    # Model preparation and inference do not need Discord or GitHub credentials.
    return {k:v for k,v in os.environ.items() if not any(x in k.upper() for x in ('TOKEN','SECRET','WEBHOOK','PASSWORD','API_KEY','MENTION'))}


def ensure_dependencies():
    deps = CACHE / 'deps'
    marker = deps / '.ready'
    if not marker.exists():
        deps.mkdir(parents=True, exist_ok=True)
        subprocess.run([sys.executable,'-m','pip','install','--disable-pip-version-check','--quiet','--target',str(deps),'numpy==1.26.4','onnxruntime==1.20.1','tokenizers==0.21.0'], check=True, timeout=110, env=clean_env())
        marker.touch()
    return deps


def download_file(name):
    target = CACHE / Path(name).name
    if not target.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix('.part')
        url = f'https://huggingface.co/{MODEL}/resolve/{REVISION}/{name}'
        with urlopen(Request(url, headers={'User-Agent':'ResetMonitorAI/1.0'}), timeout=20) as response, tmp.open('wb') as f:
            while chunk := response.read(1024*1024):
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
    tokenizer.enable_truncation(max_length=384)
    tokenizer.enable_padding(pad_id=1, pad_token='<pad>')
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    opts.inter_op_num_threads = 1
    model = ort.InferenceSession(str(download_file('onnx/model_quint8_avx2.onnx')), sess_options=opts, providers=['CPUExecutionProvider'])
    # Treat X posts only as data; no generated instructions are executed.
    premise = f"Public post from @{task['handle']}: {task['text'][:5000]}"
    enc = tokenizer.encode_batch([(premise,hypothesis) for hypothesis in LABELS.values()])
    arrays = {'input_ids': np.array([e.ids for e in enc], dtype=np.int64), 'attention_mask': np.array([e.attention_mask for e in enc], dtype=np.int64), 'token_type_ids': np.array([e.type_ids for e in enc], dtype=np.int64)}
    inputs = {i.name:arrays[i.name] for i in model.get_inputs()}
    logits = model.run(None,inputs)[0]
    # Upstream config: contradiction=0, entailment=1, neutral=2.
    exp = np.exp(logits - logits.max(axis=1, keepdims=True))
    entail = (exp / exp.sum(axis=1, keepdims=True))[:,1]
    print(json.dumps({k:float(v) for k,v in zip(LABELS,entail)}))


@functools.lru_cache(maxsize=128)
def analyze(handle,text):
    global DISABLED
    if DISABLED or os.getenv('RESET_AI_ENABLED','true').lower() == 'false':
        return None
    try:
        ensure_dependencies()
        result = subprocess.run([sys.executable, str(Path(__file__).resolve()), '--worker'],input=json.dumps({'handle':handle,'text':text}), text=True, capture_output=True, check=True, timeout=100, env=clean_env())
        scores = json.loads(result.stdout)
        ranked = sorted(scores.items(),key=lambda x:x[1],reverse=True)
        label, score = ranked[0]
        if label not in LABELS or not 0 <= score <= 1:
            raise ValueError('invalid scores')
        print(f'AI @{handle}: {label} {score:.2f}',flush=True)
        return label,score,score-ranked[1][1]
    except Exception as e:
        DISABLED = True
        print(f'AI unavailable ({type(e).__name__}); using existing rules.',flush=True)
        return None


def combine(base, text, result):
    """Conservative: semantic model can promote missing hints, not assert confirmed resets."""
    if result is None:
        return base, 'AI 미사용/실패 — 기존 규칙 적용'
    label, score, gap = result
    note = f'AI: {KO[label]} · 모델 점수 {score:.2f} (확률 보장 아님)'
    strong = score >= .78 and gap >= .20
    t = text.replace('’', "'")
    # Preserve explicit negative and completion decisions. Mixed posts remain visible.
    negative = bool(re.search(r"\b(?:no (?:new )?reset|not resetting|won't reset|will not reset|no plans? to reset|don't expect (?:a )?reset)\b",t,re.I))
    if negative or base == 'COMPLETED':
        return base, note
    if strong and label in ('planned','hint','completed','change') and base == 'NORMAL':
        return 'MEDIUM', note + ' · AI 추가 감지, 원문 확인'
    if strong and label in ('ordinary','negative') and base == 'HIGH':
        return 'MEDIUM', note + ' · 규칙과 AI 불일치, 원문 확인'
    return base, note


def tibo_main():
    import monitor
    original = monitor.classify
    def classify(text):
        risk,score,reasons = original(text)
        risk,note = combine(risk,text,analyze('thsottiaux',text))
        return risk,score,[*reasons,note]
    monitor.classify = classify
    return monitor.main()


if __name__ == '__main__':
    if '--worker' in sys.argv:
        worker()
    else:
        raise SystemExit(tibo_main())
