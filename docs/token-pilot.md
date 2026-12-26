# Measured token pilot

December 26, 2026. Windows, AgentPDF 0.7.1 at d01e05c, Codex CLI
0.174.0-alpha.17 configured explicitly with gpt-6.3-astra. Two fresh sessions
received the same one-page synthetic certificate specification. The backend
reported the following usage in its turn.completed events.

| Workflow | Input (including cached) | Cached input (subset) | Output | Input + output | MCP calls |
| --- | ---: | ---: | ---: | ---: | ---: |
| Direct ReportLab script | 20,812 | 12,160 | 395 | 21,207 | 0 |
| AgentPDF MCP draft, export and readback | 203,435 | 182,167 | 932 | 204,367 | 30 |

The direct session returned a compact script; the operator reviewed and ran it
outside the model session, then independently checked both PDFs. The MCP
session assembled the draft with multiple calls and verified the export with
MCP. The outputs passed the same checks for exact selectable text, one A4
landscape page, font resources and sizes, line positions, background, colored
double border, line geometry and no embedded raster images. The direct script
stroked rectangles; the MCP output used filled vector strips. Visual output
is not byte-identical, and only the MCP workflow produced a revisioned draft.

This one pair does not establish typical usage or billing. Aggregate input
can count context repeatedly across tool rounds. Cached input is included
in input, not added twice. Model-reported input less cached input was 8,652
and 21,268 respectively; those differences are not currency charges. The
reported token total was about 9.6 times higher for MCP in this trial.
Do not claim a savings percentage or a billing amount. No private reference
PDF, prompt or raw account log was published.

## Shared specification
One editable A4 landscape PDF, called certificate.pdf. Off-white background #FAF8F3, double rectangular border (outer deep green #174738 at 48 pt inset, inner muted gold #AD8745 at 54 pt inset). Place these exact selectable lines horizontally centered; y positions are baseline distances from top, each within 5 pt:
EXAMPLE TRAINING LAB (Helvetica-Bold 9 pt, y=72)
Certificate of Completion (Times-Bold 32 pt, y=114)
This certificate is awarded to (Times-Italic 12 pt, y=150)
Taylor Morgan (Times-Bold 29 pt, y=265)
for completing the document automation workshop. (Times-Roman 12 pt, y=325)
December 10, 2026 (Helvetica 9 pt, y=460)
DEMO-0042 (Helvetica 9 pt, y=482)
Include a centered 242 pt muted-gold rule at y=305. Text is deep green #174738. No other content or raster images. A local validator will separately check the output.

## Next comparison

Repeat the same task in fresh sessions, alternating run order and holding
model, settings and source revision fixed. Report all attempts and failed
validation separately. Compare a batched AgentPDF workflow to both the
unbatched workflow and an explicitly matched direct baseline before making
claims about overhead. Keep approval, editable-draft delivery and readback
requirements explicit; include any extra model calls in the total.

## Second workload: user-provided certificate specification (aggregate only)

The same Codex model and the same shared text specification were used for
another fresh pair, with the source PDF kept on the local machine. Both
outputs passed the local checks for one landscape A4 page, selectable
reference wording, selected line widths and placements, required rules and
borders, background color and absence of raster images. The two PDFs used
different shades for colors that the specification described qualitatively.

| Workflow | Input (including cached) | Cached input (subset) | Output | Input + output | MCP calls |
| --- | ---: | ---: | ---: | ---: | ---: |
| Direct ReportLab script | 21,309 | 12,160 | 874 | 22,183 | 0 |
| AgentPDF MCP draft, export and readback | 472,807 | 455,118 | 2,586 | 475,393 | 54 |

The aggregate was about 21.4 times higher for the MCP arm of this workload.
The difference in uncached input was smaller: 9,149 versus 17,689. These
are separate workloads, not repeats of the same one, and the result does
not establish average token usage or billing. The private specification,
reference PDF, generated PDFs and raw logs are not included.
