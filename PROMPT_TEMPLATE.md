# AgentPDF request template

Copy one block into a new conversation with the AgentPDF profile. Fill in the samples or replace the bracketed text. Keep approval as a separate reply after reviewing the proposed plan.

## Blank request

```text
Goal — [Create a new PDF or edit a specified document. Who will use it and for what?]
Authorized inputs — [Exact existing draft, local PDF, text or asset filenames and rights. Say none for a blank start.]
Targets — [Page numbers in the current order and identifying text, image or element to change.]
Constraints and units — [Paper, orientation, margins, positions, exact wording, typeface, size, spacing, colors, photo size or other requirements. Include units.]
Preserve — [Original files and all pages, words, styles, assets or layout details that must stay unchanged.]
Ordered steps — [Intended sequence, intermediate copies if any and checks before saving.]
Assumptions — [Acceptable choices or defaults. Ask all material missing questions together.]
Expected output — [New relative filename, format and any required copies.]
Acceptance and evidence — [What must be true, how to verify it, and what the final report should contain.]
First present one concise plan and the output path. Ask me to approve or amend it and wait before making any changes. Once approved, proceed without asking at each step. Reconfirm only material scope changes.
```

## Create example

```text
Goal — Create an editable four-page field notebook called meadow for a school nature walk.
Authorized inputs — Start from scratch. Use only the words below. No files or photos are needed.
Targets — Give each page one heading. Use Birds on page 1, Trees on page 2, Insects on page 3 and Weather on page 4.
Constraints and units — Use portrait A4 paper with 80 pt margins on all four sides of every sheet. Start each heading at the top left of the writing area in 28 pt bold Helvetica. Automatically number the sheets 1 through 4. Center each number horizontally in the bottom margin in regular 11 pt Helvetica. Print just the digit.
Preserve — Keep the heading spellings and page order. Leave the rest of each sheet empty for handwriting.
Ordered steps — Prepare the sheets, add the headings and page numbers, check each sheet, then save and check the finished copy.
Assumptions — Use black text on white paper. Ask any essential missing questions together.
Expected output — A new PDF named meadow.pdf.
Acceptance and evidence — Confirm each sheet's stored margins, heading, digit and alignment. Check the saved PDF for four pages with the correct heading and digit pairs. Include the output path and revision. Distinguish stored settings from visual checks.
First show one concise plan and the output path. Ask me to approve or amend it and wait before making any changes. After approval proceed without per-step prompts. Reconfirm only material scope changes.
```

## Edit example

```text
Goal — Update the editable meadow notebook for a rainy-day lesson.
Authorized inputs — Use the existing meadow draft and the earlier meadow.pdf for comparison. No additional files or assets.
Targets — Change only the Weather heading on page 4 to Cloud cover.
Constraints and units — Keep it left-aligned at the same position, in 28 pt bold Helvetica. Preserve the 80 pt margins.
Preserve — Keep meadow.pdf, pages 1 to 3, the order, all four centered page numbers and the original heading's identity.
Ordered steps — Identify the existing heading, rename it in place, verify the other sheets, then save a separate PDF and check it.
Assumptions — If the target is ambiguous or missing, ask all material questions together.
Expected output — A new PDF named meadow-rain.pdf.
Acceptance and evidence — Report the changed heading's identity and revision. Confirm the prior file is intact, the new copy has four pages, and page 4 contains Cloud cover exactly once with digit 4. Flag any comparison you could not make.
First present one concise plan and the output path. Ask me to approve or amend it and wait before making any changes. After approval proceed without per-step prompts. Reconfirm only material scope changes.
```

## Separate reply after review

If the plan matches your request, send “I approve the proposed plan and output. Please proceed.” To change it, describe the amendment and review the revised plan first.
