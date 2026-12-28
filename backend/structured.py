"""Structured answers: a fixed order (lead answer, ordered sections, verified citations), enforced by the model's output format.

How it works
  1. The model must answer with JSON in a fixed field order (strict JSON schema): [plan], insufficient_context, direct_answer, sections, cited_anchors.
     Because the fields are written in that order, the lead answer is committed before the explanation and the citations.
  2. Every passage in the prompt carries an anchor tag: [C1] (source=..., chunk_id=...) text. The model cites by tag only.
  3. finalize_structured_response() drops tags that were never supplied, renders the answer as Markdown, and returns what the chat stores:
     the Markdown (never the JSON wrapper), the resolved chunk ids and a short snippet of each.

Fallbacks (the answer is never lost):
  * STRUCTURED_ANSWERS=0, the list-everything route and the tool agent use the old plain-text path.
  * The provider rejects the schema (HTTP 400/404/422), or the reply is not valid JSON, or has no direct_answer: the question is asked again
    the old way and the old plain-text answer is returned (StructuredFallback is caught in app.py).
  * A reply that is almost right (missing optional fields) is repaired: only direct_answer is required.
  * Unknown or repeated anchors are dropped (counted in METRICS); insufficient_context forces an empty citation list.
  * Rate-limit and key errors are NOT retried: they are real and are reported as before.
Settings (env): STRUCTURED_ANSWERS (1 = on; off by default while the automated tests run), STRUCTURED_REASONING_MODELS (comma list of model-name
parts that plan internally, default "gpt-oss,thinking,reasoning": for them the schema has no `plan` field).
"""
import json
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ValidationError

import llm

log = logging.getLogger("structured")
METRICS = {"answers": 0, "fallbacks": 0, "dropped_anchors": 0, "insufficient": 0, "repaired": 0}

# Slot 1 contract. Constant: no timestamps, ids or per-request values. It is appended to the instruction sheet (llm.system_prompt()),
# so the whole system message stays byte for byte the same across users, chats and turns.
STATIC_SLOT_1_SYSTEM = """You are a grounded RAG assistant. Write in plain, active-voice prose and explain technical terms clearly on first use.

Follow this exact section order in every response:
1. Lead answer first (`direct_answer`): Open with a direct 1–2 sentence answer grounded only in the supplied Slot 4 chunks and thread context. Bold only the core answer phrase or key figure in this opening.
2. Ordered explanation second (`sections`): Group supporting details under clear subheadings from core mechanism to practical steps, trade-offs, and edge cases. Use `steps` for sequential flows, `bullets` with one idea per bullet for grouped items, and `paragraph` for brief prose. Omit filler intros and wrap-ups.
3. Grounded citations last (`cited_anchors`): List only supplied Slot 4 anchor tags (for example, `C1`, `C2`) that directly support statements in `direct_answer` or `sections`. Never invent anchors, chunk IDs, file names, or URLs.
4. Missing-context fallback: If the supplied Slot 4 chunks and active thread context do not contain enough evidence to answer the question, set `insufficient_context` to `true`, state plainly in `direct_answer` what is missing from the provided sources, leave `cited_anchors` empty, and include only concrete next steps in `sections` if supported."""

# Rules of this application that the contract above must not lose (they stay constant too).
APP_RULES = """

Application rules for the fields above: answer in the language of the question. Begin `direct_answer` with "I could not find this in the video." whenever `insufficient_context` is true, then say what is missing. Do not put timestamps or time ranges in any field (the app shows exact times separately). In `bullets` and `steps` every item is one complete thought of one or two lines. This field structure replaces any plain-text formatting rule given earlier in this message."""


class OrderedSection(BaseModel):
    heading: str
    format: Literal["paragraph", "bullets", "steps"]
    items: list[str]


class StructuredRAGResponse(BaseModel):
    plan: list[str]  # for models that do not plan internally: 2-4 outline points written before the answer
    insufficient_context: bool
    direct_answer: str
    sections: list[OrderedSection]
    cited_anchors: list[str]


class StructuredRAGResponseNoPlan(BaseModel):  # the variant for reasoning models (they already plan in their own reasoning channel)
    insufficient_context: bool
    direct_answer: str
    sections: list[OrderedSection]
    cited_anchors: list[str]


class StructuredFallback(Exception):
    """The structured route could not produce an answer; the caller uses the old plain-text route."""


@dataclass
class ChunkRef:
    chunk_id: str
    text: str
    source: str


@dataclass
class FinalizedTurn:
    markdown: str
    cited_chunk_ids: list = field(default_factory=list)
    cited_snippets: dict = field(default_factory=dict)  # chunk_id -> text[:240]
    insufficient: bool = False
    dropped_anchors: list = field(default_factory=list)


def enabled():
    # While the automated tests run the structured route is off unless a test switches it on, so their fake model keeps working.
    default = "0" if os.getenv("MCCIA_TESTING") == "1" else "1"
    return os.getenv("STRUCTURED_ANSWERS", default) == "1"


def is_reasoning_model(name):
    parts = [p.strip().lower() for p in os.getenv("STRUCTURED_REASONING_MODELS", "gpt-oss,thinking,reasoning").split(",") if p.strip()]
    return any(p in (name or "").lower() for p in parts)


# ---------- the schema ----------
def _strict(node, defs):
    """Inline $ref, forbid extra keys and require every key (what strict structured output asks for); property order is kept."""
    if isinstance(node, dict):
        if "$ref" in node:
            return _strict(defs[node["$ref"].split("/")[-1]], defs)
        out = {k: _strict(v, defs) for k, v in node.items() if k not in ("title", "default", "$defs", "description")}
        if out.get("type") == "object":
            out["additionalProperties"] = False
            out["required"] = list(out.get("properties", {}))
        return out
    if isinstance(node, list):
        return [_strict(v, defs) for v in node]
    return node


_schemas = {}


def json_schema(include_plan):
    if include_plan not in _schemas:
        model = StructuredRAGResponse if include_plan else StructuredRAGResponseNoPlan
        raw = model.model_json_schema()
        _schemas[include_plan] = _strict(raw, raw.get("$defs", {}))
    return _schemas[include_plan]


def schema_bytes(include_plan):
    """The exact text of the schema as it is sent; identical on every request (property order kept, nothing sorted)."""
    return json.dumps(json_schema(include_plan), separators=(",", ":"), ensure_ascii=False)


def response_format(include_plan):
    return {"type": "json_schema", "json_schema": {"name": "structured_rag_response", "strict": True, "schema": json_schema(include_plan)}}


# ---------- Slot 4: anchors ----------
def tag_passages(chunks, default_video_id, default_source, episodic_items=None, thread_id=""):
    """Number the retrieved passages (and recalled old turns) C1, C2, ... Returns (text for the prompt, {anchor: ChunkRef}).
    Format of an entry: [C1] (source=<file or chat>, chunk_id=<id>) <text>"""
    blocks, refs, n = [], {}, 0
    for c in chunks:
        n += 1
        a = f"C{n}"
        vid = c.get("video_id") or default_video_id
        src = c.get("video_title") or default_source
        text = c["text"] if c.get("lines") else f"[{c['start']} - {c['end']}] {c['text']}"
        refs[a] = ChunkRef(chunk_id=f"{vid}@{c['start_sec']}", text=c["text"], source=src)
        blocks.append(f"[{a}] (source={src}, chunk_id={refs[a].chunk_id}) {text}")
    for it in episodic_items or []:
        n += 1
        a = f"C{n}"
        refs[a] = ChunkRef(chunk_id=f"{thread_id}#msg{it['seq']}", text=it["content"], source="earlier in this chat")
        blocks.append(f"[{a}] (source=earlier in this chat, chunk_id={refs[a].chunk_id}) {it['content'].strip()[:700]}")
    return "\n\n".join(blocks), refs


# ---------- parsing and validation ----------
def parse(text, include_plan):
    """JSON text -> StructuredRAGResponse. Strips code fences; repairs a reply that only lacks optional fields."""
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    try:
        data = json.loads(t)
    except ValueError as e:
        raise StructuredFallback("the reply is not valid JSON") from e
    if not isinstance(data, dict):
        raise StructuredFallback("the reply is not a JSON object")
    try:
        return StructuredRAGResponse.model_validate({"plan": [], **data}) if "plan" not in data else StructuredRAGResponse.model_validate(data)
    except ValidationError:
        pass
    da = data.get("direct_answer")
    if not isinstance(da, str) or not da.strip():
        raise StructuredFallback("the reply has no direct_answer")
    secs = []
    for s in data.get("sections") if isinstance(data.get("sections"), list) else []:
        if isinstance(s, dict) and isinstance(s.get("heading"), str) and isinstance(s.get("items"), list):
            secs.append(OrderedSection(heading=s["heading"], format=s.get("format") if s.get("format") in ("paragraph", "bullets", "steps") else "paragraph",
                                       items=[str(i) for i in s["items"]]))
    METRICS["repaired"] += 1
    anchors = data.get("cited_anchors")
    return StructuredRAGResponse(plan=[], insufficient_context=bool(data.get("insufficient_context")), direct_answer=da, sections=secs,
                                 cited_anchors=[a for a in anchors if isinstance(a, str)] if isinstance(anchors, list) else [])


def _one_line(s):
    return re.sub(r"\s+", " ", str(s or "")).strip()


def render_markdown(parsed, verified):
    """direct_answer first, then each section under ### heading, then ### Sources (only verified anchors). Deterministic."""
    out = [parsed.direct_answer.strip()]
    for sec in parsed.sections:
        items = [_one_line(i) for i in sec.items if _one_line(i)]
        head = _one_line(sec.heading).lstrip("#").strip()
        if not items and not head:
            continue
        lines = ["### " + head] if head else []
        if sec.format == "steps":
            lines += [f"{n}. {i}" for n, i in enumerate(items, 1)]
        elif sec.format == "bullets":
            lines += [f"* {i}" for i in items]
        else:
            lines.append("\n\n".join(items))
        out.append("\n".join(lines))
    if verified:
        out.append("### Sources\n" + "\n".join(f"* [{a}] {ref.source}" for a, ref in verified))
    return "\n\n".join(p for p in out if p)


def finalize_structured_response(parsed, anchor_to_chunk):
    """Verify the citations, render the Markdown, resolve the chunk ids to store."""
    seen, verified, dropped = set(), [], []
    for a in parsed.cited_anchors:
        a = str(a).strip().strip("[]")
        if a in seen:
            continue
        seen.add(a)
        if a in anchor_to_chunk:
            verified.append((a, anchor_to_chunk[a]))
        else:
            dropped.append(a)
    if parsed.insufficient_context:
        verified = []  # nothing supports a "not found" answer
        METRICS["insufficient"] += 1
    if dropped:
        METRICS["dropped_anchors"] += len(dropped)
        log.warning("dropped unknown anchors from the model's citations: %s", dropped)
    ids, snippets = [], {}
    for _, ref in verified:
        if ref.chunk_id not in snippets:
            ids.append(ref.chunk_id)
            snippets[ref.chunk_id] = ref.text[:240]
    return FinalizedTurn(markdown=render_markdown(parsed, verified), cited_chunk_ids=ids, cited_snippets=snippets,
                         insufficient=bool(parsed.insufficient_context), dropped_anchors=dropped)


# ---------- the call ----------
def answer(messages_builder, anchor_to_chunk, temperature, max_tokens):
    """Ask the model for the structured answer. messages_builder(system_extra) -> messages. Returns (FinalizedTurn, model).
    Raises StructuredFallback when the old plain-text route should be used instead."""
    include_plan = not is_reasoning_model(llm.settings()["model"])
    messages = messages_builder(STATIC_SLOT_1_SYSTEM_BLOCK)
    try:
        text, used = llm.chat(messages, max_tokens=max_tokens, temperature=min(float(temperature), 0.2), response_format=response_format(include_plan))
    except llm.LLMError as e:
        if re.search(r"error (400|404|422)\b", str(e)):  # the provider does not accept this schema or option
            METRICS["fallbacks"] += 1
            raise StructuredFallback("the provider rejected the structured format: " + str(e)[:120]) from e
        raise
    try:
        parsed = parse(text, include_plan)
    except StructuredFallback:
        METRICS["fallbacks"] += 1
        raise
    METRICS["answers"] += 1
    return finalize_structured_response(parsed, anchor_to_chunk), used


STATIC_SLOT_1_SYSTEM_BLOCK = "\n\n" + STATIC_SLOT_1_SYSTEM + APP_RULES  # appended to llm.system_prompt()
