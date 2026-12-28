"""Report documents: checks a structured report and builds a Word file (.docx) from it. No Google, no extra packages: the .docx is written by hand
(a .docx is a zip of small XML files), so it works the same on every server and the text never leaves this computer.

The look: Anthropic's own fonts (Tiempos, Styrene) are not available to everyone, so the closest fonts that ship with Windows and Mac Word are used
(a serif for the title and headings, a clean sans for the text; REPORT_FONT_HEADING / REPORT_FONT_BODY change them). The colours are Anthropic's
palette: slate text, clay-orange headings, kraft accents, a warm ivory page.
"""
import io
import os
import re
import zipfile
from xml.sax.saxutils import escape

MAX_SECTIONS, MAX_BLOCKS, MAX_CHARS, MAX_META = 60, 400, 100_000, 12

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class ReportError(Exception):
    def __init__(self, message, status=400, code="report_error"):
        super().__init__(message)
        self.status, self.code = status, code


INK = "191919"       # slate: title, sub-headings
TEXT = "3D3D3A"      # body text
MUTED = "6B6A65"     # sub-title, quotes, footer
CLAY = "CC785C"      # Anthropic clay: section headings, rule, labels
KRAFT = "D4A27F"     # quote bar, heading rule
PAPER = "FAF9F5"     # ivory page
CALLOUT = "F0EEE6"   # light cloud box
CALLOUT_LINE = "E3DFD2"


def fonts():
    return (os.getenv("REPORT_FONT_HEADING") or "Georgia").strip(), (os.getenv("REPORT_FONT_BODY") or "Calibri").strip()


_BOLD = re.compile(r"\*\*(.+?)\*\*")


def _clean(s, limit):
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(s or ""))  # control characters Word refuses
    return s.replace("\r\n", "\n").replace("\r", "\n").strip()[:limit]


def normalize(report):
    """Check and tidy a report. Shape:
       {title, subtitle?, meta?: [[label, value], ...], sections: [{heading, blocks: [block, ...]}], footer?}
       block = "plain paragraph" | {type: p|h2|bullets|numbered|quote|callout, text | items}
    Returns the cleaned report; raises ReportError (400) with a clear message when it is not usable."""
    if not isinstance(report, dict):
        raise ReportError("The report must be an object with a title and sections.", 400, "bad_report")
    title = _clean(report.get("title"), 200)
    if not title:
        raise ReportError("The report needs a title.", 400, "bad_report")
    secs = report.get("sections")
    if not isinstance(secs, list) or not secs:
        raise ReportError("The report needs at least one section.", 400, "bad_report")
    if len(secs) > MAX_SECTIONS:
        raise ReportError(f"A report can have at most {MAX_SECTIONS} sections.", 400, "bad_report")
    meta = []
    for item in (report.get("meta") or [])[:MAX_META]:
        if isinstance(item, (list, tuple)) and len(item) == 2 and _clean(item[0], 40) and _clean(item[1], 200):
            meta.append([_clean(item[0], 40), _clean(item[1], 200)])
    out_secs, blocks_n, chars = [], 0, len(title)
    for s in secs:
        if not isinstance(s, dict):
            raise ReportError("Each section must be an object with a heading and blocks.", 400, "bad_report")
        heading = _clean(s.get("heading"), 160)
        blocks = []
        for b in (s.get("blocks") or []):
            if isinstance(b, str):
                b = {"type": "p", "text": b}
            if not isinstance(b, dict):
                continue
            kind = b.get("type") or "p"
            if kind not in ("p", "h2", "bullets", "numbered", "quote", "callout"):
                kind = "p"
            if kind in ("bullets", "numbered"):
                items = [_clean(x, 2000) for x in (b.get("items") or []) if _clean(x, 2000)]
                if not items:
                    continue
                blk = {"type": kind, "items": items}
                chars += sum(len(x) for x in items)
                blocks_n += len(items)
            else:
                text = _clean(b.get("text"), 8000)
                if not text:
                    continue
                blk = {"type": kind, "text": text}
                chars += len(text)
                blocks_n += 1
            blocks.append(blk)
        if heading or blocks:
            out_secs.append({"heading": heading, "blocks": blocks})
            chars += len(heading)
        if blocks_n > MAX_BLOCKS or chars > MAX_CHARS:
            raise ReportError("This report is too long for one document. Shorten it or split it in two.", 400, "report_too_long")
    if not out_secs:
        raise ReportError("The report has no text in it.", 400, "bad_report")
    return {"title": title, "subtitle": _clean(report.get("subtitle"), 300), "meta": meta, "sections": out_secs,
            "footer": _clean(report.get("footer"), 200)}


# ---------------------------------------------------------------- the Word file
def _runs(text, base=""):
    """'a **b** c' -> Word runs; base is extra run properties (already in schema order, without bold)."""
    out, last = [], 0

    def run(t, bold):
        if t:
            rpr = ("<w:b/>" if bold else "") + base  # schema order: b before i, color, sz
            out.append('<w:r>' + (f"<w:rPr>{rpr}</w:rPr>" if rpr else "") + f'<w:t xml:space="preserve">{escape(t)}</w:t></w:r>')
    for m in _BOLD.finditer(text):
        run(text[last:m.start()], False)
        run(m.group(1), True)
        last = m.end()
    run(text[last:], False)
    return "".join(out)


def _p(style, text, extra_ppr="", base=""):
    ppr = (f'<w:pStyle w:val="{style}"/>' if style else "") + extra_ppr
    return "<w:p>" + (f"<w:pPr>{ppr}</w:pPr>" if ppr else "") + _runs(text, base) + "</w:p>"


def _document_xml(report):
    body, nums = [], []  # nums: one numbering instance per numbered list, so every list starts again at 1
    body.append(_p("Title", report["title"]))
    if report["subtitle"]:
        body.append(_p("Subtitle", report["subtitle"]))
    for i, (label, value) in enumerate(report["meta"]):
        last = i == len(report["meta"]) - 1
        rule = f'<w:pBdr><w:bottom w:val="single" w:sz="12" w:space="8" w:color="{CLAY}"/></w:pBdr><w:spacing w:after="240"/>' if last else ""
        body.append("<w:p><w:pPr><w:pStyle w:val=\"Meta\"/>" + rule + "</w:pPr>"
                    + _runs(label + ":  ", f'<w:color w:val="{CLAY}"/>').replace("<w:r><w:rPr>", "<w:r><w:rPr><w:b/>", 1) + _runs(value) + "</w:p>")
    for s in report["sections"]:
        if s["heading"]:
            body.append(_p("Heading1", s["heading"]))
        for b in s["blocks"]:
            t = b["type"]
            if t == "p":
                body.append(_p("", b["text"]))
            elif t == "h2":
                body.append(_p("Heading2", b["text"]))
            elif t == "quote":
                body.append(_p("Quote", b["text"]))
            elif t == "callout":
                body.append(_p("Callout", b["text"]))
            elif t == "bullets":
                body += [_p("ListBullet", x, '<w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>') for x in b["items"]]
            elif t == "numbered":
                nums.append(len(nums) + 2)  # numId 1 is the bullet list; numbered lists use 2, 3, ...
                body += [_p("ListNumber", x, f'<w:numPr><w:ilvl w:val="0"/><w:numId w:val="{nums[-1]}"/></w:numPr>') for x in b["items"]]
    if report["footer"]:
        body.append(_p("Footnote", report["footer"]))
    sect = ('<w:sectPr><w:footerReference w:type="default" r:id="rId3"/><w:pgSz w:w="11906" w:h="16838"/>'
            '<w:pgMar w:top="1300" w:right="1440" w:bottom="1300" w:left="1440" w:header="708" w:footer="600" w:gutter="0"/></w:sectPr>')
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<w:background w:color="{PAPER}"/><w:body>' + "".join(body) + sect + "</w:body></w:document>"), nums


def _styles_xml():
    hf, bf = fonts()
    rf = lambda f: f'<w:rFonts w:ascii="{escape(f)}" w:hAnsi="{escape(f)}" w:eastAsia="{escape(f)}" w:cs="{escape(f)}"/>'  # noqa: E731

    def style(sid, name, ppr="", rpr="", based="Normal", nxt=None, q=True):
        return (f'<w:style w:type="paragraph" w:styleId="{sid}"><w:name w:val="{name}"/>'
                + (f'<w:basedOn w:val="{based}"/>' if based else "") + (f'<w:next w:val="{nxt}"/>' if nxt else "")
                + ("<w:qFormat/>" if q else "") + (f"<w:pPr>{ppr}</w:pPr>" if ppr else "") + (f"<w:rPr>{rpr}</w:rPr>" if rpr else "") + "</w:style>")
    box = f'w:val="single" w:sz="4" w:space="6" w:color="{CALLOUT_LINE}"'
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f'<w:docDefaults><w:rPrDefault><w:rPr>{rf(bf)}<w:color w:val="{TEXT}"/><w:sz w:val="21"/><w:szCs w:val="21"/><w:lang w:val="en-GB"/></w:rPr></w:rPrDefault>'
            '<w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="336" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>'
            '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>'
            + style("Title", "Title", '<w:spacing w:before="0" w:after="80" w:line="240" w:lineRule="auto"/>', f'{rf(hf)}<w:color w:val="{INK}"/><w:sz w:val="56"/><w:szCs w:val="56"/>', nxt="Subtitle")
            + style("Subtitle", "Subtitle", '<w:spacing w:after="160"/>', f'<w:i w:val="0"/><w:color w:val="{MUTED}"/><w:sz w:val="24"/><w:szCs w:val="24"/>', nxt="Normal")
            + style("Meta", "Report Meta", '<w:spacing w:after="40"/>', '<w:sz w:val="20"/><w:szCs w:val="20"/>')
            + style("Heading1", "heading 1", f'<w:keepNext/><w:keepLines/><w:pBdr><w:bottom w:val="single" w:sz="6" w:space="3" w:color="{KRAFT}"/></w:pBdr>'
                    '<w:spacing w:before="420" w:after="140" w:line="240" w:lineRule="auto"/><w:outlineLvl w:val="0"/>',
                    f'{rf(hf)}<w:color w:val="{CLAY}"/><w:sz w:val="34"/><w:szCs w:val="34"/>', nxt="Normal")
            + style("Heading2", "heading 2", '<w:keepNext/><w:keepLines/><w:spacing w:before="260" w:after="60" w:line="240" w:lineRule="auto"/><w:outlineLvl w:val="1"/>',
                    f'<w:b/><w:color w:val="{INK}"/><w:sz w:val="26"/><w:szCs w:val="26"/>', nxt="Normal")
            + style("Quote", "Quote", f'<w:pBdr><w:left w:val="single" w:sz="18" w:space="9" w:color="{KRAFT}"/></w:pBdr><w:spacing w:before="120" w:after="160"/><w:ind w:left="360"/>',
                    f'<w:i/><w:color w:val="{MUTED}"/>')
            + style("Callout", "Callout", f'<w:pBdr><w:top {box}/><w:left {box}/><w:bottom {box}/><w:right {box}/></w:pBdr><w:shd w:val="clear" w:color="auto" w:fill="{CALLOUT}"/>'
                    '<w:spacing w:before="160" w:after="200"/><w:ind w:left="200" w:right="200"/>', f'<w:color w:val="{INK}"/>')
            + style("ListBullet", "List Bullet", '<w:spacing w:after="60"/><w:ind w:left="540" w:hanging="270"/>')
            + style("ListNumber", "List Number", '<w:spacing w:after="60"/><w:ind w:left="540" w:hanging="330"/>')
            + style("Footnote", "Report Footer", '<w:spacing w:before="480"/>', f'<w:color w:val="{MUTED}"/><w:sz w:val="18"/><w:szCs w:val="18"/>')
            + style("Footer", "footer", '<w:jc w:val="center"/><w:spacing w:after="0"/>', f'<w:color w:val="{MUTED}"/><w:sz w:val="17"/><w:szCs w:val="17"/>', q=False)
            + "</w:styles>")


def _numbering_xml(numbered_lists):
    hf, bf = fonts()
    bullet = ('<w:abstractNum w:abstractNumId="0"><w:multiLevelType w:val="hybridMultilevel"/><w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="bullet"/>'
              f'<w:lvlText w:val="&#8226;"/><w:lvlJc w:val="left"/><w:pPr><w:ind w:left="540" w:hanging="270"/></w:pPr><w:rPr><w:color w:val="{CLAY}"/></w:rPr></w:lvl></w:abstractNum>')
    decimal = ('<w:abstractNum w:abstractNumId="1"><w:multiLevelType w:val="hybridMultilevel"/><w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/>'
               f'<w:lvlText w:val="%1."/><w:lvlJc w:val="left"/><w:pPr><w:ind w:left="540" w:hanging="330"/></w:pPr><w:rPr><w:b/><w:color w:val="{CLAY}"/></w:rPr></w:lvl></w:abstractNum>')
    nums = '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>' + "".join(
        f'<w:num w:numId="{n}"><w:abstractNumId w:val="1"/><w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/></w:lvlOverride></w:num>' for n in numbered_lists)
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            + bullet + decimal + nums + "</w:numbering>")


def build_docx(report, title_note="Management report"):
    """The Word file (bytes) for a normalized report."""
    doc, numbered = _document_xml(report)
    W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    parts = {
        "[Content_Types].xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
            '<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml"/>'
            '<Override PartName="/word/settings.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml"/>'
            '<Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>'
            '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
            '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/></Types>',
        "_rels/.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
            '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/></Relationships>',
        "word/_rels/document.xml.rels": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering" Target="numbering.xml"/>'
            '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" Target="footer1.xml"/>'
            '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/settings" Target="settings.xml"/></Relationships>',
        "word/document.xml": doc,
        "word/styles.xml": _styles_xml(),
        "word/numbering.xml": _numbering_xml(numbered),
        "word/settings.xml": f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:settings {W}><w:displayBackgroundShape/><w:defaultTabStop w:val="720"/></w:settings>',
        "word/footer1.xml": f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:ftr {W}><w:p><w:pPr><w:pStyle w:val="Footer"/></w:pPr>'
            f'<w:r><w:t xml:space="preserve">{escape(title_note)}  |  page </w:t></w:r><w:r><w:fldChar w:fldCharType="begin"/></w:r>'
            '<w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r></w:p></w:ftr>',
        "docProps/core.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f'<dc:title>{escape(report["title"])}</dc:title><dc:creator>MCCIA Video RAG</dc:creator></cp:coreProperties>',
        "docProps/app.xml": '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"><Application>MCCIA Video RAG</Application></Properties>',
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in ("[Content_Types].xml", "_rels/.rels", "word/document.xml", "word/_rels/document.xml.rels", "word/styles.xml", "word/numbering.xml",
                     "word/settings.xml", "word/footer1.xml", "docProps/core.xml", "docProps/app.xml"):
            z.writestr(name, parts[name])
    return buf.getvalue()


def file_name(report):
    name = re.sub(r"[^\w\- ]+", "", report.get("title") or "report").strip().replace(" ", "_")[:80] or "report"
    return name + ".docx"
