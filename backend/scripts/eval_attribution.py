"""
Attribution evaluation.

  python scripts/eval_attribution.py --runs 3                 # after (working tree)
  python scripts/eval_attribution.py --runs 3 --before HEAD   # prompt and sources block as committed
  python scripts/eval_attribution.py --conflict-answers 3     # post-check over the conflict eval answers
  python scripts/eval_attribution.py --stored                 # post-check over stored answers (read only)

Cases (tests/eval/attribution_cases.json) pass when the answer has no
post-check flags, matches every must_match pattern and no must_not_match
pattern. The pattern checks are independent of the post-check, so the
post-check is not marking its own work. --show prints every answer and flag
for reading by hand: a flag on a correctly attributed sentence is a false
flag.

Calls the live answer model (except --stored); writes nothing.
"""

import argparse
import asyncio
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from app.services import claude_service  # noqa: E402
from app.services.attribution import attribution_flags  # noqa: E402
from app.services.referenced_answers import build_sources_xml, check_citations  # noqa: E402
from eval_conflicts import to_results  # noqa: E402

CASES = os.path.join(ROOT, "tests", "eval", "attribution_cases.json")
CONFLICT_CASES = os.path.join(ROOT, "tests", "eval", "conflict_cases.json")


def module_at(rev, path, name):
    src = subprocess.check_output(["git", "show", f"{rev}:backend/{path}"], cwd=ROOT).decode()
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
        f.write(src)
    spec = importlib.util.spec_from_file_location(name, f.name)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


async def answer(case, prompt=None, xml_fn=build_sources_xml):
    results = to_results(case["sources"])
    kwargs = {"system_prompt": prompt} if prompt else {}
    text = ""
    async for t in claude_service.generate_referenced_answer(
        question=case["question"], sources_xml=xml_fn(results), **kwargs
    ):
        text += t
    # Citations are always built by the current code, so the post-check sees
    # the same source kinds before and after.
    cleaned, citations, _ = check_citations(text, results)
    return cleaned, citations


def judge(case, text, flags):
    missing = [p for p in case.get("must_match", []) if not re.search(p, text)]
    present = [p for p in case.get("must_not_match", []) if re.search(p, text)]
    return not flags and not missing and not present, missing, present


async def run_cases(runs, before, show):
    prompt, xml_fn = None, build_sources_xml
    if before:
        prompt = module_at(before, "app/services/claude_service.py", "cs_before").REFERENCED_SYSTEM_PROMPT
        xml_fn = module_at(before, "app/services/referenced_answers.py", "ra_before").build_sources_xml
    cases = json.load(open(CASES))["cases"]
    sem = asyncio.Semaphore(4)

    async def run(case):
        async with sem:
            return [await answer(case, prompt, xml_fn) for _ in range(runs)]

    all_runs = await asyncio.gather(*(run(c) for c in cases))
    passed = flagged_answers = pattern_fail = 0
    for case, results in zip(cases, all_runs):
        ok_n = 0
        for text, citations in results:
            flags = attribution_flags(text, citations)
            ok, missing, present = judge(case, text, flags)
            ok_n += ok
            flagged_answers += bool(flags)
            pattern_fail += bool(missing or present)
            if show:
                print(f"\n--- {case['name']}\n{text}")
                for f in flags:
                    print(f"  FLAG {f['reason']}: {f['sentence']}")
                for p in missing:
                    print(f"  MISSING {p}")
                for p in present:
                    print(f"  WRONG WORDING {p}")
        passed += ok_n == len(results)
        print(f"{'PASS' if ok_n == len(results) else 'FAIL'}  {case['name'][:60]:60} {ok_n}/{len(results)}")
    total = len(cases) * runs
    print(f"\ncases fully correct: {passed}/{len(cases)}   answers with post-check flags: "
          f"{flagged_answers}/{total}   answers failing the wording patterns: {pattern_fail}/{total}"
          f"   ({runs} run(s) each{', before = ' + before if before else ''})")


async def run_conflict_answers(runs):
    cases = json.load(open(CONFLICT_CASES))["cases"]
    sem = asyncio.Semaphore(4)

    async def run(case):
        async with sem:
            return [await answer(case) for _ in range(runs)]

    all_runs = await asyncio.gather(*(run(c) for c in cases))
    n = 0
    flags_total = []
    for case, results in zip(cases, all_runs):
        for text, citations in results:
            n += 1
            for f in attribution_flags(text, citations):
                flags_total.append((case["name"], f, text))
    print(f"conflict eval answers checked: {n}; flags: {len(flags_total)}")
    for name, f, text in flags_total:
        print(f"\n--- {name}\nFLAG {f['reason']}: {f['sentence']}\n(answer)\n{text}")


def run_stored(show):
    from sqlalchemy import text as sql

    from app.core.database import SessionLocal

    db = SessionLocal()
    rows = db.execute(sql(
        "SELECT id, content, citations FROM conversation_turns "
        "WHERE role = 'assistant' AND jsonb_array_length(citations) > 0 ORDER BY created_at"
    )).all()
    db.close()
    checked = with_ids = 0
    flagged = []
    for rid, content, citations in rows:
        checked += 1
        if not any(c.get("id") for c in citations):
            continue  # older [Document: ...] answers have no ids: not checked
        with_ids += 1
        for f in attribution_flags(content, citations):
            flagged.append((rid, f, content))
    print(f"stored answers with citations: {checked}; with source ids (checkable): {with_ids}; "
          f"flags: {len(flagged)} in {len({r for r, _, _ in flagged})} answers")
    for rid, f, content in flagged:
        print(f"\n--- turn {rid}\nFLAG {f['reason']}: {f['sentence']}")
        if show:
            print(f"(answer)\n{content}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--before", help="git revision whose prompt and sources block to use")
    ap.add_argument("--conflict-answers", type=int, metavar="RUNS")
    ap.add_argument("--stored", action="store_true")
    ap.add_argument("--show", action="store_true")
    args = ap.parse_args()
    if args.stored:
        run_stored(args.show)
    elif args.conflict_answers:
        asyncio.run(run_conflict_answers(args.conflict_answers))
    else:
        asyncio.run(run_cases(args.runs, args.before, args.show))


if __name__ == "__main__":
    main()
