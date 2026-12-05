import os
import re
import json
import time
import hashlib
import argparse
import shutil
from collections import defaultdict
import zipfile
import mimetypes
import webbrowser
from concurrent.futures import ThreadPoolExecutor, as_completed

from pathlib import Path
from datetime import datetime
from urllib.parse import urlparse, urljoin

import pymupdf as fitz
import requests

from bs4 import BeautifulSoup
from docx import Document
from pptx import Presentation
from openpyxl import load_workbook
from dotenv import load_dotenv
from openai import OpenAI
from pyvis.network import Network


# ============================================================
# CONFIGURATION
# ============================================================

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"

CHUNK_SIZE = 6000
CHUNK_OVERLAP = 600

# Number of concurrent Foundry extraction requests. Keep this conservative
# to reduce latency without overwhelming deployment rate limits.
EXTRACTION_WORKERS = max(1, min(8, int(os.getenv("extraction_workers", "4"))))
DEFAULT_MAX_NODES = 15
DEFAULT_MAX_RELATIONS = 30
DEFAULT_MAX_COMPLETION_TOKENS = 8000

load_dotenv(BASE_DIR / ".env")

ENDPOINT = os.getenv("endpoint")
API_KEY = os.getenv("key")
MODEL = os.getenv("model")


# ============================================================
# FOUNDRY CLIENT
# ============================================================

def initialize_client():

    if not all([ENDPOINT, API_KEY, MODEL]):
        raise RuntimeError(
            "Missing Foundry configuration in .env"
        )

    # Accept the Foundry resource root, the v1 API root, or a full endpoint
    # such as ``.../openai/v1/responses``. The SDK needs the API root, so
    # remove a terminal operation path before adding ``/openai/v1``.
    base_url = ENDPOINT.rstrip("/")
    for suffix in ("/chat/completions", "/responses"):
        if base_url.endswith(suffix):
            base_url = base_url[:-len(suffix)]
            break

    if not base_url.endswith("/openai/v1"):
        base_url += "/openai/v1"

    client = OpenAI(
        base_url=base_url + "/",
        api_key=API_KEY
    )

    return client


# ============================================================
# UTILITY FUNCTIONS
# ============================================================

def clean_text(text):

    text = re.sub(r"\x00", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)

    return text.strip()


def generate_id(name):

    return hashlib.sha256(
        name.lower().strip().encode("utf-8")
    ).hexdigest()[:16]


def normalise_name(name):

    return re.sub(
        r"\s+",
        " ",
        name.lower().strip()
    )


# ============================================================
# IMAGE AND SOURCE-ASSET UTILITIES
# ============================================================

def safe_asset_name(name):
    name = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(name))
    return name.strip("._") or "asset"


def save_asset(data, filename, assets_dir):
    assets_dir.mkdir(parents=True, exist_ok=True)
    filename = safe_asset_name(filename)
    target = assets_dir / filename
    stem, suffix = target.stem, target.suffix
    counter = 1
    while target.exists():
        target = assets_dir / f"{stem}_{counter}{suffix}"
        counter += 1
    target.write_bytes(data)
    return target


def download_image(url, assets_dir, timeout=20):
    if not url or url.startswith("data:"):
        return None
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return None
    response = requests.get(
        url,
        headers={"User-Agent": "MissionBriefing/1.0"},
        timeout=timeout,
        stream=True
    )
    response.raise_for_status()
    content_type = response.headers.get("content-type", "").split(";")[0].lower()
    if not content_type.startswith("image/"):
        return None
    suffix = Path(urlparse(url).path).suffix
    if not suffix:
        suffix = mimetypes.guess_extension(content_type) or ".img"
    return save_asset(
        response.content,
        f"web_{hashlib.sha256(url.encode()).hexdigest()[:12]}{suffix}",
        assets_dir
    )


def image_record(path, location, source_ref=None, alt_text=""):
    return {
        "filename": path.name,
        "path": str(path),
        "source_location": location,
        "source_reference": source_ref,
        "alt_text": alt_text
    }


# ============================================================
# PDF EXTRACTION
# ============================================================

def extract_pdf(path, assets_dir):
    document = fitz.open(path)
    sections, images = [], []
    drawing_count = 0

    for index, page in enumerate(document):
        page_number = index + 1
        page_text = clean_text(page.get_text("text"))
        sections.append({
            "text": page_text,
            "location": {
                "kind": "page",
                "page": page_number,
                "label": f"Page {page_number}"
            }
        })

        drawing_count += len(page.get_drawings())
        seen_xrefs = set()
        for image_index, image_info in enumerate(page.get_images(full=True), 1):
            xref = image_info[0]
            if xref in seen_xrefs:
                continue
            seen_xrefs.add(xref)
            try:
                extracted = document.extract_image(xref)
                ext = extracted.get("ext", "bin")
                saved = save_asset(
                    extracted["image"],
                    f"page_{page_number:04d}_image_{image_index:03d}.{ext}",
                    assets_dir
                )
                images.append(image_record(
                    saved,
                    {"kind": "page", "page": page_number,
                     "label": f"Page {page_number}"},
                    source_ref=f"pdf_xref:{xref}"
                ))
            except Exception as error:
                print(f"Warning: could not extract PDF image xref {xref}: {error}")

    document.close()
    full_text = "\n\n".join(section["text"] for section in sections)
    return {
        "text": full_text,
        "sections": sections,
        "images": images,
        "metadata": {
            "format": "PDF",
            "page_count": len(sections),
            "image_count": len(images),
            "vector_drawings": drawing_count
        }
    }


# ============================================================
# DOCX EXTRACTION
# ============================================================

def extract_docx(path, assets_dir):
    document = Document(path)
    sections = []
    current_heading = "Document"
    paragraph_count = 0

    for paragraph in document.paragraphs:
        value = paragraph.text.strip()
        if not value:
            continue
        paragraph_count += 1
        style_name = getattr(paragraph.style, "name", "") or ""
        if style_name.lower().startswith("heading"):
            current_heading = value
        sections.append({
            "text": value,
            "location": {
                "kind": "section",
                "section": current_heading,
                "paragraph": paragraph_count,
                "label": current_heading
            }
        })

    table_rows = 0
    for table_index, table in enumerate(document.tables, 1):
        for row_index, row in enumerate(table.rows, 1):
            value = " | ".join(cell.text.strip() for cell in row.cells)
            if value.strip(" |"):
                table_rows += 1
                sections.append({
                    "text": value,
                    "location": {
                        "kind": "table",
                        "table": table_index,
                        "row": row_index,
                        "section": current_heading,
                        "label": f"Table {table_index}, row {row_index}"
                    }
                })

    images = []
    # Extract original media files from the DOCX package without recompression.
    with zipfile.ZipFile(path) as archive:
        media_files = [
            name for name in archive.namelist()
            if name.startswith("word/media/") and not name.endswith("/")
        ]
        for index, media_name in enumerate(media_files, 1):
            try:
                saved = save_asset(
                    archive.read(media_name),
                    f"docx_image_{index:03d}_{Path(media_name).name}",
                    assets_dir
                )
                images.append(image_record(
                    saved,
                    {"kind": "document", "label": "Embedded document image"},
                    source_ref=media_name
                ))
            except Exception as error:
                print(f"Warning: could not extract DOCX image {media_name}: {error}")

    text = "\n\n".join(section["text"] for section in sections)
    return {
        "text": clean_text(text),
        "sections": sections,
        "images": images,
        "metadata": {
            "format": "DOCX",
            "paragraph_count": paragraph_count,
            "table_rows": table_rows,
            "image_count": len(images)
        }
    }


# ============================================================
# POWERPOINT EXTRACTION
# ============================================================

def extract_pptx(path, assets_dir):
    presentation = Presentation(path)
    sections, images = [], []
    for slide_number, slide in enumerate(presentation.slides, 1):
        slide_text = []
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False):
                value = shape.text.strip()
                if value:
                    slide_text.append(value)
            if getattr(shape, "has_table", False):
                for row in shape.table.rows:
                    row_text = " | ".join(cell.text.strip() for cell in row.cells)
                    if row_text.strip(" |"):
                        slide_text.append(row_text)
            if getattr(shape, "shape_type", None) == 13:  # PICTURE
                try:
                    image = shape.image
                    ext = image.ext
                    saved = save_asset(
                        image.blob,
                        f"slide_{slide_number:04d}_image_{len(images)+1:03d}.{ext}",
                        assets_dir
                    )
                    images.append(image_record(
                        saved,
                        {"kind": "slide", "slide": slide_number,
                         "label": f"Slide {slide_number}"},
                        source_ref=f"slide:{slide_number}/shape:{shape.shape_id}"
                    ))
                except Exception as error:
                    print(f"Warning: could not extract image from slide {slide_number}: {error}")

        slide_content = clean_text("\n".join(slide_text))
        if slide_content:
            sections.append({
                "text": slide_content,
                "location": {
                    "kind": "slide",
                    "slide": slide_number,
                    "label": f"Slide {slide_number}"
                }
            })

    return {
        "text": "\n\n".join(section["text"] for section in sections),
        "sections": sections,
        "images": images,
        "metadata": {
            "format": "PPTX",
            "slide_count": len(presentation.slides),
            "image_count": len(images)
        }
    }


# ============================================================
# MARKDOWN / TEXT / HTML EXTRACTION
# ============================================================

def split_markdown_sections(text):
    lines = text.splitlines()
    sections = []
    heading_stack = []
    current_lines = []
    current_heading = "Document"

    def flush():
        content = clean_text("\n".join(current_lines))
        if content:
            sections.append({
                "text": content,
                "location": {
                    "kind": "section",
                    "section": current_heading,
                    "label": current_heading
                }
            })

    for line in lines:
        match = re.match(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$", line)
        if match:
            flush()
            current_lines.clear()
            level = len(match.group(1))
            heading = match.group(2).strip()
            heading_stack[:] = heading_stack[:level - 1]
            heading_stack.append(heading)
            current_heading = " > ".join(heading_stack)
            current_lines.append(line)
        else:
            current_lines.append(line)
    flush()
    return sections or [{"text": clean_text(text), "location": {
        "kind": "section", "section": "Document", "label": "Document"
    }}]


def extract_markdown_images(text, source_path, assets_dir):
    images = []
    pattern = re.compile(r"!\[([^\]]*)\]\((<?[^)\s>]+>?)(?:\s+[^)]*)?\)")
    for index, match in enumerate(pattern.finditer(text), 1):
        alt_text, raw_target = match.group(1), match.group(2).strip("<>")
        target = raw_target.split("#", 1)[0]
        try:
            if target.startswith(("http://", "https://")):
                saved = download_image(target, assets_dir)
            else:
                local_path = (source_path.parent / target).resolve()
                if local_path.is_file():
                    saved = save_asset(
                        local_path.read_bytes(),
                        f"markdown_image_{index:03d}_{local_path.name}",
                        assets_dir
                    )
                else:
                    saved = None
            if saved:
                images.append(image_record(
                    saved,
                    {"kind": "markdown", "label": "Markdown embedded image"},
                    source_ref=raw_target,
                    alt_text=alt_text
                ))
        except Exception as error:
            print(f"Warning: could not retrieve Markdown image {raw_target}: {error}")
    return images


def extract_text_file(path, assets_dir, markdown=False):
    text = path.read_text(encoding="utf-8", errors="replace")
    sections = split_markdown_sections(text) if markdown else [{
        "text": clean_text(text),
        "location": {"kind": "document", "label": "Document"}
    }]
    images = extract_markdown_images(text, path, assets_dir) if markdown else []
    return {
        "text": clean_text(text),
        "sections": sections,
        "images": images,
        "metadata": {
            "format": "MD" if markdown else path.suffix.upper().lstrip("."),
            "section_count": len(sections),
            "image_count": len(images)
        }
    }


def extract_html_file(path, assets_dir):
    html = path.read_text(encoding="utf-8", errors="replace")
    soup = BeautifulSoup(html, "html.parser")
    return extract_html_soup(soup, str(path), assets_dir, "HTML")


# ============================================================
# WEB ARTICLE EXTRACTION
# ============================================================

def extract_html_soup(soup, source_ref, assets_dir, fmt="WEB"):
    title = soup.title.get_text(strip=True) if soup.title else source_ref
    for element in soup.select("script, style, nav, footer, header, aside, noscript"):
        element.decompose()
    article = soup.find("article") or soup.body or soup
    sections, current_heading, current_lines = [], "Article", []

    def flush():
        value = clean_text("\n".join(current_lines))
        if value:
            sections.append({
                "text": value,
                "location": {"kind": "section", "section": current_heading,
                             "label": current_heading}
            })

    for element in article.find_all(["h1", "h2", "h3", "h4", "p", "li", "blockquote"]):
        value = element.get_text(" ", strip=True)
        if not value:
            continue
        if element.name.startswith("h"):
            flush()
            current_lines.clear()
            current_heading = value
        current_lines.append(value)
    flush()

    images = []
    base_url = source_ref if source_ref.startswith(("http://", "https://")) else None
    for index, img in enumerate(article.find_all("img"), 1):
        src = img.get("src") or img.get("data-src") or img.get("data-original")
        if not src:
            continue
        try:
            image_url = urljoin(base_url, src) if base_url else src
            if image_url.startswith(("http://", "https://")):
                saved = download_image(image_url, assets_dir)
            else:
                local_path = Path(source_ref).parent / image_url
                saved = save_asset(local_path.read_bytes(),
                                   f"html_image_{index:03d}_{local_path.name}",
                                   assets_dir) if local_path.is_file() else None
            if saved:
                images.append(image_record(
                    saved,
                    {"kind": "article", "label": "Article image"},
                    source_ref=image_url,
                    alt_text=img.get("alt", "")
                ))
        except Exception as error:
            print(f"Warning: could not retrieve article image {src}: {error}")

    return {
        "text": "\n\n".join(section["text"] for section in sections),
        "sections": sections,
        "images": images,
        "metadata": {
            "format": fmt,
            "url": source_ref if base_url else None,
            "title": title,
            "section_count": len(sections),
            "image_count": len(images)
        }
    }


def extract_web(url, assets_dir):
    response = requests.get(
        url,
        headers={"User-Agent": "MissionBriefing/1.0"},
        timeout=30
    )
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")
    return extract_html_soup(soup, url, assets_dir, "WEB")


# ============================================================
# SPREADSHEET EXTRACTION
# ============================================================

def extract_xlsx(path):
    workbook = load_workbook(path, data_only=True, read_only=True)
    sections = []
    for sheet in workbook.worksheets:
        rows = []
        for row in sheet.iter_rows(values_only=True):
            values = [str(value).strip() for value in row if value is not None]
            if values:
                rows.append(" | ".join(values))
        if rows:
            sections.append({
                "text": "\n".join(rows),
                "location": {
                    "kind": "worksheet",
                    "sheet": sheet.title,
                    "label": f"Worksheet: {sheet.title}"
                }
            })
    workbook.close()
    return {
        "text": "\n\n".join(section["text"] for section in sections),
        "sections": sections,
        "images": [],
        "metadata": {
            "format": "XLSX",
            "worksheet_count": len(sections),
            "image_count": 0
        }
    }


# ============================================================
# INPUT ROUTER
# ============================================================

def extract_document(source, assets_dir):
    if source.startswith(("http://", "https://")):
        return extract_web(source, assets_dir)

    path = Path(source).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(path)

    extension = path.suffix.lower()
    if extension == ".pdf":
        return extract_pdf(path, assets_dir)
    if extension == ".docx":
        return extract_docx(path, assets_dir)
    if extension == ".pptx":
        return extract_pptx(path, assets_dir)
    if extension == ".md":
        return extract_text_file(path, assets_dir, markdown=True)
    if extension in (".txt", ".rst", ".log"):
        return extract_text_file(path, assets_dir)
    if extension in (".html", ".htm"):
        return extract_html_file(path, assets_dir)
    if extension == ".xlsx":
        return extract_xlsx(path)

    raise ValueError(
        f"Unsupported format: {extension}. Supported formats: "
        "PDF, DOCX, PPTX, XLSX, TXT, MD, RST, LOG, HTML, HTM and web URLs. "
        "Legacy .ppt and .doc files must first be converted to .pptx/.docx."
    )


# ============================================================
# TEXT CHUNKING WITH SOURCE LOCATIONS
# ============================================================

def create_chunks(sections):
    chunks = []
    index = 0

    for section in sections:
        section_text = clean_text(section.get("text", ""))
        if not section_text:
            continue

        location = section.get("location", {
            "kind": "document", "label": "Document"
        })
        start = 0
        while start < len(section_text):
            end = min(start + CHUNK_SIZE, len(section_text))
            chunk_text = section_text[start:end]
            chunks.append({
                "chunk_id": index,
                "start": start,
                "end": end,
                "character_count": len(chunk_text),
                "source_location": location,
                "text": chunk_text
            })
            index += 1
            if end == len(section_text):
                break
            start = end - CHUNK_OVERLAP

    return chunks


# ============================================================
# LLM KNOWLEDGE EXTRACTION
# ============================================================

def extract_knowledge(client, chunk):

    prompt = f"""
You are an information extraction engine for MissionBriefing.

Analyse the supplied educational material.

Extract:

1. Important concepts.
2. Named entities.
3. Technical terminology.
4. Definitions and explanations.
5. Relationships between concepts.

Return ONLY valid JSON using this schema:

{{
    "nodes": [
        {{
            "name": "Concept name",
            "type": "concept",
            "description": "Description supported by the source",
            "evidence": "Relevant source passage"
        }}
    ],
    "relations": [
        {{
            "source": "Source concept",
            "target": "Target concept",
            "type": "relationship type",
            "evidence": "Supporting source passage"
        }}
    ]
}}

RULES:

- Only extract information explicitly supported by the source.
- Do not invent facts, entities, or relationships.
- Relationships must be directional and supported by the evidence.
- Create nodes for distinct, reusable concepts, entities, processes,
  methods, properties, theories, systems, and technical terms.
- Prefer the established canonical name used in the source. Use the same
  name consistently whenever the same concept appears in this chunk.
- Prefer a concise noun phrase; avoid sentence-like node names.
- Preserve acronyms and technical terminology. When the source defines an
  acronym, use the full term as the node name and retain the acronym in its
  description where useful.
- Do not create separate nodes for trivial wording variations or aliases
  of the same entity.
- Do not merge related but distinct concepts, such as a system and its
  component, a process and its outcome, or a theory and its application.
- Descriptions should define the node itself, not merely repeat the source.
- Evidence must be a short, relevant source passage.
- Do not invent page, slide, section, or location information. The
  application will attach the exact source location for this chunk.
- Avoid duplicate nodes and duplicate relationships within this chunk.
- Relationship types should state the precise connection, using concise
  verb-like labels where possible.
- If information is insufficient, return empty arrays.

SOURCE CHUNK:

{chunk["text"]}
"""

    messages = [
        {
            "role": "system",
            "content": (
                "You are a precise knowledge graph extraction engine. "
                "Return valid JSON only."
            )
        },
        {
            "role": "user",
            "content": prompt
        }
    ]

    response = client.chat.completions.create(
        model=MODEL,
        messages=messages,
        response_format={"type": "json_object"},
        reasoning_effort="low",
        max_completion_tokens=8000
    )

    choice = response.choices[0]
    content = choice.message.content

    # Reasoning models can spend the whole completion budget before emitting
    # the JSON body. Retry once with a larger budget, then report the API's
    # finish reason and usage if it still returns no body.
    if not content or not content.strip():
        response = client.chat.completions.create(
            model=MODEL,
            messages=messages,
            response_format={"type": "json_object"},
            reasoning_effort="low",
            max_completion_tokens=12000
        )
        choice = response.choices[0]
        content = choice.message.content

    if not content or not content.strip():
        usage = getattr(response, "usage", None)
        completion_tokens = getattr(usage, "completion_tokens", "unknown")
        refusal = getattr(choice.message, "refusal", None)
        raise ValueError(
            "Model returned no JSON content after retry "
            f"(finish_reason={choice.finish_reason!r}, "
            f"completion_tokens={completion_tokens}, refusal={refusal!r})."
        )

    return json.loads(content)


# ============================================================
# GRAPH CONSTRUCTION
# ============================================================

def construct_graph(extractions):

    nodes = {}
    relations = {}

    for extraction in extractions:

        for node in extraction.get("nodes", []):

            name = str(node.get("name", "")).strip()

            if not name:
                continue

            key = normalise_name(name)

            if key not in nodes:

                nodes[key] = {
                    "id": generate_id(key),
                    "name": name,
                    "type": node.get("type", "concept"),
                    "description": node.get("description", ""),
                    "evidence": [],
                    "source_locations": []
                }

            current = nodes[key]

            if not current["description"] and node.get("description"):
                current["description"] = node["description"]

            evidence = node.get("evidence")

            if evidence and evidence not in current["evidence"]:
                current["evidence"].append(evidence)

            for location in node.get("source_locations", []):
                if location not in current["source_locations"]:
                    current["source_locations"].append(location)

    for extraction in extractions:

        for relation in extraction.get("relations", []):

            source_name = normalise_name(
                str(relation.get("source", ""))
            )

            target_name = normalise_name(
                str(relation.get("target", ""))
            )

            relation_type = str(
                relation.get("type", "related_to")
            ).strip()

            if source_name not in nodes:
                continue

            if target_name not in nodes:
                continue

            source_id = nodes[source_name]["id"]
            target_id = nodes[target_name]["id"]

            key = (
                source_id,
                target_id,
                relation_type.lower()
            )

            if key not in relations:

                relations[key] = {
                    "source": source_id,
                    "target": target_id,
                    "type": relation_type,
                    "evidence": [],
                    "source_locations": []
                }

            evidence = relation.get("evidence")

            if evidence and evidence not in relations[key]["evidence"]:
                relations[key]["evidence"].append(evidence)

            for location in relation.get("source_locations", []):
                if location not in relations[key]["source_locations"]:
                    relations[key]["source_locations"].append(location)

    return (
        list(nodes.values()),
        list(relations.values())
    )




# ============================================================
# GRAPH DATA CLEANING AND SEMANTIC DEDUPLICATION
# ============================================================

def clean_graph_data(client, nodes, relations):
    """
    Remove redundant graph data before the final JSON files are generated.

    The original graph construction remains unchanged. This intermediate
    stage first removes exact duplicates, then asks Foundry to identify
    node labels that refer to the same concept. Related but distinct
    concepts must remain separate.
    """

    print("[5A] Cleaning graph data for redundant nodes and relations...")

    # --------------------------------------------------------
    # 1. Remove exact duplicate node labels locally
    # --------------------------------------------------------

    exact_nodes = {}
    for node in nodes:
        name = str(node.get("name", "")).strip()

        if not name:
            continue

        key = normalise_name(name)

        if key not in exact_nodes:
            exact_nodes[key] = {
                "id": node.get("id", generate_id(key)),
                "name": name,
                "type": node.get("type", "concept"),
                "description": node.get("description", ""),
                "evidence": [],
                "source_locations": []
            }

        current = exact_nodes[key]

        if not current["description"] and node.get("description"):
            current["description"] = node["description"]

        for evidence in node.get("evidence", []):
            if evidence and evidence not in current["evidence"]:
                current["evidence"].append(evidence)
        for location in node.get("source_locations", []):
            if location not in current["source_locations"]:
                current["source_locations"].append(location)

    exact_node_list = list(exact_nodes.values())
    original_node_count = len(nodes)

    # --------------------------------------------------------
    # 2. Ask Foundry to identify semantically redundant nodes
    # --------------------------------------------------------

    canonical_map = {
        normalise_name(node["name"]): node["name"]
        for node in exact_node_list
    }

    if len(exact_node_list) > 1:
        node_names = [node["name"] for node in exact_node_list]

        prompt = f"""
You are cleaning a knowledge graph for MissionBriefing.

Identify node labels that refer to the exact same concept, entity,
technical term, or named thing.

Return ONLY valid JSON in this schema:

{{
    "canonical_nodes": [
        {{
            "canonical_name": "One preferred existing node label",
            "members": [
                "Existing node label 1",
                "Existing node label 2"
            ]
        }}
    ]
}}

STRICT RULES:
- Only group labels when they refer to the same underlying concept/entity.
- Choose the clearest existing label as canonical_name.
- Every member must be copied exactly from the supplied node labels.
- Do not invent new labels.
- Do not merge a parent concept with its subtype.
- Do not merge concepts merely because they are related, connected,
  share terminology, or appear in the same subject area.
- Do not merge a process with its outcome, a property with its object,
  or a theory with an application of that theory.
- Labels that are not redundant may be omitted from the groups.
- Each label may appear in only one group.
- If uncertain, leave the labels separate.

NODE LABELS:
{json.dumps(node_names, ensure_ascii=False, indent=2)}
"""

        messages = [
            {
                "role": "system",
                "content": (
                    "You are a conservative knowledge-graph data cleaning "
                    "engine. Return valid JSON only."
                )
            },
            {
                "role": "user",
                "content": prompt
            }
        ]

        try:
            response = client.chat.completions.create(
                model=MODEL,
                messages=messages,
                response_format={"type": "json_object"},
                reasoning_effort="low",
                max_completion_tokens=12000
            )

            content = response.choices[0].message.content

            if not content or not content.strip():
                raise ValueError(
                    "Foundry returned an empty semantic deduplication response."
                )

            result = json.loads(content)

            # Map each exact original label to the canonical label selected
            # by the model. Unmentioned labels remain unchanged.
            for group in result.get("canonical_nodes", []):
                canonical_name = str(
                    group.get("canonical_name", "")
                ).strip()

                members = group.get("members", [])

                if not canonical_name or not isinstance(members, list):
                    continue

                canonical_key = normalise_name(canonical_name)

                if canonical_key not in canonical_map:
                    continue

                for member in members:
                    member_key = normalise_name(str(member))

                    if member_key in canonical_map:
                        canonical_map[member_key] = canonical_map[canonical_key]

        except Exception as error:
            # Preserve the original graph pipeline if semantic cleaning
            # cannot be completed. Exact duplicate removal still applies.
            print(
                "Warning: semantic deduplication was unavailable; "
                f"continuing with exact duplicate cleaning. Details: {error}"
            )

    # --------------------------------------------------------
    # 3. Merge nodes mapped to the same canonical concept
    # --------------------------------------------------------

    merged_nodes = {}

    for node in exact_node_list:
        original_key = normalise_name(node["name"])
        canonical_name = canonical_map.get(original_key, node["name"])
        canonical_key = normalise_name(canonical_name)

        if canonical_key not in merged_nodes:
            merged_nodes[canonical_key] = {
                "id": generate_id(canonical_key),
                "name": canonical_name,
                "type": node.get("type", "concept"),
                "description": node.get("description", ""),
                "evidence": [],
                "source_locations": []
            }

        current = merged_nodes[canonical_key]

        if not current["description"] and node.get("description"):
            current["description"] = node["description"]

        for evidence in node.get("evidence", []):
            if evidence and evidence not in current["evidence"]:
                current["evidence"].append(evidence)
        for location in node.get("source_locations", []):
            if location not in current["source_locations"]:
                current["source_locations"].append(location)

    cleaned_nodes = list(merged_nodes.values())

    # Build an index from every original label to its final node ID.
    final_node_ids = {}
    for node in exact_node_list:
        original_key = normalise_name(node["name"])
        canonical_name = canonical_map.get(original_key, node["name"])
        canonical_key = normalise_name(canonical_name)

        if canonical_key in merged_nodes:
            final_node_ids[original_key] = merged_nodes[canonical_key]["id"]

    # --------------------------------------------------------
    # 4. Re-map and deduplicate relationships
    # --------------------------------------------------------

    cleaned_relations = {}

    old_id_to_name = {
        node.get("id"): node.get("name", "")
        for node in nodes
    }

    for relation in relations:
        source_key = normalise_name(str(relation.get("source_name", "")))
        target_key = normalise_name(str(relation.get("target_name", "")))

        # Existing graph relations store node IDs. Resolve them through the
        # original node list so that merged node IDs can be substituted.
        if not source_key or not target_key:
            old_source_id = relation.get("source")
            old_target_id = relation.get("target")

            source_key = normalise_name(old_id_to_name.get(old_source_id, ""))
            target_key = normalise_name(old_id_to_name.get(old_target_id, ""))

        source_id = final_node_ids.get(source_key)
        target_id = final_node_ids.get(target_key)

        if not source_id or not target_id:
            continue

        # A relation whose endpoints collapse into the same node is
        # redundant after node deduplication.
        if source_id == target_id:
            continue

        relation_type = str(
            relation.get("type", "related_to")
        ).strip() or "related_to"

        relation_key = (
            source_id,
            target_id,
            relation_type.lower()
        )

        if relation_key not in cleaned_relations:
            cleaned_relations[relation_key] = {
                "source": source_id,
                "target": target_id,
                "type": relation_type,
                "evidence": [],
                "source_locations": []
            }

        for evidence in relation.get("evidence", []):
            if evidence and evidence not in cleaned_relations[relation_key]["evidence"]:
                cleaned_relations[relation_key]["evidence"].append(evidence)
        for location in relation.get("source_locations", []):
            if location not in cleaned_relations[relation_key]["source_locations"]:
                cleaned_relations[relation_key]["source_locations"].append(location)

    cleaned_relations = list(cleaned_relations.values())

    stats = {
        "original_nodes": original_node_count,
        "nodes_after_exact_deduplication": len(exact_node_list),
        "nodes_after_semantic_deduplication": len(cleaned_nodes),
        "redundant_nodes_removed": original_node_count - len(cleaned_nodes),
        "original_relations": len(relations),
        "relations_after_cleaning": len(cleaned_relations),
        "redundant_relations_removed": len(relations) - len(cleaned_relations)
    }

    print(
        "Graph cleaning complete: "
        f"{stats['redundant_nodes_removed']} redundant node(s) and "
        f"{stats['redundant_relations_removed']} redundant relation(s) removed."
    )

    return cleaned_nodes, cleaned_relations, stats


def generate_visualisation(nodes, relations, output_path):

    graph = Network(
        height="850px",
        width="100%",
        directed=True,
        bgcolor="#0b1020",
        font_color="white",
        notebook=False
    )

    graph.barnes_hut(
        gravity=-8000,
        central_gravity=0.3,
        spring_length=180,
        spring_strength=0.04,
        damping=0.09
    )

    for node in nodes:

        graph.add_node(
            node["id"],
            label=node["name"],
            title=(
                f"Type: {node['type']}<br>"
                f"Description: {node['description']}<br>"
                f"Source: {', '.join(loc.get('label', str(loc)) for loc in node.get('source_locations', []))}"
            ),
            group=node["type"]
        )

    for relation in relations:

        graph.add_edge(
            relation["source"],
            relation["target"],
            label=relation["type"],
            title=(
                "<br>".join(relation["evidence"]) +
                "<br>Source: " +
                ", ".join(loc.get("label", str(loc)) for loc in relation.get("source_locations", []))
            ),
            arrows="to"
        )

    graph.set_options("""
    {
      "interaction": {
        "hover": true,
        "navigationButtons": true,
        "keyboard": true
      },
      "edges": {
        "smooth": {
          "type": "dynamic"
        },
        "font": {
          "size": 12,
          "color": "#ffffff",
          "strokeWidth": 3,
          "strokeColor": "#0b1020"
        }
      },
      "nodes": {
        "shape": "dot",
        "size": 20,
        "font": {
          "size": 16
        }
      }
    }
    """)

    graph.write_html(
        str(output_path),
        notebook=False
    )

    webbrowser.open(output_path.resolve().as_uri())



def call_model(client, messages, max_tokens=DEFAULT_MAX_COMPLETION_TOKENS):
    request_options = {
        "model": MODEL,
        "messages": messages,
        "response_format": {"type": "json_object"},
        "max_completion_tokens": max_tokens,
    }
    # Foundry GPT-6 deployments support reasoning_effort; GPT-4o does not.
    if MODEL.lower().startswith("gpt-6"):
        request_options["reasoning_effort"] = "low"
    response = client.chat.completions.create(**request_options)

    choice = response.choices[0]
    content = choice.message.content

    if not content or not content.strip():
        retry_options = dict(request_options)
        retry_options["max_completion_tokens"] = max_tokens + 4000
        response = client.chat.completions.create(**retry_options)
        choice = response.choices[0]
        content = choice.message.content

    if not content or not content.strip():
        usage = getattr(response, "usage", None)
        completion_tokens = getattr(usage, "completion_tokens", "unknown")
        refusal = getattr(choice.message, "refusal", None)
        raise ValueError(
            "Foundry returned no JSON content "
            f"(finish_reason={choice.finish_reason!r}, "
            f"completion_tokens={completion_tokens}, refusal={refusal!r})."
        )

    try:
        return json.loads(content)
    except json.JSONDecodeError as error:
        raise ValueError(
            f"Foundry returned invalid JSON: {content[:500]}"
        ) from error

def load_graph(graph_path):
    with open(graph_path, "r", encoding="utf-8") as file:
        graph_data = json.load(file)

    if not isinstance(graph_data, dict):
        raise ValueError("The graph JSON root must be an object.")

    nodes = graph_data.get("nodes", [])
    relations = graph_data.get("relations", [])

    if not isinstance(nodes, list) or not isinstance(relations, list):
        raise ValueError("Graph JSON must contain node and relation arrays.")

    node_index = {}
    for node in nodes:
        if not isinstance(node, dict):
            continue
        node_id = node.get("id")
        if node_id:
            node_index[str(node_id)] = node

    valid_relations = []
    for relation in relations:
        if not isinstance(relation, dict):
            continue
        if (
            str(relation.get("source", "")) in node_index
            and str(relation.get("target", "")) in node_index
        ):
            valid_relations.append(relation)

    return node_index, valid_relations


# ============================================================
# STAGE 1 — QUERY ROUTING
# ============================================================

def classify_query(client, query):
    messages = [
        {
            "role": "system",
            "content": (
                "You are the query router for MissionBriefing, an AI learning "
                "assistant connected to a knowledge graph built from the "
                "user's supplied learning material. Decide whether the query "
                "requires retrieving information from that graph. "
                "Search for questions about factual subject matter, concepts, "
                "people, events, definitions, explanations, comparisons, or "
                "details that may be in the dataset. Do not search for greetings, "
                "small talk, thanks, simple conversational remarks, or requests "
                "unrelated to the dataset. If uncertain whether the dataset is "
                "relevant, choose search only when the query asks for information "
                "that a knowledge source could answer. "
                "Return JSON only with this schema: "
                '{"decision":"search" or "no_search",'
                '"reason":"brief reason",'
                '"direct_response":"short response if no_search, otherwise empty"}. '
                "Do not answer a dataset question at this stage."
            )
        },
        {
            "role": "user",
            "content": query
        }
    ]

    result = call_model(client, messages)

    decision = str(result.get("decision", "")).strip().lower()
    if decision not in {"search", "no_search"}:
        raise ValueError(
            "Query router returned an invalid decision. "
            f"Received: {decision!r}"
        )

    return {
        "decision": decision,
        "reason": str(result.get("reason", "")).strip(),
        "direct_response": str(result.get("direct_response", "")).strip()
    }


# ============================================================
# STAGE 2 — KEYWORD EXTRACTION
# ============================================================

def extract_search_keywords(client, query):
    messages = [
        {
            "role": "system",
            "content": (
                "Extract search keywords from the user's question for matching "
                "against a knowledge graph. Return JSON only in this schema: "
                '{"keywords":["keyword or exact multi-word entity/concept", ...]}. '
                "Rules: preserve proper names exactly; prefer specific entities "
                "and concepts over generic words; include useful synonyms only "
                "when they are clearly implied; do not include question words, "
                "instructions, conversational filler, or complete sentences; "
                "do not answer the question; do not invent entities; return a "
                "small focused list, normally 1 to 8 items. For a named person, "
                "include the full name as one phrase rather than splitting it "
                "into unrelated first-name and surname searches."
            )
        },
        {
            "role": "user",
            "content": query
        }
    ]

    result = call_model(client, messages)
    keywords = result.get("keywords", [])

    if not isinstance(keywords, list):
        raise ValueError("Keyword extractor did not return a keyword array.")

    cleaned = []
    seen = set()

    for item in keywords:
        keyword = re.sub(r"\s+", " ", str(item)).strip()
        key = keyword.casefold()

        if keyword and key not in seen:
            cleaned.append(keyword)
            seen.add(key)

    if not cleaned:
        raise ValueError("The model did not extract any usable search keywords.")

    return cleaned[:8]


# ============================================================
# STAGE 3 — KEYWORD-BASED GRAPH SEARCH
# ============================================================

def normalise(value):
    return re.sub(r"\s+", " ", str(value or "").casefold()).strip()


def keyword_match_score(node, keywords):
    name = normalise(node.get("name", ""))
    description = normalise(node.get("description", ""))
    node_type = normalise(node.get("type", ""))
    evidence_items = node.get("evidence", [])
    if not isinstance(evidence_items, list):
        evidence_items = [str(evidence_items)]
    evidence = " ".join(normalise(item) for item in evidence_items)

    score = 0
    matched = []

    for keyword in keywords:
        term = normalise(keyword)
        if not term:
            continue

        term_score = 0

        # Exact and phrase matches in node names are the strongest signals.
        if name == term:
            term_score = 100
        elif term in name:
            term_score = 70
        # Description matches are useful, but should not dominate entity names.
        elif term in description:
            term_score = 12
        elif term in evidence:
            term_score = 7
        elif term in node_type:
            term_score = 2

        if term_score:
            score += term_score
            matched.append(keyword)

    return score, matched


def search_graph(node_index, relations, keywords,
                 max_nodes=DEFAULT_MAX_NODES,
                 max_relations=DEFAULT_MAX_RELATIONS):
    ranked_nodes = []

    for node_id, node in node_index.items():
        score, matched_keywords = keyword_match_score(node, keywords)

        if score > 0:
            ranked_nodes.append({
                "id": node_id,
                "score": score,
                "matched_keywords": matched_keywords,
                "node": node
            })

    ranked_nodes.sort(
        key=lambda item: (
            -item["score"],
            normalise(item["node"].get("name", ""))
        )
    )

    # First select the strongest direct keyword matches.
    seed_limit = min(5, max_nodes)
    seeds = ranked_nodes[:seed_limit]
    selected_by_id = {
        item["id"]: {
            "id": item["id"],
            "score": item["score"],
            "matched_keywords": item["matched_keywords"],
            "node": item["node"],
            "retrieval_role": "keyword_match"
        }
        for item in seeds
    }

    # Then inspect relationships attached to those seed nodes.
    # Add only directly connected neighbours, with a strict total-node cap.
    neighbour_frequency = defaultdict(int)
    neighbour_relations = defaultdict(list)

    seed_ids = set(selected_by_id)

    for relation in relations:
        source = str(relation.get("source", ""))
        target = str(relation.get("target", ""))

        if source in seed_ids and target not in seed_ids:
            neighbour_frequency[target] += 1
            neighbour_relations[target].append(relation)

        if target in seed_ids and source not in seed_ids:
            neighbour_frequency[source] += 1
            neighbour_relations[source].append(relation)

    neighbour_ids = sorted(
        neighbour_frequency,
        key=lambda node_id: (
            -neighbour_frequency[node_id],
            normalise(node_index[node_id].get("name", ""))
        )
    )

    for node_id in neighbour_ids:
        if len(selected_by_id) >= max_nodes:
            break

        selected_by_id[node_id] = {
            "id": node_id,
            "score": 0,
            "matched_keywords": [],
            "node": node_index[node_id],
            "retrieval_role": "direct_graph_neighbour"
        }

    selected_ids = set(selected_by_id)

    # Retain only edges within the bounded context subgraph.
    selected_relations = []
    for relation in relations:
        source = str(relation.get("source", ""))
        target = str(relation.get("target", ""))

        if source in selected_ids and target in selected_ids:
            selected_relations.append(relation)

        if len(selected_relations) >= max_relations:
            break

    context_nodes = []
    for item in selected_by_id.values():
        node = dict(item["node"])
        node["retrieval"] = {
            "relevance_score": item["score"],
            "matched_keywords": item["matched_keywords"],
            "retrieval_role": item["retrieval_role"]
        }
        context_nodes.append(node)

    context_nodes.sort(
        key=lambda node: (
            0 if node["retrieval"]["retrieval_role"] == "keyword_match" else 1,
            -node["retrieval"]["relevance_score"],
            normalise(node.get("name", ""))
        )
    )

    return {
        "keywords": keywords,
        "matched_nodes": context_nodes,
        "matched_relations": selected_relations,
        "search_stats": {
            "dataset_nodes": len(node_index),
            "dataset_relations": len(relations),
            "matching_nodes_before_limit": len(ranked_nodes),
            "keyword_seed_nodes": len(seeds),
            "connected_neighbour_nodes": (
                len(context_nodes) - len(seeds)
            ),
            "returned_nodes": len(context_nodes),
            "returned_relations": len(selected_relations),
            "max_nodes": max_nodes,
            "max_relations": max_relations
        }
    }

# ============================================================
# STAGE 4 — LLM ANSWER GENERATION
# ============================================================

def attach_learning_assets(retrieval, images):
    """Attach source study locations and matching extracted image assets."""
    matched_locations = []
    seen_locations = set()
    for node in retrieval.get("matched_nodes", []):
        for location in node.get("source_locations", []):
            key = json.dumps(location, sort_keys=True, ensure_ascii=False)
            if key not in seen_locations:
                seen_locations.add(key)
                matched_locations.append(location)

    relevant_images = []
    for image in images:
        image_location = image.get("source_location") or image.get("location") or {}
        image_key = json.dumps(image_location, sort_keys=True, ensure_ascii=False)
        if image_key in seen_locations:
            relevant_images.append(image)

    retrieval["study_locations"] = matched_locations
    retrieval["related_images"] = relevant_images
    return retrieval


def generate_answer(client, query, retrieval):
    if not retrieval["matched_nodes"]:
        messages = [
            {
                "role": "system",
                "content": (
                    "You are MissionBriefing, an AI learning assistant. "
                    "The user's question was searched against the supplied "
                    "knowledge graph, but no matching nodes were found. "
                    "Do not invent an answer or pretend the dataset contains "
                    "information it does not contain. Explain briefly that "
                    "the available dataset did not provide matching information. "
                    "You may ask the user to rephrase the query or provide "
                    "relevant learning material. Return JSON only as "
                    '{"answer":"..."}'
                )
            },
            {
                "role": "user",
                "content": query
            }
        ]
    else:
        context = {
            "keywords": retrieval["keywords"],
            "nodes": retrieval["matched_nodes"],
            "relationships": retrieval["matched_relations"],
            "study_locations": retrieval.get("study_locations", []),
            "related_images": retrieval.get("related_images", [])
        }

        messages = [
            {
                "role": "system",
                "content": (
                    "You are MissionBriefing, an AI learning assistant. "
                    "Answer the user's question using the supplied knowledge "
                    "graph context as the primary and authoritative source. "
                    "Use node descriptions, evidence and relationships. "
                    "Explain relationships when they help answer the question. "
                    "Also provide a STUDY LOCATION section using source_locations: "
                    "identify the exact page, slide, heading, paragraph, or worksheet "
                    "where the learner should study the topic. If no location exists, "
                    "say that clearly. Provide a RELATED VISUALS section listing only "
                    "the supplied related_images, including their file paths and "
                    "source locations; explain whether each is an image, chart, or "
                    "diagram only when the metadata supports that classification. "
                    "Never invent an image or diagram. "
                    "Do not claim that the graph says something unless the "
                    "provided context supports it. Do not fabricate missing "
                    "facts. If the context is insufficient, state what is "
                    "missing and distinguish any general explanation from "
                    "dataset-supported information. Be clear and appropriately "
                    "detailed. Return JSON only as "
                    '{"answer":"your complete answer"}'
                )
            },
            {
                "role": "user",
                "content": (
                    f"USER QUESTION:\n{query}\n\n"
                    "RETRIEVED KNOWLEDGE GRAPH CONTEXT:\n"
                    f"{json.dumps(context, ensure_ascii=False)}"
                )
            }
        ]

    result = call_model(client, messages)
    answer = result.get("answer")

    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("Answer generation returned an empty answer.")

    return answer.strip()


# ============================================================
# MAIN PROCESSING PIPELINE
# ============================================================

def process(source, query=None, progress_callback=None):

    def report_progress(stage, message, current=0, total=0, progress=0):
        if progress_callback is None:
            return
        try:
            progress_callback({
                "stage": stage,
                "message": message,
                "current": current,
                "total": total,
                "progress": progress,
            })
        except Exception as error:
            # Progress reporting must never interrupt document processing.
            print(f"Progress update skipped: {error}")

    start_time = time.perf_counter()

    print("\nMISSIONBRIEFING")
    print("=" * 55)

    print("[1] Initialising Foundry...")

    client = initialize_client()

    # Determine the output directory before extraction so embedded images
    # can be written directly into the document's asset folder.
    if source.startswith(("http://", "https://")):
        parsed = urlparse(source)
        source_name = parsed.netloc + "_" + parsed.path.split("/")[-1]
    else:
        source_name = Path(source).stem

    safe_name = re.sub(r"[^a-zA-Z0-9_-]", "_", source_name).strip("_") or "document"
    output_path = OUTPUT_DIR / safe_name
    output_path.mkdir(parents=True, exist_ok=True)
    assets_dir = output_path / "images"

    print("[2] Extracting source material and embedded images...")

    extracted = extract_document(source, assets_dir)

    image_count = len(extracted.get("images", []))
    report_progress(
        "images",
        f"Discovered {image_count} visual item(s)" if image_count else "No embedded visuals found",
        current=image_count,
        total=image_count,
        progress=12,
    )

    text = extracted["text"]

    if not text.strip():
        raise ValueError(
            "No text extracted. Scanned PDFs may require OCR."
        )

    print(f"Extracted characters: {len(text)}")

    print("[3] Creating chunks...")

    chunks = create_chunks(extracted.get("sections") or [{
        "text": text,
        "location": {"kind": "document", "label": "Document"}
    }])

    print(f"Chunks generated: {len(chunks)}")
    report_progress(
        "nodes",
        f"Generating concepts · 0/{len(chunks)} chunks",
        current=0,
        total=len(chunks),
        progress=15,
    )

    print("[4] Extracting knowledge using Foundry...")

    extractions = [None] * len(chunks)

    if chunks:
        worker_count = min(EXTRACTION_WORKERS, len(chunks))
        print(
            f"Using {worker_count} concurrent extraction workers "
            f"(configured maximum: {EXTRACTION_WORKERS})."
        )

        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            future_to_index = {
                executor.submit(extract_knowledge, client, chunk): index
                for index, chunk in enumerate(chunks)
            }

            completed = 0

            for future in as_completed(future_to_index):
                index = future_to_index[future]

                try:
                    chunk_result = future.result()
                    source_location = chunks[index].get("source_location", {})
                    for item in chunk_result.get("nodes", []):
                        item["source_locations"] = [source_location]
                    for item in chunk_result.get("relations", []):
                        item["source_locations"] = [source_location]
                    extractions[index] = chunk_result
                    completed += 1
                    report_progress(
                        "nodes",
                        f"Generating concepts · {completed}/{len(chunks)} chunks",
                        current=completed,
                        total=len(chunks),
                        progress=15 + round(57 * completed / len(chunks)),
                    )
                    print(
                        f"Completed chunk {index + 1}/{len(chunks)} "
                        f"({completed}/{len(chunks)} requests finished)."
                    )

                except Exception as error:
                    print(f"Chunk {index + 1} failed: {error}")
                    for pending in future_to_index:
                        pending.cancel()

                    raise RuntimeError(
                        "Knowledge extraction incomplete. "
                        "No final graph will be generated."
                    ) from error

    report_progress(
        "relationships",
        "Mapping relationships and citations",
        current=len(chunks),
        total=len(chunks),
        progress=74,
    )
    print("[5] Constructing initial knowledge graph...")
    report_progress("graph", "Constructing the knowledge graph", progress=79)

    nodes, relations = construct_graph(extractions)

    print(f"Initial nodes: {len(nodes)}")
    print(f"Initial relations: {len(relations)}")

    # The original extraction and graph-construction logic is preserved.
    # This additional stage cleans redundant graph data before final output.
    nodes, relations, cleaning_stats = clean_graph_data(
        client,
        nodes,
        relations
    )
    report_progress("graph", "Refining concepts and relationships", progress=85)

    # --------------------------------------------------------
    # DIAGNOSTICS
    # --------------------------------------------------------

    words = len(text.split())

    diagnostics = {
        "project": "MissionBriefing",
        "source": str(source),
        "timestamp": datetime.now().isoformat(),

        "document": extracted["metadata"],
        "images": {
            "count": len(extracted.get("images", [])),
            "directory": str(assets_dir),
            "manifest": "document_images.json"
        },

        "content": {
            "characters": len(text),
            "words": words,
            "selectable_text": bool(text.strip())
        },

        "chunking": {
            "chunk_size": CHUNK_SIZE,
            "overlap": CHUNK_OVERLAP,
            "total_chunks": len(chunks),
            "extraction_workers": min(EXTRACTION_WORKERS, len(chunks)) if chunks else 0,
            "average_chunk_size": (
                round(
                    sum(c["character_count"] for c in chunks)
                    / len(chunks), 2
                ) if chunks else 0
            )
        },

        "knowledge_graph": {
            "total_nodes": len(nodes),
            "total_relations": len(relations),
            "cleaning": cleaning_stats
        },

        "processing": {
            "duration_seconds": round(
                time.perf_counter() - start_time, 2
            ),
            "model": MODEL
        }
    }

    # --------------------------------------------------------
    # SAVE JSON FILES
    # --------------------------------------------------------

    def save_json(filename, data):

        with open(
            output_path / filename,
            "w",
            encoding="utf-8"
        ) as file:

            json.dump(
                data,
                file,
                indent=4,
                ensure_ascii=False
            )

    save_json(
        "pdf_diagnostics.json",
        diagnostics
    )

    save_json(
        "document_chunks.json",
        chunks
    )

    save_json(
        "document_images.json",
        extracted.get("images", [])
    )

    # Intermediate checkpoint: this is the cleaned graph that will be
    # used by all final JSON outputs.
    save_json(
        "cleaned_knowledge_graph.json",
        {
            "nodes": nodes,
            "relations": relations,
            "cleaning": cleaning_stats
        }
    )

    save_json(
        "knowledge_graph_nodes.json",
        nodes
    )

    save_json(
        "knowledge_graph_relations.json",
        relations
    )

    save_json(
        "knowledge_graph.json",
        {
            "nodes": nodes,
            "relations": relations
        }
    )
    report_progress("graph", "Saving graph and source references", progress=89)

    # --------------------------------------------------------
    # HTML GRAPH VISUALISATION
    # --------------------------------------------------------

    print("[6] JSON files generated successfully.")
    print("[7] Generating graph visualisation...")

    viewer_path = output_path / "graph_viewer.html"

    generate_visualisation(
        nodes,
        relations,
        viewer_path
    )
    report_progress("graph", "Finishing the knowledge graph", progress=90)

    print(f"HTML graph generated: {viewer_path}")

    # --------------------------------------------------------
    # GRAPH RAG — QUERY, RETRIEVE, ANSWER, AND STUDY GUIDANCE
    # --------------------------------------------------------

    if query is None:
        print("\nEnter your question about this material.")
        query = input("You: ").strip()

    if query:
        print("\n[8] Running MissionBriefing retrieval...")
        node_index, valid_relations = load_graph(output_path / "knowledge_graph.json")
        routing = classify_query(client, query)

        if routing["decision"] == "no_search":
            answer = routing["direct_response"] or "How may I help you?"
            retrieval_result = None
            keywords = []
        else:
            keywords = extract_search_keywords(client, query)
            retrieval_result = search_graph(
                node_index, valid_relations, keywords,
                max_nodes=DEFAULT_MAX_NODES,
                max_relations=DEFAULT_MAX_RELATIONS
            )
            attach_learning_assets(retrieval_result, extracted.get("images", []))
            answer = generate_answer(client, query, retrieval_result)

        query_result = {
            "query": query,
            "routing": routing,
            "keywords": keywords,
            "retrieval": retrieval_result,
            "answer": answer
        }
        with open(output_path / "retrieved_context.json", "w", encoding="utf-8") as file:
            json.dump(query_result, file, indent=4, ensure_ascii=False)

        print("\nMISSIONBRIEFING — ANSWER")
        print("=" * 55)
        print(answer)
        print(f"\nRetrieval trace: {output_path / 'retrieved_context.json'}")
    else:
        print("\nNo query supplied; retrieval stage skipped.")

    print("\nPROCESSING COMPLETE")
    print("=" * 55)

    print(f"Output directory: {output_path}")
    print(f"Nodes: {len(nodes)}")
    print(f"Relations: {len(relations)}")
    print(f"Chunks: {len(chunks)}")

    print("=" * 55)


# ============================================================
# ENTRY POINT
# ============================================================

if __name__ == "__main__":

    parser = argparse.ArgumentParser(
        description="MissionBriefing Document-to-Knowledge-Graph Engine"
    )

    parser.add_argument(
        "source",
        help="PDF/DOCX/PPTX/XLSX/TXT/MD/HTML file path or web article URL"
    )

    parser.add_argument(
        "--query",
        help="Question to ask after document ingestion; omit to be prompted interactively"
    )

    args = parser.parse_args()

    try:

        process(args.source, args.query)

    except Exception as error:

        print(f"\nFATAL ERROR: {error}")
        raise
