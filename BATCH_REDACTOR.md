# Batch Redactor – user guide

Batch Redactor hides **what you decide**, using saved **profiles**: one profile per kind of batch
(consent forms, lab reports, discharge summaries …). Pick a profile, add the batch of PDFs/scans,
check the preview, save. Everything runs on your computer – including text recognition (OCR).

## Quick start

1. Double-click **BatchRedactor.exe**.
2. Choose a profile on the right (two examples are included – see below), or create your own.
3. **Select Files / Select Folder** (or drag them in) → **Redact Batch**.
4. Check the pages: left = original with boxes, right = exactly what will be saved.
   *Next to review* jumps to pages that need a human look. You can draw, move, resize or delete boxes.
5. **Save Redacted Files** → `name_redacted.pdf` + a CSV report (which rules matched on each page,
   which pages need review). Originals are never changed.

## Profiles and rules

Manage profiles with **Manage ▾** (new, duplicate, rename, import/export to share with colleagues).
A profile is a list of rules; tick a rule to switch it on/off, double-click to edit.

| Rule | What it hides | Example settings |
|---|---|---|
| **Text after a label** | Whatever is written after/below a printed label – typed **or handwritten**. Finds the label anywhere on the page, so different layouts work. | Labels: `Patient Name`, `UHID`, `Mobile`, `Address`. *Skip labels with*: `Investigator`, `PI` (so “Name of Investigator” is not touched). |
| **Specific words / names** | Every occurrence of a word or name. | `Shree Hospital`, `Dr. Mehta` |
| **Number & text patterns** | Phone numbers, Aadhaar-style numbers, PAN, e-mails, dates, 6+ digit IDs, or your own pattern. | Phone + Aadhaar + ID numbers |
| **Patient signature / initials** | Signature or initials ink beside, above or below labels such as “Signature of Participant”, “Participant’s initials”, “Thumb impression”. Ink belonging to a label containing a **never redact** word (Investigator, PI, Doctor, Witness …) is always left visible. | Default lists are filled in for you. |
| **Barcodes & QR codes** | Same engine as Barcode Redactor. | – |
| **Logo / stamp** | A logo or stamp wherever it appears. Pick it once on a page (or load a picture). | Similarity 0.72 (lower = finds fainter copies, may hit look-alikes) |
| **Fixed area** | The same area of every page – only for identical layouts. | First page only |

### Example profiles

* **Example – Clinical trial participant identifiers**: participant name, address/contact, UHID/MRN/
  Aadhaar, participant signatures & initials (investigator/PI/witness signatures kept), phone/Aadhaar/
  e-mail/ID numbers, barcodes.
* **Example – Lab report patient details**: patient details block, barcodes, phone numbers.

Duplicate an example and adjust it rather than editing it directly. Profiles are stored as files in
`%APPDATA%\BatchRedactor\profiles` (Manage ▾ → Open profiles folder) and can be copied to other PCs.

### Different batches, different things

Make one profile per batch type – e.g. “ICF – participant only”, “Lab reports – name + barcode”,
“Discharge summary – name, address, logo”. Select the profile before running each batch.

## Speed

* Pages are read in parallel – one text-recognition process per CPU core – so a 4–8-core PC
  processes several pages at once.
* Saving edits scanned pages in place: only the pixels inside the boxes are rewritten (about
  30–50 ms per page); pages without boxes are copied untouched, so quality and size stay the same.
* Tip: untick rules you don't need for a batch (e.g. *Barcodes & QR codes*) – each rule costs time.

## Jump to a page

Type a page number in the **Page [ n ] of N** box above the preview and press **Enter**
(or press **Ctrl+G**). Page Up / Page Down also move between pages.

## Review safety

A page is flagged **Review required** when: OCR quality is poor, a label was matched only
approximately, a signature label was found but no signature ink, a logo match is weak, or – per
document – nothing matched at all. Flagged pages are listed in the CSV report. Tick *Page reviewed*
after checking.

## Tips for reliable results

* Scan at **300 dpi**; black-and-white or greyscale both work.
* Add the label **as printed** on your forms (spelling variations are tolerated).
* For forms in Hindi, Gujarati or Marathi tick the language under *Document language* (slower).
* Test a new profile on a few documents in review mode before running a large batch.

## Command line (automation)

```
BatchRedactor.exe --cli <files or folders> --profile "Profile name or file.json" --out <folder>
BatchRedactor.exe --self-test --out result.txt
```
