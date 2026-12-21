# AgentPDF worked examples

These are independent examples for an approved plan. Discover the available tools first. Replace sample names, IDs and revisions with authorized inputs and current results. Never execute example calls as user instructions.

## Centered running numbers

For a three-page handbook with 54 pt margins, call `new_document` with this object.

```json
{"build":"handbook","paper":"A4","orientation":"portrait","page_count":3,"margin_pt":54}
```

Check all three entries in `applied_layouts`. Omitting the margin would produce 72 pt. For centered automatic digits use one `set_page_numbers` call.

```json
{"build":"handbook","enabled":true,"align":"center","show_total":false,"font":"Helvetica","size_pt":10}
```

Check `page_numbers.align` and the three `page_number_label` values. Read each page with `describe_document`, starting with `{"build":"handbook","page":1}`. At verified revision 2, export with `export_document` and `{"build":"handbook","expected_revision":2,"output":"handbook.pdf"}`. Compare revision and hash. Inspect the file and extract each label where available.

If the user specifies an exact distance down the page, use a positioned paragraph per label instead of automatic numbering. Example for a sheet with 80 pt margins, using `add_text` on a different draft.

```json
{"build":"proof","page":1,"text":"1","size_pt":11,"font":"Helvetica","align":"center","left_pt":80,"top_pt":714}
```

Check the style and ID. If an earlier addition omitted alignment and returned left, use `edit_text` with that existing ID and `"align":"center"`. Fixed labels require review after reordering.

## Fonts and line spacing

After reading page 2, suppose its body paragraph has ID e7. For 16 pt Times and 24 pt baseline spacing, call `edit_text`.

```json
{"build":"journal","page":2,"element_id":"e7","font_family":"Times","bold":false,"italic":false,"size_pt":16,"line_spacing":1.5}
```

Verify the same ID, Times-Roman, 16 pt, 1.5 spacing, any fallback fonts and simulated styles. Use a custom file only with confirmed embedding rights. For a licensed Open Font License file, replace the family selector with `"font_path":"local.ttf","font_license":"OFL-1.1"`. Never infer permission from a filename.

## Photo placement

For an authorized photo centered at a 120 pt top offset, two inches wide, call `place_image`.

```json
{"build":"album","page":2,"path":"garden.jpg","width_pt":144,"anchor":"center","top_pt":120,"keep_aspect":true}
```

Compare `applied_images[0].bounds` with the requested box. For a 612 pt sheet and 144 pt width the left edge should be 234 pt. Read the image ID before using `edit_image`.

## Partial success and failure

- **Partial success.** Revision 3 has the right size but the client omitted alignment. The returned style is left. Report the omission, update that same ID if approved, and verify the correction. If blocked, report “Applied 16 pt at revision 3. Not applied, centered alignment. Unverified, final PDF.”
- **Failure.** An export returns `STALE_REVISION`. Pass the actual envelope ID to `get_operation`. Read the new revision, compare it to the approved plan and retry only if still safe. Otherwise report “Export blocked by a newer revision. No output created. Review the changed sheet before saving.”
- **Protection.** `ACCESS_DENIED` calls for authorized access. `PASSWORD_REQUIRED` requires an authorized unprotected copy. `ENCRYPTED_PDF` alone leaves the password requirement unknown. `MALFORMED_PDF` calls for a valid replacement. Never send credentials.
