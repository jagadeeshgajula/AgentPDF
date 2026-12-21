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

## Exact licensed face

Place the OFL example IBM Plex Mono Regular and its notice under the authorized workspace's `fonts/` directory. Send this read-only request to `list_fonts`.

```json
{"source":"workspace","family":"IBM Plex Mono","text":"Harbor at dawn"}
```

For installed faces change `source` to `system`. Check `style`, `embedding`, `name_collision` and `missing_codepoints`. For this specific drop-in, verify the returned ID matches the following before using `add_text` on the approved draft.

```json
{"build":"journal","page":1,"text":"Harbor at dawn","font_id":"workspace-6a3412f058c7d8dfd9170c41e85ade48e5156ecb89356110ca57a0a27734af46","font_license":"OFL-1.1","size_pt":14}
```

Read the actual face, ID and saved asset digest. If a glyph or style is unavailable, confirm a different face. Omit the selector on later edits to retain the stored font.

## Photo placement

For an authorized photo centered at a 120 pt top offset, two inches wide, call `place_image`.

```json
{"build":"album","page":2,"path":"garden.jpg","width_pt":144,"anchor":"center","top_pt":120,"keep_aspect":true}
```

Compare `applied_images[0].bounds` with the requested box. For a 612 pt sheet and 144 pt width the left edge should be 234 pt. Read the image ID before using `edit_image`.

For a workspace raster, `import_image` with `{"path":"dusk.bmp","output":"dusk.png"}` makes a normalized offline copy. For a direct HTTPS link, only after the user supplies that exact link and approves the download, use the enabled `import_image_url` tool. Replace the example domain and path with the authorized URL.

```json
{"url":"https://images.example.org/garden.jpg","allow_remote":true,"output":"garden.png"}
```

Check format, dimensions and hash and place the saved PNG. A redirect requires a direct link from the user.

## Supplied PDF

Call `inspect_elements` with `{"path":"source.pdf","page":1}`. For each target, confirm the page geometry, supported operations, identity and editable flag. Check blockers before proposing the new working copy. With approval, call `open_working_copy` with `build` set to `harbor`, `path` set to `source.pdf`, the returned `source_sha256` and `approved` set to true. Check that the first snapshot hash matches the source.

If `describe_document` identifies the title as `p1-e2` on revision 1, a single `edit_pdf_element` call can replace and restyle it.

```json
{"build":"harbor","page":1,"expected_revision":1,"change":{"op":"update_text","element_id":"p1-e2","text":"Harbor at dusk","font":"Times-Bold","color":"#382859"}}
```

Compare `applied_element` and both previews. For a rectangle use `update_rectangle` with a fill `color`, for a stroke use `update_line` with `stroke_color`, and for an image use `update_image` with the normalized local `path`. Each call needs its own current revision and target ID. Use `add_text`, `add_rectangle`, `add_line` or `add_image` with explicit positions only on a page that accepts additions. A `remove` change deletes a paint operation and offers no secure redaction.

Read the final sheets, then call `export_document` with the verified revision and fresh output `harbor-edited.pdf`. Check the new file's digest, page count, `inspect_elements` results and `extract` text against the plan, including content that should be preserved.

## Partial success and failure

- **Partial success.** Revision 3 has the right size but the client omitted alignment. The returned style is left. Report the omission, update that same ID if approved, and verify the correction. If blocked, report “Applied 16 pt at revision 3. Not applied, centered alignment. Unverified, final PDF.”
- **Failure.** An export returns `STALE_REVISION`. Pass the actual envelope ID to `get_operation`. Read the new revision, compare it to the approved plan and retry only if still safe. Otherwise report “Export blocked by a newer revision. No output created. Review the changed sheet before saving.”
- **Protection.** `ACCESS_DENIED` calls for authorized access. `PASSWORD_REQUIRED` requires an authorized unprotected copy. `ENCRYPTED_PDF` alone leaves the password requirement unknown. `MALFORMED_PDF` calls for a valid replacement. Never send credentials.
