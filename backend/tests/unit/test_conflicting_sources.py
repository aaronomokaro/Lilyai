"""Conflicting sources: the fixed sentence, its detection, and the dates the model sees."""

from app.agents.output_generation_agent import REFERENCED_OUTPUT_PROMPT
from app.services.answer_sources import CONFLICT_SENTENCE, has_conflict
from app.services.claude_service import REFERENCED_SYSTEM_PROMPT
from app.services.referenced_answers import assign_ids, build_sources_xml


def test_detects_the_sentence_anywhere_and_across_line_breaks():
    assert has_conflict(f"{CONFLICT_SENTENCE} Your guide says £85,000 [D1]; ...")
    assert has_conflict(f"The threshold is set by law [L1].\n\n{CONFLICT_SENTENCE} ...")
    assert has_conflict("THE SOURCES DIFFER\nON THIS POINT. ...")


def test_no_false_positives():
    assert not has_conflict("The threshold is £90,000 [L1].")
    assert not has_conflict("")
    assert not has_conflict(None)
    assert not has_conflict("The sources differ in wording but agree [L1][L2].")


def test_both_prompts_carry_the_exact_sentence():
    assert f'"{CONFLICT_SENTENCE}"' in REFERENCED_SYSTEM_PROMPT
    filled = REFERENCED_OUTPUT_PROMPT.format(
        output_type_label="Executive Briefing", sources_xml="", request="r",
        conflict_sentence=CONFLICT_SENTENCE,
    )
    assert f'"{CONFLICT_SENTENCE}"' in filled
    # A table of past figures is not a conflict.
    for p in (REFERENCED_SYSTEM_PROMPT, filled):
        assert "not a conflict" in p and "legislation is the law" in p


def test_sources_carry_dates():
    results = assign_ids([
        {"source": "law", "chunk_id": "a", "content": "t",
         "payload": {"reference": "VAT Notice 700/1, para 3.1", "source": "gov.uk",
                     "title": "T", "last_updated": "2024-04-01"}},
        {"source": "documents", "chunk_id": "b", "document_id": "d", "content": "u",
         "filename": "guide.pdf", "page_number": 4, "uploaded": "2026-11-07"},
        {"source": "documents", "chunk_id": "c", "document_id": "e", "content": "v",
         "filename": "old.pdf", "page_number": 1},
    ])
    xml = build_sources_xml(results)
    assert "<last_updated>2024-04-01</last_updated>" in xml
    assert "<uploaded>2026-11-07</uploaded>" in xml
    assert xml.count("<uploaded>") == 1  # no date, no tag
