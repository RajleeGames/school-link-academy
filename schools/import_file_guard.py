"""Reject sparse/hostile XLSX packages before openpyxl expands cells."""
import re
from xml.parsers import expat

MAX_XML_BYTES = 30 * 1024 * 1024
_CELL = re.compile(r'([A-Z]{1,3})([1-9][0-9]{0,6})\Z')


def _column(letters):
    value = 0
    for letter in letters:
        value = value * 26 + ord(letter) - 64
    return value


def validate_package(archive, max_rows, max_cols):
    members = archive.infolist()
    names = [m.filename.casefold() for m in members]
    if len(names) != len(set(names)) or any(m.flag_bits & 1 for m in members):
        raise ValueError('Duplicate or encrypted Excel package entries are not accepted.')
    if len(members) > 1000 or sum(m.file_size for m in members) > MAX_XML_BYTES:
        raise ValueError('Excel file expands beyond the safe size limit.')
    if any('vbaproject' in n or 'externallinks/' in n for n in names):
        raise ValueError('Macros and external workbook links are not accepted.')
    worksheets = 0
    for member in members:
        if not member.filename.lower().endswith(('.xml', '.rels')):
            continue
        parser = expat.ParserCreate(namespace_separator=' ')
        depth = 0
        sheet = False
        row_number = 0
        column_number = 0
        elements = 0
        def reject_dtd(*args):
            raise ValueError('XML document types and entities are not accepted in Excel uploads.')
        def start(name, attrs):
            nonlocal depth, sheet, row_number, column_number, worksheets, elements
            tag = name.rsplit(' ', 1)[-1]
            depth += 1
            elements += 1
            if depth > 64 or elements > 1000000:
                raise ValueError('Excel XML exceeds the safe complexity limit.')
            if depth == 1:
                sheet = tag == 'worksheet'
                if sheet:
                    worksheets += 1
                    if worksheets > 100:
                        raise ValueError('Use a workbook with no more than 100 worksheets.')
            if not sheet:
                return
            if tag == 'row':
                raw = attrs.get('r', str(row_number + 1))
                if not re.fullmatch(r'[1-9][0-9]{0,6}', raw):
                    raise ValueError('Invalid Excel row reference.')
                nxt = int(raw)
                if nxt <= row_number or nxt > max_rows:
                    raise ValueError('Worksheet exceeds the row limit or contains unordered rows.')
                row_number = nxt
                column_number = 0
            elif tag == 'c':
                ref = attrs.get('r')
                if ref is None:
                    col = column_number + 1
                else:
                    m = _CELL.fullmatch(ref)
                    if not m or int(m.group(2)) != row_number:
                        raise ValueError('Invalid Excel cell reference.')
                    col = _column(m.group(1))
                if row_number == 0 or col <= column_number or col > max_cols:
                    raise ValueError('Worksheet exceeds the column limit or contains unordered cells.')
                column_number = col
        def end(name):
            nonlocal depth
            depth -= 1
        parser.StartElementHandler = start
        parser.EndElementHandler = end
        parser.StartDoctypeDeclHandler = reject_dtd
        parser.EntityDeclHandler = reject_dtd
        parser.ExternalEntityRefHandler = reject_dtd
        try:
            with archive.open(member) as source:
                while True:
                    chunk = source.read(65536)
                    if not chunk:
                        break
                    parser.Parse(chunk, False)
                parser.Parse(b'', True)
        except expat.ExpatError as exc:
            raise ValueError('Invalid XML in Excel workbook.') from exc
