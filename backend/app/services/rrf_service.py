from typing import List

RRF_K = 60


def rrf_merge(ranked_lists: List[List[dict]], top_k: int) -> List[dict]:
    """
    Reciprocal rank fusion over any number of ranked lists: each result scores
    1 / (RRF_K + rank) in every list it appears in, and the totals decide the
    order. Results are matched across lists by chunk_id; the first copy seen
    is kept, so a result keeps its fields (including its "source" label).
    """
    scores = {}
    for results in ranked_lists:
        for rank, chunk in enumerate(results):
            chunk_id = chunk["chunk_id"]
            if chunk_id not in scores:
                scores[chunk_id] = {"chunk": chunk, "score": 0.0}
            scores[chunk_id]["score"] += 1 / (RRF_K + rank + 1)

    # Sort by combined RRF score descending (stable: ties keep first-seen order)
    sorted_chunks = sorted(scores.values(), key=lambda x: x["score"], reverse=True)
    return [item["chunk"] for item in sorted_chunks[:top_k]]


def reciprocal_rank_fusion(
    bm25_results: List[dict],
    semantic_results: List[dict],
    top_k: int,
) -> List[dict]:
    return rrf_merge([bm25_results, semantic_results], top_k)
