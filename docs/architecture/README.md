# MCCIA Video RAG: Agentic Graph RAG architecture (whiteboard export)

Six diagrams, the same content in every format:

| # | Diagram | What it shows |
| --- | --- | --- |
| 1 | Overview | Three planes: ingestion, knowledge, query |
| 2 | Full architecture | One video through six lanes: video in, media to text, understanding, knowledge stores, ask, watch the moment |
| 3 | Agent loop | Router, agent, read-only graph and search tools, answer, fallback |
| 4 | Batch and slots | N files, P at a time, inner batches sharing the global slots |
| 5 | Scaling 2 to N | The same design on this laptop, one larger server, several machines |
| 6 | Data model | Tables for processing, search indexes and the knowledge graph |

Highlighted (blue) boxes are the Agentic Graph RAG parts.

## Which file to use

| File | Best for | Editable |
| --- | --- | --- |
| `mccia-architecture.drawio` | draw.io / diagrams.net (one page per diagram). Many diagram tools that import draw.io files accept it too. | Yes: every box, label and arrow; arrows stay attached when boxes move |
| `mccia-architecture.excalidraw` | Excalidraw (excalidraw.com: Open, or drag the file in). All six diagrams on one canvas, one frame each. | Yes |
| `mermaid/*.mmd`, `mermaid/all-diagrams.md` | Any tool with a Mermaid import or app (for example draw.io: Arrange > Insert > Advanced > Mermaid; Excalidraw: Mermaid to Excalidraw). Layout is automatic, so it differs from the hand-placed versions. | Yes, as text |
| `svg/*.svg` | Any whiteboard that accepts images (drag and drop). Sharp at any zoom. `00-all-diagrams.svg` has all six stacked. | As an image |
| `png/*.png` | Any whiteboard, slide or chat (2x resolution). | No |

## Regenerating

All formats come from one model, so a change is made once:

```
python src/export.py out          # SVG, draw.io, Excalidraw
python src/build_mermaid.py out/mermaid
```

`src/model.py` holds every box, word and arrow. `rsvg-convert -z 2 file.svg -o file.png` makes the PNGs.
