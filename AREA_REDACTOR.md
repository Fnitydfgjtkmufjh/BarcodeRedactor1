# Area Redactor – user guide

Black out the areas **you** mark – once – on every page of every file. Fast, offline, permanent.

1. Double-click **AreaRedactor.exe**.
2. **Add Files** / **Add Folder** (or drag them in): PDF, JPG, PNG, TIFF.
3. Choose **New boxes apply to**:
   * **All pages of all files** (red) – same position everywhere, e.g. a barcode or patient-details block
     on a standard form;
   * **All pages of this file** (blue);
   * **This page only** (purple).
4. **Drag on the page** to draw a box. Draw as many as you need. Use **Move / resize** to adjust
   (drag a box to move it, drag an edge to resize, **Delete** removes the selected box).
   Flip through pages/files to check the boxes sit in the right place.
5. **Save Redacted Files** → `name_redacted.pdf` in the folder you chose. Originals are never changed.

## Why it is fast

* Scanned pages are edited **in place**: only the pixels inside your boxes are changed in the scan
  image – no re-rendering, no quality loss, same file size. Typical speed: 30–50 ms per page
  (a 200-page scanned PDF in about 6–10 seconds). Several files are saved in parallel.
* Pages without a box are copied untouched.

## Why it is permanent

* The original scan pixels under the box are overwritten (not just covered).
* A hidden OCR text layer (searchable scans) is removed from redacted pages.
* If a page has real text or drawings under a box (e.g. a digitally created PDF), that page alone is
  converted to an image with the box burned in, so nothing underneath can be copied or recovered.
* Comments/links over a box are removed; optionally the document info (author, title…) is removed.

## Tips

* Boxes are stored as a position on the page (percent of width/height), so “All files” works best
  when the files share the same layout. Check a few files before saving.
* Command line: `AreaRedactor.exe --cli <files or folders> --box 0.68,0.07,0.27,0.09 --out <folder>`
  (x, y, width, height as fractions of the page from the top-left; repeat `--box` for more boxes).
