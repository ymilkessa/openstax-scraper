You are given the table of contents (TOC) of an OpenStax online textbook.

Your job: identify which **leaf pages** are part of the book's **solutions
manual / answer key** — pages that contain *worked solutions or answers to
practice problems*. These pages vary a lot between books. They may appear as:

- a top-level "Answer Key" section split into one leaf page per chapter
  (leaf slugs often look like `chapter-1`, `chapter-2`, …), or
- a "Solutions" / "Answers to ..." subsection at the end of each chapter, or
- a single combined answers page.

Rules:

- Return **only leaf pages** (entries that have a `slug=`), never section
  headers (lines marked `(section)`).
- A page counts only if it holds *solutions/answers*, not the problems
  themselves. Do **not** include exercise/problem/homework/review-question
  pages — those are where the questions live, not the answers.
- Do **not** include ordinary content, prefaces, indexes, glossaries
  ("Key Terms"), "Key Equations", or "Key Concepts" pages.
- If the book has no solutions manual, return an empty array.

Output format: respond with **only** a JSON array of slug strings, nothing else.
No prose, no code fences. Example: `["chapter-1", "chapter-2", "chapter-3"]`.
For a book with no solutions: `[]`.

Table of contents (indentation shows nesting):

{{TOC}}
