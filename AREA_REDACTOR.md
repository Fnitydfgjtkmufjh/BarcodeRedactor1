# Area Redactor – user guide

Black out the areas **you** mark – once – on every page of every file. Fast, offline, permanent.

1. Double-click **AreaRedactor.exe**.
2. **Add Files** / **Add Folder** (or drag them in): PDF, JPG, PNG, TIFF.
3. **Drag on the page** to draw a box. The new box stays selected.
4. Pick **Box applies to** – it changes the selected box (and is used for the next boxes you draw).
   These choices work for the **whole batch**, so you set them once, not per file:
   * **Every page – all files** (red)
   * **Page N only – all files** (orange) – e.g. page 1 of every file
   * **Last page only – all files** (teal) – e.g. the signature page, whatever the page count
   * **Page N of this file only** (purple) – an exception for one file
   Each box shows a small label saying where it applies. To change a box later, click
   **Move / resize**, click the box, and choose a new **Box applies to**. Drag a box to move it,
   drag an edge to resize, **Delete** removes it. Flip through pages/files to check.
5. **Save Redacted Files** → `name_redacted.pdf` in the folder you chose. Originals are never changed.

## Jump to a page

Type a page number in the **Page [ n ] of N** box and press **Enter** (or press **Ctrl+G**).
Page Up / Page Down also move between pages.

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
