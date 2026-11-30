"""Attribution: source kinds, cases reported in guidance, and the post-check."""

import pytest

from app.services import attribution as a
from app.services.claude_service import REFERENCED_SYSTEM_PROMPT
from app.services.referenced_answers import assign_ids, build_sources_xml, check_citations

LEG = {"id": "L1", "source": "law", "publisher": "legislation.gov.uk", "text": "Food is zero-rated."}
GUIDE = {"id": "L2", "source": "law", "publisher": "gov.uk", "text": "HMRC treats biscuits as food."}
CASE_GUIDE = {
    "id": "L3", "source": "law", "publisher": "gov.uk",
    "text": "In Jaffa Ltd v HMRC [2010] UKFTT 123 (TC) the tribunal held that the product was a cake.",
}
DOC = {"id": "D1", "source": "documents", "filename": "guide.pdf", "text": "x"}
ALL = [LEG, GUIDE, CASE_GUIDE, DOC]


def reasons(answer, citations=ALL):
    return [f["reason"] for f in a.attribution_flags(answer, citations)]


# --- kinds and cases -------------------------------------------------------- #


def test_source_kinds():
    assert a.source_kind("law", "legislation.gov.uk") == "legislation"
    assert a.source_kind("law", "gov.uk") == "hmrc_guidance"
    assert a.source_kind("documents", None) == "user_document"


@pytest.mark.parametrize("text, expected", [
    ("In Jaffa Ltd v HMRC the tribunal held ...", ["Jaffa Ltd v HMRC"]),
    ("See Customs and Excise Commissioners v Ferrero UK Ltd [1997] STC 881.",
     ["Customs and Excise Commissioners v Ferrero UK Ltd"]),
    ("The tribunal found that the supply was of a cake.", ["a court or tribunal decision"]),
    ("Decision TC00896 concerned flapjacks.", ["a court or tribunal decision"]),
    ("Biscuits are zero-rated unless covered in chocolate.", []),
])
def test_reported_cases(text, expected):
    assert a.reported_cases(text) == expected


def test_sources_block_labels_kind_and_reported_case():
    results = assign_ids([
        {"source": "law", "chunk_id": "1", "content": "Food is zero-rated.",
         "payload": {"reference": "VAT Act 1994, Sch. 8", "source": "legislation.gov.uk", "title": "T"}},
        {"source": "law", "chunk_id": "2", "content": CASE_GUIDE["text"],
         "payload": {"reference": "HMRC VAT Food manual, VFOOD6200", "source": "gov.uk", "title": "T"}},
        {"source": "documents", "chunk_id": "3", "document_id": "d", "content": "x",
         "filename": "f.pdf", "page_number": 1},
    ])
    xml = build_sources_xml(results)
    assert '<source id="L1" type="law" kind="legislation">' in xml
    assert '<source id="L2" type="law" kind="hmrc_guidance">' in xml
    assert "<reports_case>Jaffa Ltd v HMRC</reports_case>" in xml
    assert xml.count("<reports_case>") == 1
    assert 'kind="user_document"' in xml
    _, citations, _ = check_citations("A [L1]. B [L2]. C [D1].", results)
    assert [c["kind"] for c in citations] == ["legislation", "hmrc_guidance", "user_document"]
    assert citations[1]["reports_case"] == ["Jaffa Ltd v HMRC"]


def test_prompt_has_the_rule_and_the_bad_example():
    assert "Never write that HMRC held, ruled, decided or confirmed" in REFERENCED_SYSTEM_PROMPT
    assert "HMRC's guidance reports that the tribunal in" in REFERENCED_SYSTEM_PROMPT


# --- sentences -------------------------------------------------------------- #


def test_abbreviations_do_not_end_sentences_and_citations_stay_attached():
    s = a.split_sentences("Under VAT Act 1994, s. 30 and Sch. 8 it is zero-rated. [L1] HMRC agrees [L2].")
    assert [x[1] for x in s] == [
        "Under VAT Act 1994, s. 30 and Sch. 8 it is zero-rated. [L1]",
        "HMRC agrees [L2].",
    ]


# --- the reported failure --------------------------------------------------- #


def test_hmrc_confirmed_in_tribunal_proceedings_is_flagged():
    assert reasons("HMRC confirmed in tribunal proceedings that Jaffa Cakes are cakes [L3].") == [
        "decision_attributed_to_hmrc"
    ]


@pytest.mark.parametrize("sentence", [
    "HMRC held that the product was a cake [L3].",
    "HMRC ruled in the appeal that the product was a cake [L3].",
    "In Jaffa Ltd v HMRC, HMRC won the case [L3].",
])
def test_hmrc_as_decider_is_flagged(sentence):
    assert "decision_attributed_to_hmrc" in reasons(sentence)


# --- correct attributions: no flags ----------------------------------------- #


@pytest.mark.parametrize("answer", [
    "The Act zero-rates food: VAT Act 1994, Sch. 8, Group 1, item 1 [L1].",
    "Under VAT Act 1994, Sch. 8, food is zero-rated [L1].",
    "HMRC's guidance says biscuits are treated as food [L2].",
    "VAT Notice 701/14 says biscuits are food [L2].",
    "HMRC's guidance reports that the tribunal in Jaffa Ltd v HMRC held that the product was a cake [L3].",
    "HMRC's guidance describes Jaffa Ltd v HMRC [L3]. The tribunal held that the product was a cake [L3].",
    "The tribunal held that HMRC had correctly decided the product was a cake, according to HMRC's guidance [L3].",
    "HMRC's guidance says the Act requires registration [L2].",
    "Your document, guide.pdf, states that HMRC accepts this [D1].",
    "The Act provides this, according to your document [D1].",
    "Food is zero-rated [L1]. HMRC treats biscuits as food [L2].",
    "HMRC may assess the tax due [L1].",
    # Mentions the guidance without attributing a statement to it.
    "The legislation does not mention staff entertainment [L1], so this rests on the HMRC guidance.",
    "Because a cake is outside the item [L1], the guidance and the tribunal decision point in different directions.",
    # Capitalised "The guidance" introduces the case.
    "The guidance also refers to Jaffa Ltd v HMRC, where the tribunal held that it was a cake [L3].",
    "HMRC's Food manual says it treats flapjacks as confectionery [L2].",
    "The expenses policy document states that HMRC has confirmed this [D1].",
    "This has no citation, so HMRC held is not checked.",
])
def test_correct_attributions_are_not_flagged(answer):
    assert reasons(answer) == []


# --- wrong attributions ----------------------------------------------------- #


def test_act_attributed_to_guidance_only():
    assert reasons("The Act provides that biscuits are food [L2].") == ["legislation_not_cited"]


def test_guidance_attributed_to_legislation_only():
    assert reasons("HMRC's guidance says food is zero-rated [L1].") == ["guidance_not_cited"]


def test_case_without_a_reporting_source():
    assert reasons("The tribunal held that biscuits are food [L2].") == ["case_without_source"]


def test_case_from_guidance_without_saying_so():
    assert reasons("The tribunal held that the product was a cake [L3].") == [
        "case_not_attributed_to_guidance"
    ]


def test_flags_carry_sentence_message_and_ids():
    (f,) = a.attribution_flags("Food is zero-rated [L1]. HMRC held otherwise [L3].", ALL)
    assert f["sentence"] == "HMRC held otherwise [L3]."
    assert f["message"] == a.REASONS["decision_attributed_to_hmrc"]
    assert f["cited"] == ["L3"]


def test_uploaded_copy_of_guidance_may_be_called_guidance():
    # The user's upload is a saved copy of VAT Notice 700.
    assert reasons("HMRC's VAT Notice 700 says invoices are due within 30 days [D1].") == []


def test_old_citation_with_cut_text_is_not_assumed_to_report_no_case():
    cut = {"id": "L4", "source": "law", "publisher": "gov.uk", "text": "x" * 500}
    assert reasons("In Kathy's Kones Ltd, the tribunal found it was a biscuit [L4].", [cut]) == []
    # HMRC as the decider is still flagged.
    assert reasons("HMRC confirmed in tribunal proceedings that it was a biscuit [L4].", [cut]) == [
        "decision_attributed_to_hmrc"
    ]
    # New citations record reports_case, so nothing is unknown.
    new = dict(cut, kind="hmrc_guidance", reports_case=[])
    assert reasons("The tribunal found it was a biscuit [L4].", [new]) == ["case_without_source"]


def test_older_answers_without_ids_are_not_checked():
    assert a.attribution_flags("HMRC held X [Document: a.pdf, Page: 1, Chunk: 2].", [{"filename": "a.pdf"}]) == []
