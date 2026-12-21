"""Build offline PDF inputs from the two bundled sample images only."""

from io import BytesIO
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / ".tools/android/kit/qa"


def prepare():
    DEST.mkdir(parents=True, exist_ok=True)
    target = DEST / "test-book.pdf"
    book = canvas.Canvas(str(target), invariant=True, pageCompression=1)
    book.setTitle("ccbuffet offline PDF test")
    for name, width, height in [("01.png", 425, 185), ("02.png", 450, 525)]:
        book.setPageSize((width, height))
        book.drawImage(str(ROOT / "android/app/src/debug/assets/sample" / name), 0, 0, width, height)
        book.showPage()
    book.save()
    reader = PdfReader(target)
    assert len(reader.pages) == 2
    locked = PdfWriter()
    locked.append(reader)
    locked.encrypt("ccbuffet-offline-fixture")
    locked.write(DEST / "test-password.pdf")
    assert PdfReader(DEST / "test-password.pdf").is_encrypted
    stream = BytesIO()
    sample = canvas.Canvas(stream, invariant=True, pageCompression=0)
    for i in range(6):
        w, h = 220 + 25 * i, 185 + 13 * i
        sample.setPageSize((w, h))
        sample.setFillColorRGB(0.9, 0.95, 0.96)
        sample.rect(0, 0, w, h, fill=1, stroke=0)
        sample.setFillColorRGB(0.1, 0.2, 0.24)
        sample.setFont("Helvetica", 17)
        sample.drawString(22, h - 48, f"Original page {i + 1}")
        sample.line(22, h - 56, w - 22, h - 56)
        sample.showPage()
    sample.save()
    selected = PdfWriter()
    selected.append(PdfReader(stream))
    for n, angle in ((0, 90), (2, 270), (4, 180)):
        selected.pages[n].rotate(angle)
    mixed = DEST / "test-range.pdf"
    selected.write(mixed)
    example = PdfReader(mixed)
    assert [p.rotation for p in example.pages] == [90, 0, 270, 0, 180, 0]
    assert all(p.extract_text().strip() == f"Original page {n + 1}" for n, p in enumerate(example.pages))
    print("Synthetic portrait, landscape, encrypted and rotated text-layer PDF fixtures ready.")


if __name__ == "__main__":
    prepare()
