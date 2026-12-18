from io import BytesIO

import pytest
from openpyxl import Workbook
from pypdf import PdfWriter

from app.services.canvass_import import (
    CanvassImportError,
    parse_canvass_file,
)


def _pdf_with_material_table():
    text_stream = (
        b"BT /F1 12 Tf 50 700 Td "
        b"(Material  Specification  Quantity  Unit) Tj "
        b"0 -20 Td (Portland Cement  Type 1 40 kg  5  bag) Tj ET"
    )
    stream_object = (
        b"<< /Length "
        + str(len(text_stream)).encode()
        + b" >>\nstream\n"
        + text_stream
        + b"\nendstream"
    )
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        stream_object,
    ]
    parts = [b"%PDF-1.4\n"]
    offsets = [0]
    for object_id, body in enumerate(objects, start=1):
        offsets.append(sum(len(part) for part in parts))
        parts.extend(
            [
                f"{object_id} 0 obj\n".encode(),
                body,
                b"\nendobj\n",
            ]
        )
    xref_offset = sum(len(part) for part in parts)
    parts.append(f"xref\n0 {len(objects) + 1}\n".encode())
    parts.append(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        parts.append(f"{offset:010d} 00000 n \n".encode())
    parts.extend(
        [
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n".encode(),
            f"startxref\n{xref_offset}\n%%EOF".encode(),
        ]
    )
    return b"".join(parts)


def test_parse_xlsx_material_rows():
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Material", "Brand", "Specification", "Quantity", "Unit"])
    sheet.append(["Portland Cement", "Eagle", "Type 1, 40 kg", 5, "bag"])
    file_data = BytesIO()
    workbook.save(file_data)

    assert parse_canvass_file("materials.xlsx", file_data.getvalue()) == [
        {
            "name": "Portland Cement",
            "brand": "Eagle",
            "specification": "Type 1, 40 kg",
            "quantity": "5",
            "unit": "bag",
        }
    ]


def test_parse_common_alternative_spreadsheet_headers():
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["No.", "Item Description", "Qty", "UOM"])
    sheet.append([1, "Mortar mix", 2, "bag"])
    file_data = BytesIO()
    workbook.save(file_data)

    assert parse_canvass_file("materials.xlsx", file_data.getvalue()) == [
        {
            "name": "Mortar mix",
            "brand": "",
            "specification": "",
            "quantity": "2",
            "unit": "bag",
        }
    ]


def test_parse_text_pdf_material_rows():
    rows = parse_canvass_file("materials.pdf", _pdf_with_material_table())

    assert rows == [
        {
            "name": "Portland Cement",
            "brand": "",
            "specification": "Type 1 40 kg",
            "quantity": "5",
            "unit": "bag",
        }
    ]


def test_scanned_pdf_requires_selectable_text():
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    file_data = BytesIO()
    writer.write(file_data)

    with pytest.raises(CanvassImportError, match="no selectable text"):
        parse_canvass_file("scan.pdf", file_data.getvalue())


def test_reject_unsupported_and_oversized_import_files():
    with pytest.raises(
        CanvassImportError, match="\\.xlsx, \\.xls, or text-based \\.pdf"
    ):
        parse_canvass_file("materials.csv", b"material")
    with pytest.raises(CanvassImportError, match="5 MB or smaller"):
        parse_canvass_file(
            "materials.xlsx",
            b"x" * (5 * 1024 * 1024 + 1),
        )


def test_reject_invalid_and_oversized_spreadsheets():
    with pytest.raises(CanvassImportError, match="couldn't read this Excel workbook"):
        parse_canvass_file("invalid.xlsx", b"not an Excel workbook")

    workbook = Workbook()
    workbook.active["U1"] = "outside allowed columns"
    file_data = BytesIO()
    workbook.save(file_data)
    with pytest.raises(CanvassImportError, match="20 columns"):
        parse_canvass_file("too-wide.xlsx", file_data.getvalue())


def test_pdf_page_count_is_limited():
    writer = PdfWriter()
    for _ in range(11):
        writer.add_blank_page(width=612, height=792)
    file_data = BytesIO()
    writer.write(file_data)

    with pytest.raises(CanvassImportError, match="no more than 10 pages"):
        parse_canvass_file("many-pages.pdf", file_data.getvalue())
