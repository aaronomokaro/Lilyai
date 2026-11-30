"""
Splitting and reference-building for the official law library.

Fixtures in fixtures/law_library/ are trimmed copies of the real sources
(legislation.gov.uk CLML for the VAT Act 1994, GOV.UK Content API JSON for the
HMRC notices), so these tests exercise the real markup, not a guess at it.

In vat_act_sample.xml the amendment/footnote ids (ChangeId, CommentaryRef, Ref)
are renamed from "key-<32 hex>" to "ref-<32 hex>": the original form matches
GitHub's Mailgun API key pattern and is blocked by push protection. The parser
never reads these ids, so the rename does not affect any test. Apply the same
rename if the samples are ever regenerated.
"""

import json
import uuid
from pathlib import Path

import pytest

from app.services.law_parsing import (
    LAW_LIBRARY_NAMESPACE,
    MAX_PIECE_CHARS,
    SOURCE_GOVUK,
    SOURCE_LEGISLATION,
    WITHHELD_NOTE,
    _num_key,
    is_repealed_text,
    make_point_id,
    manual_doc_key,
    mark_repealed_lines,
    parse_govuk_notice,
    parse_manual_page,
    parse_vat_act,
    parse_vat_regulations,
    split_for_length,
)

FIXTURES = Path(__file__).parent / "fixtures" / "law_library"
LEG = "https://www.legislation.gov.uk/ukpga/1994/23"


@pytest.fixture(scope="module")
def act():
    return parse_vat_act((FIXTURES / "vat_act_sample.xml").read_bytes())


@pytest.fixture(scope="module")
def by_ref(act):
    out = {}
    for p in act:
        out.setdefault(p.reference, []).append(p)
    return out


def notice(name, number):
    return parse_govuk_notice(json.loads((FIXTURES / name).read_text()), number)


def one(by_ref, reference):
    assert reference in by_ref, f"missing {reference!r}"
    assert len(by_ref[reference]) == 1
    return by_ref[reference][0]


# --------------------------------------------------------------------------- #
# VAT Act 1994: sections
# --------------------------------------------------------------------------- #


def test_act_document_metadata(act):
    assert {p.source for p in act} == {SOURCE_LEGISLATION}
    assert {p.title for p in act} == {"Value Added Tax Act 1994"}
    assert {p.last_updated for p in act} == {"2026-10-07"}
    assert {p.doc_key for p in act} == {"vat-act-1994"}


def test_short_section_is_one_piece(by_ref):
    s1 = one(by_ref, "VAT Act 1994, s.1")
    assert s1.url == f"{LEG}/section/1"
    assert s1.heading == "Value added tax"
    assert s1.text.startswith("(1) Value added tax shall be charged")
    assert not any(r.startswith("VAT Act 1994, s.1(") for r in by_ref)


def test_repealed_sub_paragraph_is_marked_not_dotted(by_ref):
    text = one(by_ref, "VAT Act 1994, s.1").text
    assert "(b) [repealed]" in text
    assert ". . . ." not in text


def test_long_section_splits_by_subsection(by_ref):
    assert "VAT Act 1994, s.30" not in by_ref
    s30_2 = one(by_ref, "VAT Act 1994, s.30(2)")
    assert s30_2.url == f"{LEG}/section/30/2"
    assert s30_2.heading == "Zero-rating"
    assert s30_2.text.startswith(
        "A supply of goods or services is zero-rated by virtue of this subsection"
    )
    subsections = [r for r in by_ref if r.startswith("VAT Act 1994, s.30(")]
    assert subsections[:4] == [
        "VAT Act 1994, s.30(1)",
        "VAT Act 1994, s.30(2)",
        "VAT Act 1994, s.30(2A)",
        "VAT Act 1994, s.30(3)",
    ]


def test_inserted_text_is_kept(by_ref):
    # s.30(2A) was inserted by a later Act (an <Addition> in the XML).
    text = one(by_ref, "VAT Act 1994, s.30(2A)").text
    assert "applying a treatment or process to another person" in text


def test_nested_numbering_is_rendered(by_ref):
    text = one(by_ref, "VAT Act 1994, s.30(1)").text
    assert "\n(a) no VAT shall be charged on the supply; but" in text


def test_fully_repealed_section_is_skipped(by_ref):
    assert not any(r.startswith("VAT Act 1994, s.32") for r in by_ref)


# --------------------------------------------------------------------------- #
# VAT Act 1994: schedules
# --------------------------------------------------------------------------- #


def test_ordinary_schedule_paragraph(by_ref):
    p = one(by_ref, "VAT Act 1994, Sch. 1, para 1(1)")
    assert p.url == f"{LEG}/schedule/1/paragraph/1/1"
    assert p.heading == "Liability to be registered"


def test_group_items_by_crossheading(by_ref):
    item1 = one(by_ref, "VAT Act 1994, Sch. 8, Group 1, item 1")
    assert item1.text == "Food of a kind used for human consumption."
    assert item1.heading == "Food"
    assert item1.url == (
        f"{LEG}/schedule/8/part/II/chapter/1/crossheading/general-items/paragraph/1"
    )
    excepted = one(by_ref, "VAT Act 1994, Sch. 8, Group 1, excepted item 2")
    assert excepted.text.startswith("Confectionery, not including cakes or biscuits")
    overriding = one(by_ref, "VAT Act 1994, Sch. 8, Group 1, overriding item 4")
    assert overriding.text.startswith("Tea, maté, herbal teas")


def test_group_notes_are_their_own_pieces(by_ref):
    note3 = one(by_ref, "VAT Act 1994, Sch. 8, Group 1, Note 3")
    assert (
        note3.url
        == f"{LEG}/schedule/8/part/II/chapter/1#schedule-8-paragraph-wrapper1-3"
    )
    assert note3.heading == "Food (Notes)"
    assert note3.text.startswith(
        "A supply of anything in the course of catering includes"
    )
    notes = [r for r in by_ref if r.startswith("VAT Act 1994, Sch. 8, Group 1, Note ")]
    assert notes == [
        f"VAT Act 1994, Sch. 8, Group 1, Note {n}"
        for n in ["1", "2", "3", "3A", "3B", "3C", "3D", "4", "5", "6", "7"]
    ]


def test_group_preamble_is_kept(by_ref):
    pre = one(by_ref, "VAT Act 1994, Sch. 8, Group 1")
    assert pre.text.startswith("The supply of anything comprised in the general items")
    assert pre.url == f"{LEG}/schedule/8/part/II/chapter/1"


def test_z_inserted_items_do_not_restart_numbering(by_ref):
    # Group 8 items run 6, 6ZA, 6ZB, 6A, 7: 6A and 7 are items, not Notes.
    for n in ("6", "6ZA", "6ZB", "6A", "7", "12"):
        one(by_ref, f"VAT Act 1994, Sch. 8, Group 8, item {n}")
    one(by_ref, "VAT Act 1994, Sch. 8, Group 8, Note A1")
    assert "VAT Act 1994, Sch. 8, Group 8, Note 7" in by_ref
    assert (
        one(by_ref, "VAT Act 1994, Sch. 8, Group 8, item 7").text
        == "Pilotage services."
    )


def test_single_unnumbered_note(by_ref):
    note = one(by_ref, "VAT Act 1994, Sch. 8, Group 9, Note")
    assert note.text.startswith("This Group does not include")


def test_schedule_7a_notes_under_descriptive_headings(by_ref):
    refs = [r for r in by_ref if r.startswith("VAT Act 1994, Sch. 7A, Group 1")]
    assert refs == ["VAT Act 1994, Sch. 7A, Group 1, item 1"] + [
        f"VAT Act 1994, Sch. 7A, Group 1, Note {n}" for n in range(1, 8)
    ]
    note1 = one(by_ref, "VAT Act 1994, Sch. 7A, Group 1, Note 1")
    assert "Matters included or not included in the supplies" in note1.heading


def test_superseded_versions_are_excluded(by_ref):
    # Sch. 9 Group 12 also carries an old Notes block that ended in 2000
    # (Match="false", RestrictEndDate="2000-04-01"). Only the current one is kept.
    notes = [r for r in by_ref if r.startswith("VAT Act 1994, Sch. 9, Group 12, Note")]
    assert notes == [f"VAT Act 1994, Sch. 9, Group 12, Note {n}" for n in range(1, 8)]
    all_text = " ".join(p.text for ps in by_ref.values() for p in ps)
    assert "fête, ball, bazaar" not in all_text


# --------------------------------------------------------------------------- #
# Whole-Act invariants
# --------------------------------------------------------------------------- #


def test_ids_unique_and_deterministic(act):
    ids = [p.point_id for p in act]
    assert len(ids) == len(set(ids))
    again = parse_vat_act((FIXTURES / "vat_act_sample.xml").read_bytes())
    assert [p.point_id for p in again] == ids


def test_point_id_is_uuid5_of_reference():
    expected = str(
        uuid.uuid5(LAW_LIBRARY_NAMESPACE, "vat-act-1994|VAT Act 1994, s.1|0")
    )
    assert make_point_id("vat-act-1994", "VAT Act 1994, s.1", 0) == expected
    assert make_point_id("vat-act-1994", "VAT Act 1994, s.1", 1) != expected


def test_pieces_fit_and_link_to_legislation(act):
    for p in act:
        assert p.text.strip()
        assert len(p.text) <= MAX_PIECE_CHARS
        assert p.url.startswith(LEG + "/")


def test_payload_fields(by_ref):
    payload = one(by_ref, "VAT Act 1994, s.30(2)").payload()
    for key in ("source", "title", "reference", "url", "last_updated", "text"):
        assert payload[key]
    assert payload["reference"] == "VAT Act 1994, s.30(2)"
    assert len(payload["content_hash"]) == 64


def test_embedding_text_leads_with_reference_and_heading(by_ref):
    p = one(by_ref, "VAT Act 1994, s.30(2)")
    assert p.embedding_text.startswith("VAT Act 1994, s.30(2) — Zero-rating\n")


def test_content_hash_changes_with_text(by_ref):
    import dataclasses

    p = one(by_ref, "VAT Act 1994, s.30(2)")
    changed = dataclasses.replace(p, text=p.text + " Amended.")
    assert changed.content_hash != p.content_hash
    assert changed.point_id == p.point_id


# --------------------------------------------------------------------------- #
# HMRC notices (GOV.UK Content API)
# --------------------------------------------------------------------------- #


def test_notice_numbered_paragraphs_and_urls():
    ps = notice("notice_700_65_sample.json", "700/65")
    assert {p.source for p in ps} == {SOURCE_GOVUK}
    assert {p.doc_key for p in ps} == {"vat-notice-700-65"}
    assert ps[0].title == "Business entertainment (VAT Notice 700/65)"
    assert ps[0].last_updated == "2026-06-03T08:50:11+01:00"
    refs = [p.reference for p in ps if p.part == 0]
    assert refs[:3] == [
        "VAT Notice 700/65, para 1.1",
        "VAT Notice 700/65, para 1.2",
        "VAT Notice 700/65, para 2.1",
    ]
    p26 = [p for p in ps if p.reference == "VAT Notice 700/65, para 2.6"][0]
    assert (
        p26.url
        == "https://www.gov.uk/guidance/business-entertainment-and-vat-notice-70065#para2-6"
    )
    assert (
        p26.heading
        == "Business entertainment — Business entertainment provided to overseas customers"
    )


def test_notice_unnumbered_subheadings_stay_with_their_paragraph():
    ps = notice("notice_700_65_sample.json", "700/65")
    text = "\n".join(p.text for p in ps if p.reference == "VAT Notice 700/65, para 2.6")
    assert "Examples of the treatment of business entertainment" in text
    assert "Corporate hospitality events" in text


def test_notice_preamble_and_boilerplate_are_dropped():
    ps = notice("notice_700_65_sample.json", "700/65")
    all_text = "\n".join(p.text for p in ps)
    assert "This notice cancels and replaces" not in all_text  # "Detail" preamble
    assert "HMRC Charter" not in all_text  # "Your rights and obligations"
    assert "how to complain to HMRC" not in all_text  # "Putting things right"


def test_notice_list_items_are_rendered():
    ps = notice("notice_700_65_sample.json", "700/65")
    p21 = [p for p in ps if p.reference == "VAT Notice 700/65, para 2.1"][0]
    assert "\n- entertainment is provided — see paragraph 2.2" in p21.text


def test_html_publication_notice_uses_attachment_url():
    ps = notice("notice_700_1_sample.json", "700/1")
    p13 = [p for p in ps if p.reference == "VAT Notice 700/1, para 1.3"][0]
    assert p13.url == (
        "https://www.gov.uk/government/publications/vat-notice-7001-should-i-be-registered-for-vat"
        "/vat-notice-7001-should-i-be-registered-for-vat#force-of-law"
    )
    # Headings use a non-breaking space after the number ("1.3\xa0Force of law").
    assert p13.heading == "Introduction — Force of law"


def test_third_level_numbered_paragraphs():
    refs = [p.reference for p in notice("notice_700_sample.json", "700")]
    assert "VAT Notice 700, para 1.2.1" in refs
    assert "VAT Notice 700, para 1.4.2" in refs


def test_long_notice_section_split_into_parts_with_same_reference():
    ps = [
        p
        for p in notice("notice_700_sample.json", "700")
        if p.reference == "VAT Notice 700, section 28"
    ]
    assert [p.part for p in ps] == [0, 1]
    assert len({p.point_id for p in ps}) == 2
    assert all(len(p.text) <= MAX_PIECE_CHARS for p in ps)
    assert " | " in "\n".join(p.text for p in ps)  # table rows rendered


def test_notice_ids_unique():
    for name, number in [
        ("notice_700_sample.json", "700"),
        ("notice_700_1_sample.json", "700/1"),
        ("notice_700_65_sample.json", "700/65"),
    ]:
        ids = [p.point_id for p in notice(name, number)]
        assert len(ids) == len(set(ids))


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def test_split_for_length_respects_limit_and_keeps_text():
    text = "\n".join(f"Line {i}. " + "word " * 60 for i in range(30))
    parts = split_for_length(text, max_chars=500)
    assert all(len(p) <= 500 for p in parts)
    assert " ".join(" ".join(parts).split()) == " ".join(text.split())


def test_split_for_length_short_text_untouched():
    assert split_for_length("short") == ["short"]


def test_mark_repealed_lines():
    assert (
        mark_repealed_lines("(a) kept\n(b) . . . . .\n. . . .")
        == "(a) kept\n(b) [repealed]"
    )


@pytest.mark.parametrize(
    "text,expected",
    [
        (". . . . . . .", True),
        ("(1) [repealed]\n(2) [repealed]", True),
        ("Gold.", False),
        ("(a) Pilotage services.", False),
    ],
)
def test_is_repealed_text(text, expected):
    assert is_repealed_text(text) is expected


def test_num_key_legislation_order():
    order = ["1", "2", "2A", "6", "6ZA", "6ZB", "6A", "6B", "7", "10"]
    assert sorted(order, key=_num_key) == order


def test_supplement_is_cited_like_the_main_notice():
    ps = notice("notice_700_1_supplement_sample.json", "700/1 supplement")
    assert {p.doc_key for p in ps} == {"vat-notice-700-1-supplement"}
    refs = [p.reference for p in ps if p.part == 0]
    assert refs[:3] == [
        "VAT Notice 700/1 supplement, para 1.1",
        "VAT Notice 700/1 supplement, para 1.2",
        "VAT Notice 700/1 supplement, para 2.1",
    ]
    p22 = [p for p in ps if p.reference == "VAT Notice 700/1 supplement, para 2.2"][0]
    assert p22.heading == "Registration limits — taxable supplies — Previous thresholds"
    assert p22.url.endswith("/vat-notice-7001-supplement--2#previous-thresholds")
    all_text = "\n".join(p.text for p in ps)
    assert "This is a supplement to Notices 700/1" not in all_text  # Foreword dropped


def test_link_fields_in_payload_default_unchecked(by_ref):
    payload = one(by_ref, "VAT Act 1994, s.1").payload()
    assert payload["link_status"] is None and payload["link_checked"] is None


def test_sub_paragraph_heading_includes_parent_paragraph_title():
    ps = notice("notice_700_sample.json", "700")
    p = [p for p in ps if p.reference == "VAT Notice 700, para 1.2.1"][0]
    assert p.heading == "Overview — Other helpful notices — Introductory information"
    # The parent 1.2 has no text of its own, so it has no piece.
    assert not any(p.reference == "VAT Notice 700, para 1.2" for p in ps)


# --------------------------------------------------------------------------- #
# URL fixes found by the live link check (2026-11-29)
# --------------------------------------------------------------------------- #


def test_numbered_notes_link_to_anchor_on_group_page(act):
    # The Notes' own ".../paragraph/wrapperN/M" URIs redirect to a page that only
    # shows Note 1, so every Note links to its anchor on the Group's page.
    group_pages = {
        "Sch. 8, Group 1": f"{LEG}/schedule/8/part/II/chapter/1",
        "Sch. 8, Group 8": f"{LEG}/schedule/8/part/II/chapter/8",
        "Sch. 9, Group 12": f"{LEG}/schedule/9/part/II/chapter/12",
    }
    seen = 0
    for p in act:
        for group, page in group_pages.items():
            if p.reference.startswith(f"VAT Act 1994, {group}, Note "):
                seen += 1
                assert p.url.startswith(page + "#"), p.reference
                assert "wrapper" not in p.url.split("#")[0], p.reference
    assert seen == 11 + 22 + 7


def test_note_anchor_is_the_note_element_id(by_ref):
    assert one(by_ref, "VAT Act 1994, Sch. 8, Group 8, Note B1").url == (
        f"{LEG}/schedule/8/part/II/chapter/8"
        "#schedule-8-part-II-chapter-8-paragraph-wrapper5-B1"
    )
    assert one(by_ref, "VAT Act 1994, Sch. 9, Group 12, Note 4").url == (
        f"{LEG}/schedule/9/part/II/chapter/12#schedule-9-paragraph-wrapper21-4"
    )


def test_unnumbered_single_note_keeps_its_working_url(by_ref):
    # Verified ok by the live check; not changed.
    assert one(by_ref, "VAT Act 1994, Sch. 8, Group 9, Note").url == (
        f"{LEG}/schedule/8/part/II/chapter/9/paragraph/wrapper6n1"
    )


def test_sub_paragraph_with_misplaced_uri_links_to_anchor_on_parent_page(by_ref):
    # Sch. 13 para 1's sub-paragraphs carry URIs (.../schedule/13/paragraph/1/N)
    # that are not under the paragraph's own URI and return 404.
    page = f"{LEG}/schedule/13/part/crossheading/general-provisions/paragraph/1"
    for n in range(1, 5):
        p = one(by_ref, f"VAT Act 1994, Sch. 13, para 1({n})")
        assert p.url == f"{page}#schedule-13-paragraph-1-{n}"


def test_ordinary_subsections_keep_their_own_url(by_ref):
    # Their URIs sit under the parent's, and legislation.gov.uk redirects them
    # to the parent page's anchor (verified by the live check).
    assert one(by_ref, "VAT Act 1994, s.30(2)").url == f"{LEG}/section/30/2"
    assert one(by_ref, "VAT Act 1994, Sch. 1, para 1(1)").url == (
        f"{LEG}/schedule/1/paragraph/1/1"
    )


def test_no_legislation_url_uses_a_wrapper_path(act):
    for p in act:
        if ", Note " in p.reference:
            assert "/paragraph/wrapper" not in p.url, (p.reference, p.url)


def test_nested_list_items_are_not_repeated():
    from lxml import html

    from app.services.law_parsing import _html_block_text

    el = html.fragment_fromstring(
        "<ul><li>outer one<ul><li>inner a</li><li>inner b</li></ul></li><li>outer two</li></ul>"
    )
    assert _html_block_text(el) == [
        "- outer one",
        "  - inner a",
        "  - inner b",
        "- outer two",
    ]


# --------------------------------------------------------------------------- #
# VAT Regulations 1995 (SI 1995/2518)
# --------------------------------------------------------------------------- #

REGS = "https://www.legislation.gov.uk/uksi/1995/2518"


@pytest.fixture(scope="module")
def regs_by_ref():
    out = {}
    for p in parse_vat_regulations((FIXTURES / "vat_regs_sample.xml").read_bytes()):
        out.setdefault(p.reference, []).append(p)
    return out


def test_regulations_metadata(regs_by_ref):
    pieces = [p for ps in regs_by_ref.values() for p in ps]
    assert {p.source for p in pieces} == {SOURCE_LEGISLATION}
    assert {p.doc_key for p in pieces} == {"vat-regulations-1995"}
    assert {p.title for p in pieces} == {"The Value Added Tax Regulations 1995"}
    assert {p.last_updated for p in pieces} == {"2026-08-04"}


def test_short_regulation_is_one_piece(regs_by_ref):
    reg3 = one(regs_by_ref, "VAT Regulations 1995, reg. 3")
    assert reg3.url == f"{REGS}/regulation/3"
    assert reg3.heading == "Revocations and savings"


def test_long_regulation_splits_by_paragraph(regs_by_ref):
    assert "VAT Regulations 1995, reg. 13" not in regs_by_ref
    p = one(regs_by_ref, "VAT Regulations 1995, reg. 13(1)")
    # SI pages have no anchor for paragraph (1), so link to the regulation.
    assert p.url == f"{REGS}/regulation/13"
    assert p.heading == "Obligation to provide a VAT invoice"
    assert p.text.startswith("Save as otherwise provided in these Regulations")
    refs = [r for r in regs_by_ref if r.startswith("VAT Regulations 1995, reg. 13(")]
    assert refs[:3] == [
        "VAT Regulations 1995, reg. 13(1)",
        "VAT Regulations 1995, reg. 13(1ZA)",
        "VAT Regulations 1995, reg. 13(1A)",
    ]


def test_lone_editorial_dash_is_dropped(regs_by_ref):
    # reg. 13 opens with a bare "—" in the XML; it must not become a piece or a line.
    for ps in regs_by_ref.values():
        for p in ps:
            assert p.text.strip() not in ("—", "-", "–")
            assert "\n—\n" not in f"\n{p.text}\n"


def test_repealed_regulation_is_skipped(regs_by_ref):
    assert not any(r.startswith("VAT Regulations 1995, reg. A13") for r in regs_by_ref)


def test_regulations_schedule_paragraph_and_fallback_heading(regs_by_ref):
    p = one(regs_by_ref, "VAT Regulations 1995, Sch. 1A, para 1")
    assert p.url == f"{REGS}/schedule/1A/paragraph/1"
    # Sch. 1A has no title; its heading falls back to the provision it serves.
    assert p.heading == "Regulation 145F"


def test_act_schedule_paragraph_gets_schedule_title_as_heading(by_ref):
    p = one(by_ref, "VAT Act 1994, Sch. 1, para 3")
    assert p.heading  # from its own sub-heading or, failing that, the Schedule title


# --------------------------------------------------------------------------- #
# HMRC internal manuals (GOV.UK Content API)
# --------------------------------------------------------------------------- #


def manual_pages(code):
    data = json.loads((FIXTURES / f"manual_{code.lower()}_sample.json").read_text())
    return data["root"], {p["details"]["section_id"]: p for p in data["pages"]}


CITES = {
    "VIT": "HMRC VAT Input Tax manual",
    "VBNB": "HMRC VAT Business/Non-Business manual",
    "VFOOD": "HMRC VAT Food manual",
    "VATREC": "HMRC VAT Traders' Records manual",
}


def parse_page(code, section_id):
    root, pages = manual_pages(code)
    return parse_manual_page(pages[section_id], CITES[code], code, root["title"])


def test_manual_page_reference_url_and_metadata():
    (p,) = parse_page("VIT", "VIT13200")
    assert p.reference == "HMRC VAT Input Tax manual, VIT13200"
    assert p.url == "https://www.gov.uk/hmrc-internal-manuals/vat-input-tax/vit13200"
    assert p.source == SOURCE_GOVUK
    assert p.doc_key == "hmrc-manual-vit"
    assert p.title == "VAT Input Tax"
    assert p.heading == "VAT Input Tax basics: reasons for input tax restrictions"
    assert p.last_updated == "2022-06-30T12:39:40+01:00"
    assert p.text.startswith("The input tax restrictions are in place")


def test_long_manual_page_split_into_parts_with_same_reference():
    ps = parse_page("VIT", "VIT13500")
    assert [p.part for p in ps] == [0, 1]
    assert {p.reference for p in ps} == {"HMRC VAT Input Tax manual, VIT13500"}
    assert len({p.point_id for p in ps}) == 2
    assert all(len(p.text) <= MAX_PIECE_CHARS for p in ps)


@pytest.mark.parametrize(
    "code,section_id,why",
    [
        ("VIT", "VIT10000", "contents page with no text of its own"),
        ("VBNB", "VBNB10000", "contents page with no text of its own"),
        ("VIT", "VIT05000", "standard HMRC Data Protection page"),
        ("VIT", "VIT11000", "archived-page stub"),
        ("VIT", "VIT10800", "entirely withheld under FOI"),
        ("VBNB", "VBNB57200", "entirely withheld under FOI"),
    ],
)
def test_manual_pages_without_usable_text_produce_no_piece(code, section_id, why):
    assert parse_page(code, section_id) == [], why


def test_partly_withheld_page_keeps_text_and_notes_the_gap():
    (p,) = parse_page("VATREC", "VATREC15072")
    assert p.reference == "HMRC VAT Traders' Records manual, VATREC15072"
    assert WITHHELD_NOTE in p.text
    assert "This content has been withheld" not in p.text
    assert "debt due to the Crown" in p.text


def test_manual_table_rendered_as_rows():
    (p,) = parse_page("VFOOD", "VFOOD3680")
    assert p.reference == "HMRC VAT Food manual, VFOOD3680"
    assert "Animal | Date | VAT" in p.text


def test_manual_doc_keys():
    assert manual_doc_key("VIT") == "hmrc-manual-vit"
    assert manual_doc_key("VATREC") == "hmrc-manual-vatrec"


def test_archived_stub_rule_keeps_longer_pages_that_mention_archiving():
    page = {
        "base_path": "/hmrc-internal-manuals/vat-input-tax/vit99999",
        "title": "Example",
        "details": {
            "section_id": "VIT99999",
            "body": "<p>Page archived guidance used to say X. "
            + "Detail. " * 80
            + "</p>",
        },
    }
    assert len(parse_manual_page(page, CITES["VIT"], "VIT", "VAT Input Tax")) == 1


def test_top_of_page_links_are_dropped():
    page = {
        "base_path": "/hmrc-internal-manuals/vat-business-non-business/vbnb99999",
        "title": "Example",
        "details": {
            "section_id": "VBNB99999",
            "body": '<p>First part.</p><p><a href="#Top">Top of page</a></p>'
            '<h2>Next</h2><p>Second part.<a href="#Top">Top of page</a> Third.</p>',
        },
    }
    (p,) = parse_manual_page(page, CITES["VBNB"], "VBNB", "VAT Business/Non-Business")
    assert "Top of page" not in p.text
    assert "First part." in p.text and "Second part. Third." in p.text
