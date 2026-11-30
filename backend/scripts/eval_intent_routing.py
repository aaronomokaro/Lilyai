"""
Run the labelled routing cases against the live intent classifier and report
which workflow each request reaches, given its source choice.

    python scripts/eval_intent_routing.py            # all cases, 1 run each
    python scripts/eval_intent_routing.py --runs 3   # repeat to see wobble

Read only: calls the classifier model, touches no database.
A case passes only if every run reaches the expected workflow.
"""

import argparse
import asyncio
import json
import os
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.agents import orchestrator_agent as orch  # noqa: E402

CASES = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "tests",
    "eval",
    "intent_routing_cases.json",
)

# Workflows orchestrate() routes to by name; anything else is a query.
_ROUTED = {
    "query", "risk_analysis", "generate_output", "extract_clauses",
    "compare_versions", "aggregate_data", "generate_references",
    "send_email", "save_to_drive",
}


async def route(request: str, sources: str) -> str:
    if hasattr(orch, "decide_route"):
        return (await orch.decide_route(request, sources)).route
    # The routing before decide_route existed: law is always a query;
    # otherwise the classifier's label, with unknown/unhandled as a query.
    if sources == "law":
        return "query"
    intent = await orch.classify_intent(request)
    return intent if intent in _ROUTED else "query"


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=1)
    args = parser.parse_args()

    cases = json.load(open(CASES))["cases"]
    sem = asyncio.Semaphore(6)

    async def one(c):
        async with sem:
            return [await route(c["request"], c["sources"]) for _ in range(args.runs)]

    results = await asyncio.gather(*(one(c) for c in cases))

    passed = 0
    by_kind = defaultdict(lambda: [0, 0])
    for c, got in zip(cases, results):
        ok = all(g == c["expected"] for g in got)
        passed += ok
        by_kind[c["kind"]][0] += ok
        by_kind[c["kind"]][1] += 1
        shown = ", ".join(f"{k}x{n}" if n > 1 else k for k, n in Counter(got).items())
        print(
            f"{'PASS' if ok else 'FAIL'}  [{c['sources']:9}] {c['request'][:58]:58} "
            f"expected {c['expected']:19} got {shown}"
        )
    print(f"\n{passed}/{len(cases)} cases passed ({args.runs} run(s) each)")
    for kind, (p, n) in by_kind.items():
        print(f"  {kind:28} {p}/{n}")


if __name__ == "__main__":
    asyncio.run(main())
