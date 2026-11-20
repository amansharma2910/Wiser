---
type: fix_plan
issue: telegram-plan-markdown
severity: medium
status: applied
related_feature: course-planner
linear_issue: null
created: 2026-11-21
updated: 2026-11-21
---

# Fix plan: the course plan shows raw Markdown on Telegram

Severity is medium: the plan arrives complete and readable, but it looks broken at the moment a learner decides whether to commit. Nothing is lost or blocked.

## 1. Issue

The syllabus message on Telegram shows literal Markdown: `**retrieval augmented generation**`, `**1. Why RAG exists**  (day 1)`, a `---` line between sections and `  - ` bullets. The length warning shows `**narrow**`, `**split**` and `**proceed**` the same way.

## 2. Business Impact

The syllabus is the first thing Wiser delivers after intake, and the learner approves or revises the course based on it. Stray asterisks and dashes make the product look unfinished at the point of highest drop-off risk.

## 3. Root Cause

The planner writes Markdown, and the Telegram adapter sends plain text.

- `syllabus()` in `backend/src/wiser/planner/copy.py` emits `**bold**` for the concept, each topic heading and the `/approve` and `/revise` commands, `---` rules between sections, and `  - ` bullets for subtopics.
- `length_warning()` in the same file emits `**narrow**`, `**split**` and `**proceed**`.
- `TelegramAdapter.send` (`backend/src/wiser/channels/telegram.py:109-112`) posts `chat_id` and `text` with no `parse_mode`, which has been the contract since the adapter was added. Telegram shows every character literally.
- Telegram has no rule or list entity in any parse mode, so `---` and `-` bullets would stay literal even with a parse mode on.
- No test checks the text for markup, so this was not caught.

## 4. Chosen Strategy and Rationale

Strategy A, chosen by the user on 2026-11-21: make the planner messages plain text at the source.

- `syllabus()`: drop `**` from the concept, topic headings and commands. Remove the `---` lines, leaving a blank line of extra spacing between sections (chosen by the user on 2026-11-21). Render subtopics as `• ` bullets. Collapse the double space before `(day N)` to one.
- `length_warning()`: drop `**` around narrow, split and proceed.
- `DRAFT_SYSTEM` in `prompts.py`: one added line asking for plain text with no Markdown, so model-written overview, notes and closing do not reintroduce markup.

Trade-off accepted: bold is lost. Structure comes from spacing, numbering and bullets instead. In exchange, the transport contract and every other message are untouched, and there is no risk of Telegram rejecting a message for bad formatting.

Not chosen: B (`parse_mode=HTML` at the adapter, keeps bold, but affects every outbound message and a single escaping slip dead-letters a message) and C (MarkdownV2, the most escaping and the highest rejection risk).

## 5. Affected Files

- `backend/src/wiser/planner/copy.py`: `syllabus()`, `length_warning()`.
- `backend/src/wiser/planner/prompts.py`: `DRAFT_SYSTEM`.
- `backend/tests/unit/test_planner_unit_cases.py`: new cases asserting the two messages carry no Markdown.

Not touched: `channels/telegram.py`, the outbox, `planner/markdown.py` (the course file on disk stays Markdown, which is correct for a file).

## 6. Regression Risk

Low. The change is to message wording only. Existing planner assertions match on phrases ("about 6 weeks", "narrow, split or proceed", "No verified reading yet", URLs on their own line), none of which depend on the markup. The CLI prints outbox bodies, so its output also becomes plain, which is an improvement. Chunking splits on blank lines first, and the extra blank line between sections only adds split points.

## 7. Test Plan

1. New unit cases: `syllabus()` output contains no `**` and no line equal to `---`; subtopics render as `• ` lines; `length_warning()` output contains no `**`.
2. New unit case: `DRAFT_SYSTEM` asks for plain text.
3. Full backend suite passes (unit, contract, integration).
4. Manual: plan a course over Telegram and confirm the syllabus shows no asterisks or dashes.

## 8. Rollback Plan

Revert the commit. No data, schema or config changes are involved, and stored syllabus versions hold structured content, not message text.
