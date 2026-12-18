"""One-off comparison: Presidio (spaCy en_core_web_sm) vs the gateway's own
regex + checksum detectors, on evals/pii.jsonl (main set, not the hard cases).

Presidio is NOT a dependency of the gateway. To rerun this, make a separate
venv:  pip install presidio-analyzer && python -m spacy download en_core_web_sm
then:  <that venv's python> scripts/compare_presidio.py
Writes results/presidio_compare.json.
"""
import json
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Presidio names for our entity types. UPI and IFSC have no built-in recognizer.
MAP = {"EMAIL": {"EMAIL_ADDRESS"}, "CARD": {"CREDIT_CARD"}, "PHONE_IN": {"PHONE_NUMBER"},
       "PAN": {"IN_PAN"}, "AADHAAR": {"IN_AADHAAR"}, "UPI": set(), "IFSC": set()}


def main():
    t0 = time.perf_counter()
    from presidio_analyzer import AnalyzerEngine
    from presidio_analyzer.nlp_engine import NlpEngineProvider
    nlp = NlpEngineProvider(nlp_configuration={
        "nlp_engine_name": "spacy", "models": [{"lang_code": "en", "model_name": "en_core_web_sm"}]}).create_engine()
    engine = AnalyzerEngine(nlp_engine=nlp, supported_languages=["en"])
    # India recognizers ship with Presidio but are not on by default. Turn them
    # on so the comparison is fair.
    from presidio_analyzer.predefined_recognizers import InAadhaarRecognizer, InPanRecognizer
    engine.registry.add_recognizer(InAadhaarRecognizer())
    engine.registry.add_recognizer(InPanRecognizer())
    startup = time.perf_counter() - t0

    rows = [json.loads(x) for x in open(ROOT / "evals/pii.jsonl", encoding="utf-8")]
    rows = [r for r in rows if not r.get("hard")]
    hit, total, extra = Counter(), Counter(), Counter()
    t1 = time.perf_counter()
    for r in rows:
        res = engine.analyze(text=r["text"], language="en", score_threshold=0.3)
        used = set()
        for e in r["entities"]:
            total[e["type"]] += 1
            start = r["text"].find(e["value"])
            end = start + len(e["value"])
            for i, x in enumerate(res):
                if x.entity_type in MAP[e["type"]] and x.start < end and start < x.end:
                    hit[e["type"]] += 1
                    used.add(i)
                    break
        # anything else Presidio flagged that is not one of our expected values
        extra.update(x.entity_type for i, x in enumerate(res) if i not in used)
    per_case_ms = (time.perf_counter() - t1) / len(rows) * 1000
    out = {
        "presidio_startup_s": round(startup, 2),
        "presidio_ms_per_case": round(per_case_ms, 2),
        "recall": round(sum(hit.values()) / sum(total.values()), 4),
        "by_type": {k: f"{hit[k]}/{total[k]}" for k in sorted(total)},
        "other_findings_by_type": dict(extra.most_common()),
    }
    (ROOT / "results/presidio_compare.json").write_text(json.dumps(out, indent=2))
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
