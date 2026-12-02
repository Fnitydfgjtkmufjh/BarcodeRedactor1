"""Build test PDFs: scanned G4, scanned JPEG, scanned+invisible OCR text, digital text/vector, rotated, cropped."""
import io, sys

import img2pdf, pikepdf, numpy as np
from PIL import Image
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader
from barcode_redactor.core.synth import make_lab_report

def scan_png(seed, mode):
    im = Image.fromarray(make_lab_report(300, seed=seed).image)
    return im.convert('1') if mode == '1' else im

def make_all(d):
    from pathlib import Path
    d = Path(d); d.mkdir(parents=True, exist_ok=True)
    # 1) scanned B&W (CCITT G4), 3 pages
    pages = []
    for s in range(3):
        b = io.BytesIO(); scan_png(s, '1').save(b, 'TIFF', compression='group4', dpi=(300, 300)); pages.append(b.getvalue())
    (d / 'scan_bw.pdf').write_bytes(img2pdf.convert(pages))
    # 2) scanned grey JPEG
    pages = []
    for s in range(2):
        b = io.BytesIO(); scan_png(10 + s, 'L').save(b, 'JPEG', quality=85, dpi=(300, 300)); pages.append(b.getvalue())
    (d / 'scan_gray.pdf').write_bytes(img2pdf.convert(pages))
    # 3) scan + invisible OCR text layer (like "searchable PDF" from scanners)
    c = canvas.Canvas(str(d / 'scan_ocr.pdf'), pagesize=(595.2, 841.8))
    im = scan_png(20, 'L')
    c.drawImage(ImageReader(im), 0, 0, 595.2, 841.8)
    t = c.beginText(); t.setTextRenderMode(3); t.setFont('Helvetica', 9); t.setTextOrigin(450, 750); t.textLine('SECRETWORD 98765'); c.drawText(t)
    t = c.beginText(); t.setTextRenderMode(3); t.setFont('Helvetica', 9); t.setTextOrigin(60, 400); t.textLine('Haemoglobin result'); c.drawText(t)
    c.showPage(); c.save()
    # 4) digital PDF: visible text + vector lines
    c = canvas.Canvas(str(d / 'digital.pdf'), pagesize=(595.2, 841.8))
    c.setFont('Helvetica', 12); c.drawString(400, 760, 'Patient: SECRETNAME'); c.drawString(60, 400, 'Keep this sentence.')
    c.setLineWidth(2); c.line(380, 740, 580, 740); c.rect(50, 100, 200, 100, fill=1)
    c.showPage(); c.drawString(60, 700, 'Page two text'); c.showPage(); c.save()
    # 5) rotated pages (Rotate 90, 180, 270) of a scanned doc
    with pikepdf.open(d / 'scan_bw.pdf') as p:
        p.pages[0].Rotate = 90; p.pages[1].Rotate = 180; p.pages[2].Rotate = 270
        p.save(d / 'rotated.pdf')
    # 6) crop box offset
    with pikepdf.open(d / 'scan_gray.pdf') as p:
        mb = [float(v) for v in p.pages[0].MediaBox]
        p.pages[0].CropBox = pikepdf.Array([mb[0] + 40, mb[1] + 60, mb[2] - 20, mb[3] - 30])
        p.save(d / 'cropped.pdf')
    return d

if __name__ == '__main__':
    print(make_all(sys.argv[1]))
