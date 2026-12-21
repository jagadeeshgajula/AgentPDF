# AgentPDF third-party inventory

This source distribution references dependencies installed separately. Retain upstream copyright and license files from the installed distributions when redistributing a runtime. PDFium in particular carries licenses for its own dependencies. Embedded user assets and third-party fonts have independent terms.

## Direct dependencies and development pins

|Project and version|License (SPDX where available)|Purpose and boundary|
|---|---|---|
|[MCP Python SDK 2.4.0](https://github.com/modelcontextprotocol/python-sdk)|MIT|Typed local stdio discovery and calls. The host chooses which client to run.|
|[Pydantic 2.14.4](https://github.com/pydantic/pydantic)|MIT|Strict data models and JSON schemas. Application code also checks semantic bounds.|
|[pypdf 7.4.2](https://github.com/py-pdf/pypdf)|BSD-3-Clause|Page copies, extraction and inspection. Low-level text data can lack reading order and complete font mappings.|
|[ReportLab 5.1.3](https://pypi.org/project/reportlab/5.1.3/)|BSD-3-Clause (wheel LICENSE)|Canvas and text metrics. Standard faces depend on PDF viewer substitution.|
|[Pillow 13.0.0](https://github.com/python-pillow/Pillow)|MIT-CMU|Bounded PNG, JPEG, GIF, WebP and BMP decoding and PNG normalization. Preserve the distribution's codec notices in any binary redistribution.|
|[pypdfium2 5.15.2](https://github.com/pypdfium2-team/pypdfium2)|Apache-2.0, BSD-3-Clause and dependency licenses|Raster preview, page object geometry and text inspection. The observed Linux wheel carries PDFium 159.0.8149.0 and the LICENSES and BUILD_LICENSES trees. Native calls require serialization.|
|[fontTools 4.69.1](https://github.com/fonttools/fonttools/tree/4.69.1)|MIT|Build positioned TrueType compound glyphs from shaped clusters after subsetting. Font data stays local.|
|[uharfbuzz 0.55.0](https://github.com/harfbuzz/uharfbuzz/tree/v0.55.0) and [HarfBuzz 14.2.1](https://github.com/harfbuzz/harfbuzz/blob/14.2.1/COPYING)|Apache-2.0 bindings, Old MIT engine with component notices|The Linux binding wheel reports HarfBuzz 14.2.1. Shape Telugu and subset outlines per document. Preserve both upstream notices when redistributing binaries.|
|[setuptools 84.2.1](https://github.com/pypa/setuptools), [pytest 9.2.0](https://github.com/pytest-dev/pytest), [Ruff 0.17.8](https://github.com/astral-sh/ruff)|MIT each|Build, tests and style checks.|

## Benchmark and design research only

|Source and pin|Terms observed|Tradeoff and independently implemented idea|
|---|---|---|
|[Adobe Acrobat](https://www.adobe.com/in/acrobat/pricing/compare-versions.html), desktop help reviewed 2026-12-20|Proprietary documentation|Behavioral comparison only. Adobe code, assets, logos and fonts are excluded.|
|[Stirling PDF, 8c73086](https://github.com/Stirling-Tools/Stirling-PDF/tree/8c73086b0cc0a7e5ea3ffde02d986fc68a173893)|MIT top level, separate terms in other areas|A catalog of file operations is easy to discover. AgentPDF has two small local adapters and one core. The top-level license does not apply uniformly.|
|[storytold/pdfcraft, 7aefb13](https://github.com/storytold/pdfcraft/tree/7aefb13c09b26ffbd174addfb11ffdc97deb18d3)|MIT OR Apache-2.0, separate branding restrictions|Local processing and a reusable engine are useful for privacy. Branding and logos are excluded.|
|[PDFCraftTool/pdfcraft, dd72396](https://github.com/PDFCraftTool/pdfcraft/tree/dd72396848ee44cddf8a358635c61d8b5b13f09f)|AGPL-3.0 (see upstream for exact terms)|Browser-oriented workflows informed the list of visual checks. AgentPDF performs all writes through Python and exposes a read-only viewer.|
|[Go image, eae7e8f](https://github.com/golang/image/tree/eae7e8f60254a10df19f06d97f8ea61e95408f32)|BSD-3-Clause, see individual asset terms|Font availability and portability research. No implicit permission to redistribute fonts.|

## Test typeface

IBM Plex Mono Regular, Copyright © 2017 IBM Corp. with Reserved Font Name “Plex”, SIL Open Font License 1.1 (OFL-1.1). The reviewed static TrueType file has SHA-256 `6a3412f058c7d8dfd9170c41e85ade48e5156ecb89356110ca57a0a27734af46` and OS/2 fsType 0. The license permits embedding. Keep the copyright and full license with any redistributed font file. The accompanying OFL.txt has SHA-256 `7e6b2818edbd8f6a01ae80641cc8f16a51080d08fb4e532be3a0b6f74adb07da`. [Font and notice, google/fonts ba5b6e5](https://github.com/google/fonts/tree/ba5b6e57f9ba58c967fbe54dafb5eaa12fcc77c9/ofl/ibmplexmono) · [SIL OFL FAQ](https://openfontlicense.org/ofl-faq/)

## Licensed typefaces

Noto Sans Telugu, Copyright 2022 The Noto Project Authors. The runtime wheel and source archive include the unmodified variable TrueType source and full SIL Open Font License 1.1 in `src/agentpdf/fonts/`. The file is renamed to NotoSansTelugu.ttf for portable lookup. SHA-256 for the font is `e618af7bf999df192ed4f388eba2e563f2b5015034e9cbb317b5bd793bd7334d` and the notice is `481c72a8f1b4f645a7e6b10326be41b2da2c15cb470ff48a07fab773eed00102`. The upstream source revision is af5b949ed1906ead47608577d092fb013d3145d3. The renderer pins the width axis to its default and selects weight 400 or 700 per PDF subset. [Google Fonts source and notice, ba5b6e5](https://github.com/google/fonts/tree/ba5b6e57f9ba58c967fbe54dafb5eaa12fcc77c9/ofl/notosanstelugu) · [Noto Telugu](https://github.com/notofonts/telugu)

The IBM Plex Mono test fixture and its complete license are in `acceptance/references/`. The bilingual and catalog tests use this licensed fixture. A custom file's license declaration is stored with its revision. OpenType OS/2 flags are technical constraints. The user must also hold rights to copy the file into private revision history, subset it and embed the result. [OpenType embedding rights](https://learn.microsoft.com/en-us/typography/opentype/spec/os2#fstype)
