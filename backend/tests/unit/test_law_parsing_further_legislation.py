"""
Finance Act 2008 Sch. 41, Finance Act 2009 Schs. 53 and 54, and the VAT
(Input Tax) Order 1992, parsed from trimmed real legislation.gov.uk XML
(schedule-only documents for the Finance Acts; "key-" ids renamed "ref-").
"""

from pathlib import Path

import pytest

from app.services import law_parsing as lp

FIXTURES = Path(__file__).parent / "fixtures" / "law_library"


def parsed(fn, name):
    return fn((FIXTURES / name).read_bytes())


@pytest.fixture(scope="module")
def sch41():
    return {p.reference: p for p in parsed(lp.parse_finance_act_2008_sch41, "fa2008_sch41_sample.xml")}


@pytest.fixture(scope="module")
def order():
    return {p.reference: p for p in parsed(lp.parse_vat_input_tax_order, "input_tax_order_sample.xml")}


# --------------------------------------------------------------------------- #
# Finance Act 2008, Sch. 41
# --------------------------------------------------------------------------- #


def test_sch41_cited_by_paragraph_and_linked(sch41):
    p = sch41["Finance Act 2008, Sch. 41, para 6"]
    assert p.url == "https://www.legislation.gov.uk/ukpga/2008/9/schedule/41/paragraph/6"
    assert p.heading == "Amount of penalty: standard amount"
    assert p.text.startswith("(1) This paragraph sets out the penalty payable under paragraph 1.")
    assert p.title == "Finance Act 2008"
    assert p.doc_key == "finance-act-2008-sch-41"
    assert p.source == lp.SOURCE_LEGISLATION


def test_sch41_long_paragraph_splits_by_sub_paragraph(sch41):
    assert "Finance Act 2008, Sch. 41, para 7(1)" in sch41
    assert "Finance Act 2008, Sch. 41, para 7(4B)" in sch41
    assert sch41["Finance Act 2008, Sch. 41, para 7(1)"].heading == "Potential lost revenue"


def test_two_sub_paragraphs_with_one_number_get_a_version_not_an_extent(sch41):
    # FA 2026 inserted a second sub-paragraph (10) (carbon border adjustment
    # mechanism). Both have the same extent, so only a version marks them.
    first = sch41["Finance Act 2008, Sch. 41, para 7(10)"]
    second = sch41["Finance Act 2008, Sch. 41, para 7(10) [version 2]"]
    assert "carbon border adjustment mechanism" in first.text
    assert "relating to any other tax" in second.text
    assert not any("[E+W" in r for r in sch41)


def test_only_schedule_41_is_parsed(sch41):
    assert all(r.startswith("Finance Act 2008, Sch. 41, para ") for r in sch41)


# --------------------------------------------------------------------------- #
# Finance Act 2009, Schs. 53 and 54
# --------------------------------------------------------------------------- #


def test_sch53_late_payment_interest():
    ps = {p.reference: p for p in parsed(lp.parse_finance_act_2009_sch53, "fa2009_sch53_sample.xml")}
    p = ps["Finance Act 2009, Sch. 53, para 15"]
    assert p.heading == "Late payment interest"
    assert p.url == "https://www.legislation.gov.uk/ukpga/2009/10/schedule/53/paragraph/15"
    assert p.doc_key == "finance-act-2009-sch-53"
    assert "Finance Act 2009, Sch. 53, para 1" in ps


def test_sch54_repayment_interest():
    ps = {p.reference: p for p in parsed(lp.parse_finance_act_2009_sch54, "fa2009_sch54_sample.xml")}
    p = ps["Finance Act 2009, Sch. 54, para 3"]
    assert p.text == "Date A is the date on which the amount was paid to HMRC."
    assert p.url == "https://www.legislation.gov.uk/ukpga/2009/10/schedule/54/paragraph/3"
    assert p.doc_key == "finance-act-2009-sch-54"


def test_sch53_and_sch54_ids_do_not_collide():
    a = parsed(lp.parse_finance_act_2009_sch53, "fa2009_sch53_sample.xml")
    b = parsed(lp.parse_finance_act_2009_sch54, "fa2009_sch54_sample.xml")
    assert not {p.point_id for p in a} & {p.point_id for p in b}


# --------------------------------------------------------------------------- #
# VAT (Input Tax) Order 1992
# --------------------------------------------------------------------------- #


def test_order_article_5_business_entertainment(order):
    p = order["VAT (Input Tax) Order 1992, art. 5(1)"]
    assert "business entertainment" in p.text
    # SI pages have no paragraph anchors: link to the article's page.
    assert p.url == "https://www.legislation.gov.uk/uksi/1992/3222/article/5"
    assert p.title == "The Value Added Tax (Input Tax) Order 1992"
    assert p.doc_key == "vat-input-tax-order-1992"


def test_bracketed_provision_number_is_cited_without_double_brackets(order):
    # The XML numbers it "(2G)"; the citation must be art. 7(2G).
    assert "VAT (Input Tax) Order 1992, art. 7(2G)" in order
    assert not any("((" in r for r in order)


def test_citation_and_link_formatting(sch41, order):
    for p in (sch41["Finance Act 2008, Sch. 41, para 6"], order["VAT (Input Tax) Order 1992, art. 5(1)"]):
        payload = dict(p.payload(), link_status="ok")
        assert lp.citation_link(payload) == p.url
        assert lp.format_citation(payload) == f"[{p.reference}]({p.url})"
        # A link that isn't verified ok is never shown: reference only.
        assert lp.format_citation(dict(payload, link_status="broken")) == p.reference


# --------------------------------------------------------------------------- #
# Number clean-up keeps ordinary numbers as they were
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("raw, expected", [("(2G)", "2G"), ("13", "13"), ("2A", "2A"), ("(a)", "a")])
def test_pnumber_strips_only_enclosing_brackets(raw, expected):
    from lxml import etree

    el = etree.fromstring(
        f'<P2 xmlns="{lp.CLML_NS}"><Pnumber>{raw}</Pnumber></P2>'
    )
    assert lp._pnumber(el) == expected
