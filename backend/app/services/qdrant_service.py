import asyncio
from typing import List

from fastapi import HTTPException, status
from qdrant_client import AsyncQdrantClient, QdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    MatchAny,
    MatchValue,
    PayloadSchemaType,
    PointStruct,
    VectorParams,
)

from app.core.config import get_settings

settings = get_settings()

COLLECTION_NAME = "document_chunks"
VECTOR_SIZE = 1024


def get_qdrant_client() -> QdrantClient:
    return QdrantClient(
        url=settings.QDRANT_URL,
        api_key=settings.QDRANT_API_KEY,
    )


def get_async_qdrant_client() -> AsyncQdrantClient:
    return AsyncQdrantClient(
        url=settings.QDRANT_URL,
        api_key=settings.QDRANT_API_KEY,
    )


def ensure_collection_exists() -> None:
    client = get_qdrant_client()
    collections = client.get_collections().collections
    collection_names = [c.name for c in collections]

    if COLLECTION_NAME not in collection_names:
        client.create_collection(
            collection_name=COLLECTION_NAME,
            vectors_config=VectorParams(
                size=VECTOR_SIZE,
                distance=Distance.COSINE,
            ),
        )

    # Create payload indexes for filtering
    # Required for user_id, document_id, and organisation_id filters to work
    # try/except on each because the index may already exist on subsequent startups
    try:
        client.create_payload_index(
            collection_name=COLLECTION_NAME,
            field_name="user_id",
            field_schema=PayloadSchemaType.KEYWORD,
        )
    except Exception:
        pass

    try:
        client.create_payload_index(
            collection_name=COLLECTION_NAME,
            field_name="document_id",
            field_schema=PayloadSchemaType.KEYWORD,
        )
    except Exception:
        pass

    try:
        client.create_payload_index(
            collection_name=COLLECTION_NAME,
            field_name="organisation_id",
            field_schema=PayloadSchemaType.KEYWORD,
        )
    except Exception:
        pass


def store_chunks(chunks: List[dict]) -> None:
    client = get_qdrant_client()

    points = []
    for chunk in chunks:
        points.append(
            PointStruct(
                id=str(chunk["id"]),
                vector=chunk["embedding"],
                payload={
                    "document_id": str(chunk["document_id"]),
                    "user_id": str(chunk["user_id"]),
                    "organisation_id": (
                        str(chunk["organisation_id"])
                        if chunk.get("organisation_id")
                        else None
                    ),
                    "chunk_index": chunk["chunk_index"],
                    "page_number": chunk.get("page_number"),
                    "content": chunk["content"],
                },
            )
        )

    try:
        client.upsert(
            collection_name=COLLECTION_NAME,
            points=points,
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to store vectors: {str(e)}",
        )


async def search_chunks(
    query_vector: List[float],
    user_id: str,
    organisation_id: str = None,
    top_k: int = 5,
    document_ids: List[str] = None,
) -> List[dict]:
    client = get_async_qdrant_client()

    must_conditions = [
        FieldCondition(
            key="user_id",
            match=MatchValue(value=user_id),
        )
    ]

    if organisation_id:
        must_conditions.append(
            FieldCondition(
                key="organisation_id",
                match=MatchValue(value=organisation_id),
            )
        )

    if document_ids:
        must_conditions.append(
            FieldCondition(
                key="document_id",
                match=MatchAny(any=document_ids),
            )
        )

    # Archived and deleted documents are never searched, whoever the caller
    # is. Archived documents keep their vectors; deleted ones should have none
    # left, but are excluded too in case removing them failed part way.
    # (document_id is already indexed, so this needs no collection change.)
    from app.services.document_lifecycle import lookup_unusable_document_ids

    excluded = await asyncio.to_thread(
        lookup_unusable_document_ids, user_id, organisation_id
    )
    must_not = (
        [FieldCondition(key="document_id", match=MatchAny(any=excluded))]
        if excluded
        else None
    )

    results = await client.search(
        collection_name=COLLECTION_NAME,
        query_vector=query_vector,
        query_filter=Filter(must=must_conditions, must_not=must_not),
        limit=top_k,
        with_payload=True,
    )
    await client.close()
    return [
        {
            "chunk_id": result.id,
            "document_id": result.payload["document_id"],
            "content": result.payload["content"],
            "chunk_index": result.payload["chunk_index"],
            "page_number": result.payload.get("page_number"),
            "score": result.score,
        }
        for result in results
    ]


# --------------------------------------------------------------------------- #
# Official UK law library
#
# A separate collection for public legislation and HMRC guidance. It holds no
# user or organisation data, so it has no user_id / organisation_id fields and
# is never mixed into document_chunks, whose per-user filtering is unchanged.
# Same vector size and distance as document_chunks so one query embedding
# (voyage-3) can be used against both.
# --------------------------------------------------------------------------- #

LAW_LIBRARY_COLLECTION = "law_library"
LAW_LIBRARY_INDEXED_FIELDS = ("source", "reference", "doc_key")


def ensure_law_library_collection(client: QdrantClient = None) -> None:
    client = client or get_qdrant_client()
    names = [c.name for c in client.get_collections().collections]
    if LAW_LIBRARY_COLLECTION not in names:
        client.create_collection(
            collection_name=LAW_LIBRARY_COLLECTION,
            vectors_config=VectorParams(size=VECTOR_SIZE, distance=Distance.COSINE),
        )
    for field in LAW_LIBRARY_INDEXED_FIELDS:
        try:
            client.create_payload_index(
                collection_name=LAW_LIBRARY_COLLECTION,
                field_name=field,
                field_schema=PayloadSchemaType.KEYWORD,
            )
        except Exception:
            pass  # index already exists


def get_law_payloads(client: QdrantClient, doc_key: str) -> dict:
    """All stored payloads for one source document, keyed by point ID."""
    found = {}
    offset = None
    while True:
        points, offset = client.scroll(
            collection_name=LAW_LIBRARY_COLLECTION,
            scroll_filter=Filter(
                must=[FieldCondition(key="doc_key", match=MatchValue(value=doc_key))]
            ),
            limit=256,
            offset=offset,
            with_payload=True,
            with_vectors=False,
        )
        for p in points:
            found[str(p.id)] = p.payload
        if offset is None:
            return found


def upsert_law_points(
    client: QdrantClient, points: List[dict], batch_size: int = 64
) -> None:
    """points: [{"id": str, "vector": [...], "payload": {...}}]"""
    for i in range(0, len(points), batch_size):
        batch = points[i : i + batch_size]
        client.upsert(
            collection_name=LAW_LIBRARY_COLLECTION,
            points=[
                PointStruct(id=p["id"], vector=p["vector"], payload=p["payload"])
                for p in batch
            ],
        )


def overwrite_law_payload(client: QdrantClient, point_id: str, payload: dict) -> None:
    client.overwrite_payload(
        collection_name=LAW_LIBRARY_COLLECTION, payload=payload, points=[point_id]
    )


def set_law_payload_fields(
    client: QdrantClient, point_ids: List[str], fields: dict, batch_size: int = 256
) -> None:
    """Set the same payload fields (e.g. link_status) on many points, keeping the rest."""
    for i in range(0, len(point_ids), batch_size):
        client.set_payload(
            collection_name=LAW_LIBRARY_COLLECTION,
            payload=fields,
            points=point_ids[i : i + batch_size],
        )


def delete_law_points(client: QdrantClient, point_ids: List[str]) -> None:
    if point_ids:
        client.delete(collection_name=LAW_LIBRARY_COLLECTION, points_selector=point_ids)


# Payload "source" of legislation (Acts and SIs); HMRC guidance is "gov.uk".
LEGISLATION_PUBLISHER = "legislation.gov.uk"


async def search_law(
    query_vector: List[float], top_k: int = 5, legislation_only: bool = False
) -> List[dict]:
    """
    Semantic search over the law library. Public material only: there is no
    user or organisation filter because the collection holds no user data.
    Results use the same keys as search_chunks (chunk_id, content, score) so
    BM25 and RRF work on them unchanged, plus source="law" and the payload.
    legislation_only: search only legislation (not HMRC guidance).
    """
    query_filter = (
        Filter(
            must=[
                FieldCondition(
                    key="source", match=MatchValue(value=LEGISLATION_PUBLISHER)
                )
            ]
        )
        if legislation_only
        else None
    )
    client = get_async_qdrant_client()
    try:
        results = await client.search(
            collection_name=LAW_LIBRARY_COLLECTION,
            query_vector=query_vector,
            query_filter=query_filter,
            limit=top_k,
            with_payload=True,
        )
    finally:
        await client.close()
    return [
        {
            "chunk_id": str(r.id),
            "source": "law",
            "content": r.payload["text"],
            "payload": r.payload,
            "score": r.score,
        }
        for r in results
    ]


def _document_filter(document_id: str) -> Filter:
    return Filter(
        must=[FieldCondition(key="document_id", match=MatchValue(value=document_id))]
    )


def count_document_vectors(document_id: str) -> int:
    client = get_qdrant_client()
    return client.count(
        collection_name=COLLECTION_NAME,
        count_filter=_document_filter(document_id),
        exact=True,
    ).count


def delete_document_chunks(document_id: str) -> None:
    client = get_qdrant_client()
    client.delete(
        collection_name=COLLECTION_NAME,
        wait=True,
        points_selector=Filter(
            must=[
                FieldCondition(
                    key="document_id",
                    match=MatchValue(value=document_id),
                )
            ]
        ),
    )
