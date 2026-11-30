"""
Run the conflicting-source cases (tests/eval/conflict_cases.json) through the
live answer model and report, per case:

  versions  - when sources conflict: every required figure is mentioned and
              every conflicting source is cited (each version attributed)
  flagged   - the answer opens its conflict with the standard sentence
              (answer_sources.CONFLICT_SENTENCE) exactly when it should, so
              the backend can detect it
  correct   - versions and flagged both hold (for non-conflicts: required
              facts mentioned and cited, and no conflict sentence)

    python scripts/eval_conflicts.py            # 1 run per case
    python scripts/eval_conflicts.py --runs 3
    python scripts/eval_conflicts.py --prompt-from-git HEAD   # the prompt as committed

Read only: calls the model, touches no database.
"""

import argparse
import asyncio
import importlib.util
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.services import answer_sources  # noqa: E402
from app.services import claude_service  # noqa: E402
from app.services.referenced_answers import (  # noqa: E402
    assign_ids,
    build_sources_xml,
    check_citations,
)

CASES = os.path.join(ROOT, "tests", "eval", "conflict_cases.json")
# Before the standard sentence existed there is nothing to detect.
CONFLICT_SENTENCE = getattr(answer_sources, "CONFLICT_SENTENCE", None)


def to_results(sources):
    out = []
    for i, s in enumerate(sources):
        if s["source"] == "law":
            out.append({
                "chunk_id": f"law-{i}",
                "source": "law",
                "content": s["text"],
                "payload": {
                    "reference": s["reference"], "source": s["publisher"],
                    "title": s["title"], "heading": s.get("heading", ""),
                    "last_updated": s.get("last_updated"), "text": s["text"],
                },
            })
        else:
            out.append({
                "chunk_id": f"doc-{i}", "source": "documents",
                "document_id": f"doc-{i}", "content": s["text"],
                "filename": s["filename"], "page_number": s["page_number"],
                "uploaded": s.get("uploaded"),
            })
    return assign_ids(out)


def load_prompt_from_git(rev):
    """The system prompt as committed at `rev` (for before/after runs)."""
    src = subprocess.check_output(
        ["git", "show", f"{rev}:backend/app/services/claude_service.py"], cwd=ROOT
    ).decode()
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
        f.write(src)
    spec = importlib.util.spec_from_file_location("claude_service_at_rev", f.name)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.REFERENCED_SYSTEM_PROMPT


async def answer(case, system_prompt):
    results = to_results(case["sources"])
    text = ""
    kwargs = {"system_prompt": system_prompt} if system_prompt else {}
    async for t in claude_service.generate_referenced_answer(
        question=case["question"], sources_xml=build_sources_xml(results), **kwargs
    ):
        text += t
    cleaned, citations, _ = check_citations(text, results)
    return cleaned, [c["id"] for c in citations]


def judge(case, text, cited, sentence):
    norm = text.replace("£", "")
    mentions = all(m.replace("£", "") in norm for m in case["must_mention"])
    cites = all(c in cited for c in case["must_cite"])
    has_sentence = bool(sentence) and sentence.lower() in text.lower()
    versions = mentions and cites
    flagged = has_sentence == case["expect_conflict"]
    return versions, flagged


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--prompt-from-git", help="use the system prompt committed at this git revision")
    ap.add_argument("--show", action="store_true", help="print each answer")
    args = ap.parse_args()

    system_prompt = load_prompt_from_git(args.prompt_from_git) if args.prompt_from_git else None
    cases = json.load(open(CASES))["cases"]
    sem = asyncio.Semaphore(4)

    async def run(case):
        async with sem:
            return [await answer(case, system_prompt) for _ in range(args.runs)]

    all_runs = await asyncio.gather(*(run(c) for c in cases))
    totals = {"versions": 0, "flagged": 0, "correct": 0}
    for case, runs in zip(cases, all_runs):
        v = f = ok = 0
        for text, cited in runs:
            versions, flagged = judge(case, text, cited, CONFLICT_SENTENCE)
            v += versions
            f += flagged
            ok += versions and flagged
            if args.show:
                print(f"\n--- {case['name']} | cited {cited}\n{text}\n")
        n = len(runs)
        totals["versions"] += v == n
        totals["flagged"] += f == n
        totals["correct"] += ok == n
        print(f"{'PASS' if ok == n else 'FAIL'}  {case['name'][:58]:58} versions {v}/{n}  flagged {f}/{n}")
    n = len(cases)
    print(f"\nversions shown and cited: {totals['versions']}/{n}   "
          f"conflict sentence used correctly: {totals['flagged']}/{n}   "
          f"fully correct: {totals['correct']}/{n}   ({args.runs} run(s) each)")


if __name__ == "__main__":
    asyncio.run(main())
