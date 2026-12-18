import re
from io import BytesIO
from pathlib import PurePath
from zipfile import BadZipFile, ZipFile

import xlrd
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from pypdf import PdfReader
from pypdf.errors import PdfReadError

MAX_IMPORT_FILE_BYTES = 5 * 1024 * 1024
MAX_IMPORT_ROWS = 30
MAX_SPREADSHEET_SOURCE_ROWS = 100
MAX_SPREADSHEET_COLUMNS = 20
MAX_XLSX_ENTRIES = 200
MAX_XLSX_EXPANDED_BYTES = 20 * 1024 * 1024
MAX_PDF_PAGES = 10


class CanvassImportError(ValueError):
    pass


def parse_canvass_file(filename, content):
    extension = PurePath(filename or "").suffix.casefold()
    if extension not in {".xlsx", ".xls", ".pdf"}:
        raise CanvassImportError("Choose an .xlsx, .xls, or text-based .pdf file.")
    if not content:
        raise CanvassImportError("The selected file is empty.")
    if len(content) > MAX_IMPORT_FILE_BYTES:
        raise CanvassImportError("The import file must be 5 MB or smaller.")

    if extension == ".xlsx":
        source_rows = _read_xlsx(content)
    elif extension == ".xls":
        source_rows = _read_xls(content)
    else:
        source_rows = _read_pdf(content)

    rows = _map_material_rows(source_rows)
    if not rows:
        raise CanvassImportError(
            "No material rows were found. Include material and quantity columns."
        )
    if len(rows) > MAX_IMPORT_ROWS:
        raise CanvassImportError(
            f"Import up to {MAX_IMPORT_ROWS} material rows at a time."
        )
    return rows


def _read_xlsx(content):
    try:
        with ZipFile(BytesIO(content)) as archive:
            entries = archive.infolist()
            if (
                len(entries) > MAX_XLSX_ENTRIES
                or sum(entry.file_size for entry in entries) > MAX_XLSX_EXPANDED_BYTES
            ):
                raise CanvassImportError(
                    "The Excel workbook is too large to safely import."
                )
        workbook = load_workbook(
            BytesIO(content),
            read_only=True,
            data_only=True,
        )
        try:
            sheet = workbook.active
            row_count = sheet.max_row or 0
            column_count = sheet.max_column or 0
            if (
                row_count > MAX_SPREADSHEET_SOURCE_ROWS
                or column_count > MAX_SPREADSHEET_COLUMNS
            ):
                raise CanvassImportError(
                    "The first worksheet can contain at most 100 rows and 20 columns."
                )
            return list(
                sheet.iter_rows(
                    max_row=MAX_SPREADSHEET_SOURCE_ROWS,
                    max_col=MAX_SPREADSHEET_COLUMNS,
                    values_only=True,
                )
            )
        finally:
            workbook.close()
    except CanvassImportError:
        raise
    except (BadZipFile, InvalidFileException, OSError, ValueError) as exc:
        raise CanvassImportError(
            "We couldn't read this Excel workbook. Check that the file is valid."
        ) from exc


def _read_xls(content):
    try:
        workbook = xlrd.open_workbook(file_contents=content, on_demand=True)
        try:
            if workbook.nsheets < 1:
                raise CanvassImportError("The Excel workbook has no worksheets.")
            sheet = workbook.sheet_by_index(0)
            if (
                sheet.nrows > MAX_SPREADSHEET_SOURCE_ROWS
                or sheet.ncols > MAX_SPREADSHEET_COLUMNS
            ):
                raise CanvassImportError(
                    "The first worksheet can contain at most 100 rows and 20 columns."
                )
            return [sheet.row_values(row_index) for row_index in range(sheet.nrows)]
        finally:
            workbook.release_resources()
    except CanvassImportError:
        raise
    except (OSError, ValueError, xlrd.XLRDError) as exc:
        raise CanvassImportError(
            "We couldn't read this Excel workbook. Check that the file is valid."
        ) from exc


def _read_pdf(content):
    try:
        reader = PdfReader(BytesIO(content), strict=False)
        if reader.is_encrypted:
            raise CanvassImportError("Password-protected PDF files aren't supported.")
        if len(reader.pages) > MAX_PDF_PAGES:
            raise CanvassImportError("Import a PDF with no more than 10 pages.")
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
    except CanvassImportError:
        raise
    except (OSError, PdfReadError, ValueError) as exc:
        raise CanvassImportError(
            "We couldn't read this PDF. Check that it is a valid, unprotected file."
        ) from exc

    if not text.strip():
        raise CanvassImportError(
            "This PDF has no selectable text. Scanned PDFs aren't supported yet."
        )
    return [_split_pdf_line(line) for line in text.splitlines() if line.strip()]


def _split_pdf_line(line):
    if re.search(r"\t+|\s{2,}|\|", line):
        return [cell.strip() for cell in re.split(r"\t+|\s{2,}|\s*\|\s*", line.strip())]
    trailing_quantity = re.match(
        r"^(?P<material>.+?)\s+(?P<quantity>\d+(?:\.\d+)?)\s+"
        r"(?P<unit>[A-Za-z][A-Za-z./-]*)$",
        line.strip(),
    )
    if trailing_quantity:
        return [
            trailing_quantity.group("material"),
            "",
            trailing_quantity.group("quantity"),
            trailing_quantity.group("unit"),
        ]
    return [line.strip()]


def _map_material_rows(source_rows):
    normalized_rows = [[_cell_text(value) for value in row] for row in source_rows]
    header_mapping = _find_header_mapping(normalized_rows)
    if header_mapping:
        start_index, mapping = header_mapping
    else:
        start_index = 0
        mapping = {
            "name": 0,
            "specification": 1,
            "quantity": 2,
            "unit": 3,
            "brand": -1,
        }

    material_rows = []
    for row in normalized_rows[start_index:]:
        if not any(row):
            continue
        mapped = {
            field: row[index] if 0 <= index < len(row) else ""
            for field, index in mapping.items()
        }
        name = mapped.get("name", "").strip()
        specification = mapped.get("specification", "").strip()
        quantity = mapped.get("quantity", "").strip()
        unit = mapped.get("unit", "").strip()
        if not any((name, specification, quantity, unit)):
            continue
        material_rows.append(
            {
                "name": name[:150],
                "brand": mapped.get("brand", "").strip()[:100],
                "specification": specification[:150],
                "quantity": quantity[:20],
                "unit": unit[:50],
            }
        )
        if len(material_rows) > MAX_IMPORT_ROWS:
            break
    return material_rows


def _find_header_mapping(rows):
    field_names = {
        "name": {
            "material",
            "materialdescription",
            "materialname",
            "description",
            "product",
            "productdescription",
            "productname",
            "item",
            "itemdescription",
            "itemname",
            "particular",
            "particulars",
        },
        "brand": {"brand", "manufacturer"},
        "specification": {"dimension", "dimensions", "size", "spec", "specification"},
        "quantity": {
            "amount",
            "qty",
            "qtyrequired",
            "quantity",
            "requiredquantity",
            "requiredqty",
        },
        "unit": {"measure", "unit", "unitofmeasure", "unitmeasure", "units", "uom"},
    }
    for row_index, row in enumerate(rows[:10]):
        mapping = {}
        for column_index, value in enumerate(row):
            normalized = re.sub(r"[^a-z0-9]+", "", value.casefold())
            for field, aliases in field_names.items():
                if normalized in aliases and field not in mapping:
                    mapping[field] = column_index
        if "name" in mapping and "quantity" in mapping:
            mapping.setdefault("specification", -1)
            mapping.setdefault("unit", -1)
            return row_index + 1, mapping
    return None


def _cell_text(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return " ".join(str(value).split())
