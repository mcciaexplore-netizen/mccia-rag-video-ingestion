# Short, scannable answers

Branch: `Feature_Perplexity_Answers`

Answers are short paragraphs plus labelled bullets instead of long descriptive text.

## Files
- `backend/prompts/Instruction_prompt.md`: the answer rules (change log entry v6); re-read on every question, no restart needed
- `backend/prompts/README.md`: how the prompt and its `@` settings work
- `frontend/src/components/ChatBubble.jsx`: shows the label of each `Label: point` bullet in bold
- `frontend/src/index.css`: spacing and alignment of headings, paragraphs and bullets

## Rules in the prompt
- Paragraphs of at most 3 short sentences, one idea each.
- Bullets written as `Label: point` (label of 1 to 4 words).
- Overviews about 200 to 350 words; fact answers are one short paragraph plus 2 to 4 bullets.
- Settings at the top of the prompt: analysis temperature 0.4 and max tokens 1800 (factual: 0.2 and 2000).

## Notes
- The frontend builds cleanly. The look has not been checked in the app with a real question.
- Answers stay plain text; timestamps are shown separately as source chips.
