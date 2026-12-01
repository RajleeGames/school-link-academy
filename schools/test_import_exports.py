from io import BytesIO
from django.core.exceptions import PermissionDenied
from django.test import TestCase
from openpyxl import load_workbook
from schools.models import SchoolProfile
from schools.tenancy import school_context
from schools.import_exports import build_report, FIELDS
from schools.import_engine import SPECS
from academics.models import ClassLevel

class RecordsExportTests(TestCase):
    def test_all_import_types_have_report(self):
        self.assertEqual(set(FIELDS), set(SPECS))

    def test_only_selected_school_and_formula_is_text(self):
        a=SchoolProfile.objects.create(name='A')
        b=SchoolProfile.objects.create(name='B')
        with school_context(a.pk):
            ClassLevel.objects.create(school=a,name='=1+1',level_type='primary')
        with school_context(b.pk):
            ClassLevel.objects.create(school=b,name='Other school',level_type='primary')
        with school_context(a.pk):
            data,count=build_report('classes',a)
            with self.assertRaises(PermissionDenied):build_report('classes',b)
        wb=load_workbook(BytesIO(data));ws=wb.active
        self.assertEqual(count,1)
        self.assertEqual(ws['A2'].value,'=1+1');self.assertEqual(ws['A2'].data_type,'s')
        self.assertEqual(ws.max_row,2);wb.close()
