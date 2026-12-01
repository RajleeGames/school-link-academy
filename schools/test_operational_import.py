from datetime import date
from io import BytesIO
from django.test import TestCase
from openpyxl import load_workbook
from schools.models import SchoolProfile
from schools.tenancy import school_context
from schools import import_engine as engine
from schools import operational_import as op
from inventory.models import InventoryItem, StockIn, InventoryCategory
from library.models import Book
from academics.models import AcademicYear, ClassLevel
from students.models import Student, ParentGuardian
from fees.models import FeeCategory, StudentInvoice, FeePayment

class OperationalImportTests(TestCase):
    def setUp(self):
        self.a = SchoolProfile.objects.create(name='A')
        self.b = SchoolProfile.objects.create(name='B')

    def plan(self,kind,fields,values):
        return engine.plan(kind,self.a,fields,[(2,values)],fields)

    def test_templates(self):
        for kind in op.SPECS:
            ws=load_workbook(BytesIO(engine.template(kind))).active
            self.assertFalse(ws['A1'].font.bold)
            self.assertIsNone(ws['A1'].fill.patternType)
            headers=[c.value for c in ws[1]]
            engine.validate_mapping(kind,headers,engine.suggest(kind,headers))

    def test_stock_and_isolation(self):
        with school_context(self.b.pk): InventoryCategory.objects.create(name='Paper')
        fields=['item_code','name','quantity','buying_price','category_name']
        values=['INV-1','Paper','25','1,500.00','Paper']
        with school_context(self.a.pk):
            self.assertEqual(self.plan('inventory items',fields,values)[1][0]['state'],'invalid')
            InventoryCategory.objects.create(name='Paper')
            objs,rows,_=self.plan('inventory items',fields,values)
            self.assertEqual(rows[0]['state'],'ready')
            self.assertEqual(InventoryItem.objects.count(),0)
            op.persist(objs[0],'inventory items')
            self.assertEqual(InventoryItem.objects.get().quantity,25)
            self.assertEqual(StockIn.objects.get().quantity,25)
            self.assertEqual(self.plan('inventory items',fields,values)[1][0]['state'],'duplicate')
            self.assertEqual(StockIn.objects.count(),1)

    def test_books(self):
        with school_context(self.a.pk):
            objs,rows,_=self.plan('books',['book_code','title','total_copies'],['B01','Mathematics','8'])
            self.assertEqual(rows[0]['state'],'ready');op.persist(objs[0],'books')
            self.assertEqual(Book.objects.get().available_copies,8)

    def test_opening_invoice(self):
        with school_context(self.a.pk):
            yr=AcademicYear.objects.create(name='2020',start_date=date(2020,1,1),end_date=date(2020,12,31))
            cl=ClassLevel.objects.create(name='Form 1')
            parent=ParentGuardian.objects.create(full_name='Jane Doe',phone='+255755123456')
            st=Student.objects.create(admission_number='S1',first_name='Mary',last_name='Doe',gender='female',class_level=cl,parent_guardian=parent)
            FeeCategory.objects.create(name='Opening debt')
            fields=['invoice_number','admission_number','academic_year_name','category_name','total_amount','invoice_date']
            vals=['OPEN-1','S1','2020','Opening debt','250000','2020-12-31']
            objs,rows,_=self.plan('opening balances',fields,vals)
            self.assertEqual(rows[0]['state'],'ready');self.assertEqual(StudentInvoice.objects.count(),0)
            op.persist(objs[0],'opening balances')
            inv=StudentInvoice.objects.get();self.assertEqual(inv.balance,250000);self.assertEqual(inv.items.count(),1);self.assertEqual(FeePayment.objects.count(),0)
            self.assertEqual(self.plan('opening balances',fields,vals)[1][0]['state'],'duplicate')
            other=vals.copy();other[0]='OPEN-2'
            self.assertEqual(self.plan('opening balances',fields,other)[1][0]['state'],'invalid')
