"""
Generated outputs are stored in Postgres (outputs.content), not uploaded to
S3; the viewer reads them from the database. S3 is only read for older
outputs that have no stored content.
"""

import datetime
import uuid

import pytest
from fastapi import HTTPException

from app.agents import output_generation_agent as outgen
from app.api import outputs as outputs_api
from app.models.output import Output
from app.services import s3_service


class FakeDb:
    def __init__(self):
        self.added = []
        self.commits = 0

    def add(self, obj):
        self.added.append(obj)

    def commit(self):
        self.commits += 1


@pytest.fixture
def no_s3(monkeypatch):
    """Any S3 call fails the test."""

    def boom(*args, **kwargs):
        raise AssertionError("S3 must not be used for outputs")

    async def aboom(*args, **kwargs):
        boom()

    monkeypatch.setattr(s3_service, "upload_document", aboom)
    monkeypatch.setattr(s3_service, "get_s3_client", boom)
    monkeypatch.setattr(outputs_api, "download_document", aboom)


@pytest.mark.asyncio
async def test_store_output_keeps_the_text_in_postgres(no_s3):
    db = FakeDb()
    text = "Executive Summary: Chocolate-covered biscuits are standard-rated [L1]."
    info = await outgen.store_output(
        formatted_content=text,
        output_type="executive_briefing",
        user_id=str(uuid.uuid4()),
        organisation_id=None,
        tier="professional",
        db=db,
        citations=[{"id": "L1", "source": "law"}],
    )
    (row,) = db.added
    assert isinstance(row, Output)
    assert row.content == text
    assert row.s3_key is None
    assert row.status == "ready" and row.format == "txt"
    assert row.output_metadata["citations"] == [{"id": "L1", "source": "law"}]
    assert db.commits == 1
    assert "s3_key" not in info
    assert info["output_type_label"] == "Executive Briefing"


@pytest.mark.asyncio
async def test_viewer_reads_the_text_from_the_database(no_s3):
    output = Output(content="Stored text [L1].", s3_key=None)
    assert await outputs_api._output_content(output) == "Stored text [L1]."


@pytest.mark.asyncio
async def test_empty_text_is_still_read_from_the_database(no_s3):
    assert await outputs_api._output_content(Output(content="", s3_key="old/key")) == ""


@pytest.mark.asyncio
async def test_older_output_without_stored_text_is_read_from_s3(monkeypatch):
    async def download(key):
        assert key == "outputs/old.txt"
        return "Old text".encode()

    monkeypatch.setattr(outputs_api, "download_document", download)
    output = Output(content=None, s3_key="outputs/old.txt")
    assert await outputs_api._output_content(output) == "Old text"


@pytest.mark.asyncio
async def test_older_output_with_storage_down_is_a_502(monkeypatch):
    async def download(key):
        raise RuntimeError("InvalidAccessKeyId")

    monkeypatch.setattr(outputs_api, "download_document", download)
    with pytest.raises(HTTPException) as e:
        await outputs_api._output_content(Output(content=None, s3_key="k"))
    assert e.value.status_code == 502


@pytest.mark.asyncio
async def test_output_with_no_text_anywhere_is_a_404(no_s3):
    with pytest.raises(HTTPException) as e:
        await outputs_api._output_content(Output(content=None, s3_key=None))
    assert e.value.status_code == 404


def test_presigned_download_endpoint_is_gone():
    paths = {r.path for r in outputs_api.router.routes}
    assert "/outputs/{output_id}/download" not in paths
    assert "/outputs/{output_id}" in paths


@pytest.mark.asyncio
async def test_sources_searched_are_stored_for_the_download_header(no_s3):
    db = FakeDb()
    await outgen.store_output(
        formatted_content="x", output_type="executive_briefing",
        user_id=str(uuid.uuid4()), organisation_id=None, tier="free", db=db,
        sources="both",
    )
    (row,) = db.added
    assert row.output_metadata["sources"] == "both"


@pytest.mark.asyncio
async def test_output_detail_returns_sources_searched(monkeypatch, no_s3):
    row = Output(
        id=uuid.uuid4(), user_id=uuid.uuid4(), output_type="executive_briefing",
        format="txt", content="t", status="ready", is_permanent=True,
        output_metadata={"citations": [], "sources": "law"},
        created_at=datetime.datetime(2026, 11, 30, 21, 38),
    )
    monkeypatch.setattr(outputs_api, "_get_ready_output", lambda *a: row)
    monkeypatch.setattr(outputs_api, "annotate_citations", lambda *a: None)
    detail = await outputs_api.get_output(str(row.id), db=None, current_user=None)
    assert detail["sources"] == "law"
    row.output_metadata = {"citations": []}  # older output
    assert (await outputs_api.get_output(str(row.id), db=None, current_user=None))["sources"] is None
