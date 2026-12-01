from io import BytesIO
from zipfile import ZipFile, ZIP_DEFLATED
from types import SimpleNamespace
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from openpyxl import Workbook
from .import_engine import read_file
from .import_views import check_page_school


def workbook():
    book=Workbook(); book.active.append(['Name','Phone']);book.active.append(['Jane Doe','0755123456'])
    hidden=book.create_sheet('Hidden');hidden.append(['Name','Phone']);hidden.sheet_state='hidden'
    out=BytesIO();book.save(out);return out.getvalue()


def alter(raw, change):
    out=BytesIO()
    with ZipFile(BytesIO(raw)) as src, ZipFile(out,'w',ZIP_DEFLATED) as dst:
        for member in src.infolist():
            data=src.read(member)
            if member.filename=='xl/worksheets/sheet1.xml':data=change(data)
            dst.writestr(member.filename,data)
    return out.getvalue()


class ImportHardeningTests(SimpleTestCase):
    def test_normal_and_hidden_sheet(self):
        raw=workbook()
        upload=lambda:SimpleUploadedFile('test.xlsx',raw)
        self.assertEqual(read_file(upload())[1],[(2,['Jane Doe','0755123456'])])
        with self.assertRaisesRegex(ValueError,'visible'):read_file(upload(),1)

    def test_sparse_cell_with_lying_dimensions(self):
        raw=alter(workbook(),lambda b:b.replace(b'r="B2"',b'r="XFD2"'))
        with self.assertRaisesRegex(ValueError,'column limit'):read_file(SimpleUploadedFile('test.xlsx',raw))

    def test_sparse_row_with_lying_dimensions(self):
        raw=alter(workbook(),lambda b:b.replace(b'<row r="2"',b'<row r="1048576"'))
        with self.assertRaisesRegex(ValueError,'row limit'):read_file(SimpleUploadedFile('test.xlsx',raw))

    def test_dtd_rejected(self):
        raw=alter(workbook(),lambda b:b'<!DOCTYPE worksheet [<!ENTITY bad "bad">]>'+b)
        with self.assertRaisesRegex(ValueError,'document types'):read_file(SimpleUploadedFile('test.xlsx',raw))

    def test_csv_has_one_sheet(self):
        with self.assertRaisesRegex(ValueError,'one worksheet'):read_file(SimpleUploadedFile('test.csv',b'Name,Phone\nJane Doe,0755123456\n'),1)

    def test_stale_school_context(self):
        school=SimpleNamespace(pk=3)
        check_page_school(school,'3')
        for supplied in ('4',None,''):
            with self.assertRaises(PermissionDenied):check_page_school(school,supplied)
