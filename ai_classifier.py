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
