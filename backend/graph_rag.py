"""Document, knowledge-graph, and image vector indexing and hybrid retrieval."""

from __future__ import annotations

import base64
import json
from pathlib import Path

from vector_index import SQLiteVectorIndex, VectorRecord


def _same_location(left: dict, right: dict) -> bool:
    for key in ("page", "slide"):
        if left.get(key) is not None or right.get(key) is not None:
            return left.get(key) is not None and left.get(key) == right.get(key)
    left_heading = left.get("heading") or left.get("section")
    right_heading = right.get("heading") or right.get("section")
    return bool(left_heading and right_heading and left_heading == right_heading)


def _location_fields(location: dict) -> dict:
    return {
        "source_location": location,
        "page": location.get("page"),
        "slide": location.get("slide"),
        "heading": location.get("heading") or location.get("section"),
    }


MAX_VISION_DESCRIPTIONS_PER_SOURCE = 5


def _fallback_image_description(image: dict, location: dict) -> str:
    where = location.get("label") or location.get("page") or location.get("slide") or "document"
    filename = Path(str(image.get("filename") or "")).name
    return str(image.get("alt_text") or
               f"Document visual at {where}: {image.get('source_reference') or filename}")[:2000]


def _describe_image(image: dict, output_dir: Path, client, model_name: str | None) -> str:
    filename = Path(str(image.get("filename") or "")).name
    path = output_dir / "images" / filename
    location = image.get("source_location") or image.get("location") or {}
    where = location.get("label") or location.get("page") or location.get("slide") or "document"
    fallback = _fallback_image_description(image, location)
    if not model_name or client is None or not path.is_file() or path.stat().st_size > 8 * 1024 * 1024:
        return fallback
    mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}.get(path.suffix.lower())
    if not mime:
        return fallback
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    try:
        response = client.chat.completions.create(
            model=model_name,
            messages=[
                {"role": "system", "content": "Write a factual, concise searchable description of an educational document image. Describe visible objects, diagram structure, readable labels, and relationships only. Return JSON {description: string}."},
                {"role": "user", "content": [
                    {"type": "text", "text": f"Describe this document visual (source location: {where})."},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}", "detail": "low"}},
                ]},
            ],
            response_format={"type": "json_object"},
            max_completion_tokens=500,
            timeout=20.0,
        )
        parsed = json.loads(response.choices[0].message.content or "{}")
        return str(parsed.get("description") or fallback)[:2000]
    except Exception:
        return fallback


def build_source_records(*, conversation_id: str, source_id: str, sections: list[dict],
                         images: list[dict], graph: dict, output_dir: Path,
                         chunk_builder, image_client=None, image_model: str | None = None,
                         on_image_progress=None) -> tuple[list[VectorRecord], dict]:
    records: list[VectorRecord] = []
    image_locations = [(image, image.get("source_location") or image.get("location") or {}) for image in images]
    for chunk in chunk_builder(sections):
        text = str(chunk.get("text") or "").strip()
        if not text:
            continue
        location = chunk.get("source_location") or {}
        image_refs = [Path(str(image.get("filename") or "")).name
                      for image, image_location in image_locations if _same_location(location, image_location)]
        metadata = {
            "document_id": source_id,
            "chunk_id": str(chunk.get("chunk_id", len(records))),
            "character_start": chunk.get("start"),
            "character_end": chunk.get("end"),
            "image_refs": image_refs,
            **_location_fields(location),
        }
        records.append(VectorRecord(f"{source_id}:chunk:{metadata['chunk_id']}", conversation_id,
                                    source_id, "chunk", text, metadata))

    for node in graph.get("nodes", []):
        if not isinstance(node, dict) or not node.get("id"):
            continue
        evidence = node.get("evidence") or []
        if not isinstance(evidence, list):
            evidence = [str(evidence)]
        text = "\n".join(filter(None, [str(node.get("name") or ""), str(node.get("description") or ""),
                                        *[str(item) for item in evidence]]))[:12000]
        if not text.strip():
            continue
        locations = node.get("source_locations") or []
        image_refs = [Path(str(image.get("filename") or "")).name for image, image_location in image_locations
                      if any(_same_location(source_location, image_location) for source_location in locations)]
        metadata = {"document_id": source_id, "node_id": str(node["id"]), "name": node.get("name"),
                    "source_locations": locations, "image_refs": image_refs}
        records.append(VectorRecord(f"{source_id}:node:{node['id']}", conversation_id,
                                    source_id, "node", text, metadata))

    descriptions = {}
    indexed_images = image_locations[:150]
    vision_limit = min(len(indexed_images), MAX_VISION_DESCRIPTIONS_PER_SOURCE)
    for image_index, (image, location) in enumerate(indexed_images, 1):
        filename = Path(str(image.get("filename") or "")).name
        if not filename:
            continue
        if image_index <= vision_limit:
            description = _describe_image(image, output_dir, image_client, image_model)
        else:
            description = _fallback_image_description(image, location)
        node_ids = [str(node.get("id")) for node in graph.get("nodes", [])
                    if any(_same_location(location, source_location)
                           for source_location in node.get("source_locations", []))]
        metadata = {"document_id": source_id, "image_id": filename, "asset_key": f"images/{filename}",
                    "source_location": location, "page": location.get("page"),
                    "slide": location.get("slide"), "node_ids": node_ids,
                    "description": description}
        records.append(VectorRecord(f"{source_id}:image:{filename}", conversation_id,
                                    source_id, "image", description, metadata))
        descriptions[filename] = description
        if on_image_progress:
            on_image_progress(image_index, len(indexed_images), vision_limit)
    return records, descriptions


def index_source(index: SQLiteVectorIndex, records: list[VectorRecord]) -> dict:
    if not records:
        return {"records": 0, "dimensions": 1024, "algorithm": "local-cooccurrence-ppmi-hash-v1"}
    conversation_id = records[0].conversation_id
    existing = index.records_for_conversation(conversation_id)
    by_id = {record.record_id: record for record in existing}
    by_id.update({record.record_id: record for record in records})
    return index.rebuild_conversation(conversation_id, list(by_id.values()))


def query_records(index: SQLiteVectorIndex, conversation_id: str, query: str,
                  *, kinds: tuple[str, ...], limit: int, min_similarity: float = 0.0) -> list[dict]:
    model = index.model_for_conversation(conversation_id)
    if model is None:
        return []
    matches = index.search(conversation_id, model.embed(query), kinds=kinds, limit=limit)
    return [item for item in matches if item["similarity"] >= min_similarity]


def rebuild_after_deletion(index: SQLiteVectorIndex, conversation_id: str) -> None:
    remaining = index.records_for_conversation(conversation_id)
    if remaining:
        index.rebuild_conversation(conversation_id, remaining)
    else:
        index.delete_conversation(conversation_id)
