# V2 acceptance roadmap

1. **Reduce measured MCP overhead.** Record tool calls and repeated input per
   operation. Prototype one ordered, atomic draft-edit batch with strict
   per-operation validation, expected revision checks and a compact receipt.
   Accept only if failed batches leave no partial draft, exported PDFs match
   independently checked controls, and repeated same-model tests show the
   measured trade-off. Keep the single-edit API.
2. **Scans and flattened PDFs.** Start with opt-in, offline OCR as a read-only
   diagnostic. Use licensed synthetic English and Telugu scan fixtures, one
   rotated page and one blank negative control. Require page/source hashes,
   bounded runtime, confidence and bounding boxes, and an unchanged original.
   Never represent OCR text as original editable text; keep raster content
   unchanged until the user chooses a separate export.
3. **Complex editing.** Add one supported object class at a time. Start with
   mixed text runs using bundled licensed fonts. Require selectable expected
   text, unchanged untouched pages and resources, stable IDs, deterministic
   error behavior, and a revision-safe working-copy export. Keep forms,
   tagged pages, nested forms and ambiguous objects unsupported until their
   own fixtures pass.
4. **Signatures.** Define a separate workflow and threat model before any
   implementation. Use established libraries and a test PKI, protect key
   material, require explicit intent to sign, preserve existing signed
   originals, and distinguish signature presence from successful validation.

These are planned acceptance gates, not shipped capabilities.
