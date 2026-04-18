"""
Qdrant vector memory tools for the self-healing agent.
Stores and retrieves incident history using semantic similarity search.
"""
import logging
import os
import uuid
from datetime import datetime
from typing import Any

logger = logging.getLogger(__name__)

QDRANT_HOST = os.getenv("QDRANT_HOST", "localhost")
QDRANT_PORT = int(os.getenv("QDRANT_PORT", 6333))
QDRANT_COLLECTION = os.getenv("QDRANT_COLLECTION", "incident_memory")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_DIM = 1536


def _get_qdrant_client():
    """Get Qdrant client and ensure collection exists."""
    from qdrant_client import QdrantClient
    from qdrant_client.models import Distance, VectorParams

    client = QdrantClient(host=QDRANT_HOST, port=QDRANT_PORT, timeout=10)

    # Ensure collection exists
    collections = [c.name for c in client.get_collections().collections]
    if QDRANT_COLLECTION not in collections:
        client.create_collection(
            collection_name=QDRANT_COLLECTION,
            vectors_config=VectorParams(size=EMBEDDING_DIM, distance=Distance.COSINE),
        )
        logger.info(f"Created Qdrant collection: {QDRANT_COLLECTION}")

    return client


def _get_embedding(text: str) -> list[float]:
    """Get text embedding from OpenAI."""
    from openai import OpenAI

    client = OpenAI(api_key=OPENAI_API_KEY)
    response = client.embeddings.create(
        model=EMBEDDING_MODEL,
        input=text[:8000],  # Truncate to avoid token limits
    )
    return response.data[0].embedding


def search_incident_history(query: str, limit: int = 5) -> dict[str, Any]:
    """
    Search incident history for similar past incidents.

    Args:
        query: Natural language description of the current problem
        limit: Maximum number of similar incidents to return

    Returns:
        Dictionary with similar incidents and their resolutions
    """
    result = {
        "query": query,
        "similar_incidents": [],
        "error": None,
        "timestamp": datetime.utcnow().isoformat(),
    }

    try:
        client = _get_qdrant_client()
        query_vector = _get_embedding(query)

        search_results = client.search(
            collection_name=QDRANT_COLLECTION,
            query_vector=query_vector,
            limit=limit,
            score_threshold=0.6,  # Only return reasonably similar incidents
        )

        for hit in search_results:
            payload = hit.payload or {}
            result["similar_incidents"].append({
                "similarity_score": round(hit.score, 4),
                "incident_type": payload.get("incident_type"),
                "description": payload.get("description"),
                "root_cause": payload.get("root_cause"),
                "action_taken": payload.get("action_taken"),
                "outcome": payload.get("outcome"),
                "resolved_at": payload.get("resolved_at"),
                "resolution_time_minutes": payload.get("resolution_time_minutes"),
            })

        logger.info(
            f"Found {len(result['similar_incidents'])} similar incidents "
            f"for query: {query[:50]}..."
        )

    except Exception as e:
        result["error"] = str(e)
        logger.warning(f"Incident history search failed: {e}")

    return result


def store_incident_resolution(
    incident_description: str,
    root_cause: str,
    action_taken: str,
    outcome: str,
    incident_type: str = "unknown",
    resolution_time_minutes: float | None = None,
) -> dict[str, Any]:
    """
    Store an incident resolution in the vector database for future learning.

    Args:
        incident_description: Full description of what happened
        root_cause: Identified root cause
        action_taken: What the agent did to resolve it
        outcome: What happened after the action (metrics recovered, etc.)
        incident_type: Category of incident (drift, crash, schema_change, etc.)
        resolution_time_minutes: How long it took to resolve

    Returns:
        Dictionary with storage result
    """
    result = {
        "stored": False,
        "incident_id": None,
        "error": None,
        "timestamp": datetime.utcnow().isoformat(),
    }

    try:
        client = _get_qdrant_client()

        # Create rich text for embedding
        full_text = f"""
Incident Type: {incident_type}
Description: {incident_description}
Root Cause: {root_cause}
Action Taken: {action_taken}
Outcome: {outcome}
""".strip()

        embedding = _get_embedding(full_text)
        incident_id = str(uuid.uuid4())

        from qdrant_client.models import PointStruct

        client.upsert(
            collection_name=QDRANT_COLLECTION,
            points=[
                PointStruct(
                    id=incident_id,
                    vector=embedding,
                    payload={
                        "incident_id": incident_id,
                        "incident_type": incident_type,
                        "description": incident_description,
                        "root_cause": root_cause,
                        "action_taken": action_taken,
                        "outcome": outcome,
                        "resolution_time_minutes": resolution_time_minutes,
                        "resolved_at": datetime.utcnow().isoformat(),
                    },
                )
            ],
        )

        result["stored"] = True
        result["incident_id"] = incident_id
        logger.info(f"Stored incident resolution: {incident_id} (type={incident_type})")

    except Exception as e:
        result["error"] = str(e)
        logger.error(f"Failed to store incident resolution: {e}")

    return result
