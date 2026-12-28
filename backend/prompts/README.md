# Answer instructions

This folder controls how the assistant writes its answers.

| File | What it is |
|---|---|
| `Instruction_prompt.md` | THE instruction sheet. The model follows it for every answer: how to tell a summary/analysis question from a fact question, the points-first Perplexity-style layout, plain-text rules, speaker rules, what to say when the answer is not in the video. |

How it works
- The sheet is read on every question. Edit, save, ask again. No restart.
- Lines starting with `@` at the top are settings for the program (not shown to the model):
  - `@temperature_analysis` (default 0.6): used for summaries, analysis, "why/how", explanations. Higher = freer wording.
  - `@temperature_factual` (default 0.2): used for single-fact questions. Lower = closer to the text.
  - `@max_tokens_analysis` / `@max_tokens_factual`: how long the answer may be.
- The program decides the type of question with simple keyword rules in `summarize.py` (`is_analysis`, `is_broad`). The reply of `/ask` says which it used (`mode`: analysis or factual, and `whole_video`).
- Questions about the whole video also get the overview and the part summaries (made as the last step of processing, see `summarize.py`).
- If the sheet is missing or empty, the built-in prompt in `llm.py` is used.
- Besides the sheet, the code removes markdown symbols (`**`, `__`, `#` headings, backticks) from every answer.
- Update the change log at the bottom of the sheet when you change it.

Structured answers (see `docs/modules/Core_Structured_Answers.md`)
- For normal answers the app appends a constant contract (`structured.py`) to this sheet and asks the model for JSON fields in a fixed order. The contract says it replaces the plain-text format rules of section 8 for those answers.
- Those answers are rendered as Markdown. The list-everything route, the tool agent and any fallback still use the plain-text rules in this sheet.
