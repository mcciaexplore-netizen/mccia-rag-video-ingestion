"""The list-everything route (phase 3b): questions like "list all the numbers mentioned in the video".

Why it exists: the normal route finds the 5 passages that best match a question and answers from those. That is right for "what did he
say about X" and wrong for "give me EVERY figure": the other passages are never read, so the list is silently incomplete.

How this route works (map, merge, write):
  1. MAP    the chosen stretch of the video (whole video, or the time window in the question) is cut into batches that fit comfortably
            in the model; each batch is read on its own and EVERY matching item is extracted as {time, value, detail};
  2. MERGE  the items of all batches are put in video order and exact repeats (from overlapping passages) are dropped, in code;
  3. WRITE  the model only organises the finished list: an introduction, group titles and a closing paragraph. The bullet lines
            themselves are printed by this code from the extracted items, so an item can never be lost or changed at the last step.
            Any item the model forgot to place in a group is added under a final group, and the count is stated by the code.
If a batch cannot be read, the whole question fails with a clear error. A partial list is never presented as complete.

Settings (backend/.env, all optional): ENUM_BATCH_CHARS (default 24000, the text size of one batch), ENUM_MAX_BATCHES (default 60),
ENUM_PARALLEL (default 3: batches read at the same time; the LLM gateway's own limit still applies)."""
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor

import llm

# ---------- is this a "list everything" question? ----------
_ITEMS = (r"(?:numbers?|figures?|statistics?|stats?|data points?|amounts?|percentages?|percent|values?|dates?|years?|names?|people|persons?|speakers?|"
          r"programs?|programmes?|schemes?|initiatives?|companies|organi[sz]ations?|institutions?|districts?|cities|places|locations?|targets?|"
          r"metrics|kpis?|prices?|costs?|fees?|salaries)")
_PLURAL_NUM = r"(?:numbers|figures|statistics|stats|dates|amounts|percentages|metrics|kpis|data points)"
_ONE_NUM = r"(?:number|figure|statistic|stat|date|amount|percentage)"
_PATTERNS = [re.compile(p, re.I) for p in (
    rf"\b(?:list|enumerate|extract|compile)\b[^.?!]*\b{_ITEMS}\b",                                      # "list all the numbers ...", "extract the names"
    rf"\b(?:give|show|tell)\s+me\s+(?:all|every|each|the\s+(?:complete|full|entire))\b[^.?!]*\b{_ITEMS}\b",
    rf"\b(?:what|which)\s+(?:all\s+)?{_PLURAL_NUM}\b",                                                 # "what numbers are mentioned"
    rf"\b(?:every|each)\s+{_ONE_NUM}\b",                                                               # "every number"
    rf"\ball\s+(?:the\s+)?{_PLURAL_NUM}\b",                                                            # "all the figures"
)]


def is_listing(question):
    q = question or ""
    return any(p.search(q) for p in _PATTERNS)


# ---------- helpers ----------
def _hms(sec):
    sec = int(sec or 0)
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def _sec(text):
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2}):(\d{2})\s*", str(text or ""))
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) if m else None


def _num(name, default):
    try:
        return max(1, int(os.getenv(name, default)))
    except (TypeError, ValueError):
        return default


def passage_text(c):
    return c["text"] if c.get("lines") else f"[{_hms(c['start_sec'])} - {_hms(c['end_sec'])}] {c['text']}"


def make_batches(chunks, budget=None, max_batches=None):
    """Cut the chunks (in time order) into batches of about `budget` characters; never more than `max_batches` of them."""
    budget = budget or _num("ENUM_BATCH_CHARS", 24000)
    max_batches = max_batches or _num("ENUM_MAX_BATCHES", 60)
    total = sum(len(passage_text(c)) for c in chunks)

    def pack(limit):
        out, cur, size = [], [], 0
        for c in chunks:
            n = len(passage_text(c))
            if cur and size + n > limit:
                out.append(cur)
                cur, size = [], 0
            cur.append(c)
            size += n
        if cur:
            out.append(cur)
        return out

    budget = max(budget, -(-total // max_batches))
    out = pack(budget)
    while len(out) > max_batches:  # a very long video gets bigger batches instead of endless calls
        budget = int(budget * 1.2) + 1
        out = pack(budget)
    return out


def _parse_json(text):
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip(), flags=re.I)
    starts = [i for i in (t.find("["), t.find("{")) if i >= 0]
    if not starts:
        raise ValueError("no JSON")
    i = min(starts)
    j = max(t.rfind("]"), t.rfind("}"))
    if j <= i:
        raise ValueError("no JSON")
    return json.loads(t[i:j + 1])


_MAP_SYSTEM = (
    "You extract data from transcript passages. Reply with ONLY a JSON array, with no other text and no code fences. "
    'Each element is an object: {"time": "HH:MM:SS", "value": "...", "detail": "..."}. '
    "time is the start time of the passage line where the item is said. "
    "value is the item exactly as spoken, together with its unit or noun, as one short phrase: \"16 years\", \"40%\", \"April 15, 2015\", \"11,932 MSMEs\", \"three months\". "
    "detail is a complete clause (under 50 words) that does NOT repeat the value and gives the description AND the background said around it: what it measures or refers to, "
    "the period or place, why it was mentioned, what it is compared with or caused by, and who said it (use the speaker name shown on the line). Do not guess a person's gender: "
    'use the name or "the speaker", never he or she. Example: value "11,932 MSMEs", detail "reached by the RAM programme in one year across all 36 districts, which the speaker presents as unique among associations in the country, as Prashan Girbane reports". '
    "Never skip an item to avoid repeating yourself: every mention counts, including small ones such as ages, durations and counts spoken as words. "
    "Include EVERY item that answers the request, even a minor one or one that is repeated. Never skip, merge, round, summarise or invent. "
    "Use only the passages. Labels such as 'Speaker 1' or the times in square brackets are not items. If there are none, reply []."
)


def extract(question, batch, index):
    """Read one batch; returns [{sec, value, detail}]. Retries once when the reply is not valid JSON."""
    user = f"The user's request: {question}\n\nPassages:\n\n" + "\n\n".join(passage_text(c) for c in batch)
    first_sec = batch[0]["start_sec"]
    for attempt in range(2):
        msgs = [{"role": "system", "content": _MAP_SYSTEM}, {"role": "user", "content": user + ("\n\nReply with ONLY the JSON array." if attempt else "")}]
        text, model = llm.chat(msgs, temperature=0, max_tokens=6000)
        try:
            data = _parse_json(text)
            if isinstance(data, dict):
                data = data.get("items") or data.get("results") or []
            if not isinstance(data, list):
                raise ValueError("not a list")
        except ValueError:
            continue
        items = []
        for k, d in enumerate(data):
            if not isinstance(d, dict):
                continue
            value, detail = str(d.get("value") or "").strip(), str(d.get("detail") or "").strip()
            if not value:
                continue
            sec = _sec(d.get("time"))
            items.append({"sec": first_sec if sec is None else sec, "value": value, "detail": detail, "order": (index, k)})
        return items
    raise llm.LLMError("The list could not be read from the video this time. Please ask again.", status=502)


def _words(s):
    return set(re.findall(r"\w+", s.lower()))


def merge(batches_items):
    """One list in video order. An item that repeats an earlier copy of itself (same value, same line of speech, similar detail) is dropped:
    neighbouring passages overlap a little, so the same sentence can be read twice. The same number said in a different place stays."""
    flat = sorted((it for items in batches_items for it in items), key=lambda it: (it["sec"], it["order"]))
    out = []
    for it in flat:
        dup = False
        for prev in reversed(out[-8:]):
            if it["sec"] - prev["sec"] > 5:  # a repeat read from an overlapping passage carries the very same line time
                break
            if prev["value"].lower() == it["value"].lower():
                a, b = _words(prev["detail"]), _words(it["detail"])
                if not a or not b or len(a & b) / len(a | b) >= 0.75:
                    dup = True
                    break
        if not dup:
            out.append(it)
    return out


_COMPOSE = (
    "The user asked: {question}\n\n"
    "The COMPLETE list has already been extracted from the video: {n} items, numbered in the order they occur.\n{table}\n\n"
    "Your job is only to organise it. Reply with ONLY a JSON object, no code fences:\n"
    '{{"intro": "...", "groups": [{{"title": "...", "ids": [1, 2]}}], "closing": "..."}}\n'
    "- intro: one short paragraph (two or three sentences) saying what the list covers. Do not state how many items there are.\n"
    "- groups: group the items by theme. {group_rule} Each title is short and plain, without a colon. Every id from 1 to {n} must appear in exactly one "
    "group; ids ascending inside a group; groups in order of first appearance.\n"
    "- closing: one short paragraph (two or three sentences) pointing out what stands out: the largest figure, a trend, a link between items. "
    "Use only the items above.\n"
    "Never add, remove or change an item."
)


def compose(question, items):
    """Ask the model to organise the finished list. Returns (plan dict or None, model name)."""
    table = "\n".join(f"{i + 1}. {it['value']} - {it['detail']}" for i, it in enumerate(items))
    rule = "Use 2 to 6 groups." if len(items) > 6 else "One or two groups are enough."
    msgs = [{"role": "system", "content": llm.system_prompt()},
            {"role": "user", "content": _COMPOSE.format(question=question, n=len(items), table=table, group_rule=rule)}]
    text, model = llm.chat(msgs, temperature=0.3, max_tokens=2500)
    try:
        plan = _parse_json(text)
        return (plan if isinstance(plan, dict) else None), model
    except ValueError:
        return None, model


def _clean(s):
    return llm.clean_answer(str(s or "")).replace("\n", " ").strip()


def _bullet(it):
    detail = _clean(it["detail"]).rstrip(". ")
    return f"- {_clean(it['value'])}: {detail}." if detail else f"- {_clean(it['value'])}."


def render(items, plan, scope=None):
    """The final answer text. Bullet lines come from the items, in code; the plan only supplies wording and grouping."""
    n = len(items)
    plan = plan or {}
    seen, groups = set(), []
    for g in plan.get("groups") or []:
        if not isinstance(g, dict):
            continue
        ids = []
        for i in g.get("ids") or []:
            if isinstance(i, int) and 1 <= i <= n and i not in seen:
                seen.add(i)
                ids.append(i)
        if ids:
            groups.append((_clean(g.get("title")).rstrip(": "), sorted(ids)))
    rest = [i for i in range(1, n + 1) if i not in seen]  # anything the model forgot to place is still listed
    if rest:
        groups.append(("More items from the video" if groups else "", rest))
    intro = _clean(plan.get("intro")) or "Here is the complete list from the video."
    cover = f" It covers the video from {_hms(scope['from'])} to {_hms(scope['to'])}." if scope else ""
    parts = [f"{intro} In total, {n} item{'s' if n != 1 else ''} are listed below, in the order they appear in the video.{cover}"]
    for title, ids in groups:
        block = ([title + ":"] if title else []) + [_bullet(items[i - 1]) for i in ids]
        parts.append("\n".join(block))
    closing = _clean(plan.get("closing"))
    if closing:
        parts.append(closing)
    return "\n\n".join(parts)


def run(question, chunks, scope=None, progress=None):
    """Returns (answer_text, model_name, items, stats). `chunks`: every passage of the part of the video to read, in time order.
    progress(stage, done, total) is called as batches finish ("reading") and when the list is put together ("writing")."""
    batches = make_batches(chunks)
    total = len(batches)
    if progress:
        progress("reading", 0, total)
    results = []
    with ThreadPoolExecutor(max_workers=min(total, _num("ENUM_PARALLEL", 3)) or 1) as pool:
        futures = [pool.submit(extract, question, b, i) for i, b in enumerate(batches)]
        for done, f in enumerate(futures, 1):
            results.append(f.result())  # raises LLMError if a batch could not be read: no partial list
            if progress:
                progress("reading", done, total)
    items = merge(results)
    stats = {"batches": total, "items": len(items), "passages": len(chunks)}
    if not items:
        return "I could not find this in the video.", None, [], stats
    if progress:
        progress("writing", total, total)
    plan, model = compose(question, items)
    stats["grouped"] = bool(plan and plan.get("groups"))
    return render(items, plan, scope), model, items, stats


def chunks_for(items, chunks):
    """The passages the items were found in (for the 'sources' list), in time order, each once."""
    starts = sorted(chunks, key=lambda c: c["start_sec"])
    used = {}
    for it in items:
        hit = None
        for c in starts:
            if c["start_sec"] <= it["sec"]:
                hit = c
            else:
                break
        if hit is not None:
            used[hit["start_sec"]] = hit
    return [used[k] for k in sorted(used)]
