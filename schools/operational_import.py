"""Create-only operational imports. All lookups are explicitly school scoped."""
from decimal import Decimal, InvalidOperation
from datetime import date
from django.core.exceptions import ValidationError
from django.utils import timezone
from academics.models import AcademicYear
from fees.models import FeeCategory, StudentInvoice, StudentInvoiceItem
from fees.utils import recalculate_invoice_total
from inventory.models import InventoryCategory, InventoryItem, StockIn
from library.models import BookCategory, Book
from transport.models import Vehicle
from hostel.models import Hostel
from students.models import Student
from .platform_services import feature_enabled
from . import advanced_import as advanced
from . import reconciliation_import as recon

SPECS = {
    'book categories': (BookCategory,'library.manage','name description','name','name'),
    'books': (Book,'library.manage','book_code title author publisher isbn category_name shelf_location total_copies description','book_code title total_copies','book_code'),
    'inventory categories': (InventoryCategory,'inventory.manage','name description','name','name'),
    'inventory items': (InventoryItem,'inventory.manage','item_code name category_name unit quantity reorder_level buying_price location description','item_code name','item_code'),
    'vehicles': (Vehicle,'transport.manage','plate_number vehicle_name vehicle_type capacity notes','plate_number vehicle_name','plate_number'),
    'hostels': (Hostel,'hostel.manage','name location description','name','name'),
    'fee categories': (FeeCategory,'fees.setup','name description','name','name'),
    'opening balances': (StudentInvoice,'invoices.manage','invoice_number admission_number academic_year_name category_name total_amount invoice_date notes','invoice_number admission_number academic_year_name category_name total_amount invoice_date','invoice_number'),
}
MODULES = {'book categories':'library','books':'library','inventory categories':'inventory','inventory items':'inventory','vehicles':'transport','hostels':'hostel'}
SHEET_ALIASES = {k: {k} for k in SPECS}
SHEET_ALIASES.update({'book categories':{'book categories','library categories','aina za vitabu'},'books':{'books','library books','vitabu'},'inventory categories':{'inventory categories','stock categories','aina za bidhaa'},'inventory items':{'inventory items','inventory','stock','bidhaa','vifaa'},'vehicles':{'vehicles','transport vehicles','magari'},'hostels':{'hostels','hostel','mabweni'},'fee categories':{'fee categories','fees categories','aina za ada'},'opening balances':{'opening balances','opening debts','outstanding fees','madeni ya awali'}})
ALIASES = {'book_code':'book code|accession number|book id|namba ya kitabu','title':'book title|book name|jina la kitabu','author':'mwandishi','publisher':'mchapishaji','category_name':'category|fee category|book category|inventory category|aina','total_copies':'copies|number of copies|idadi ya vitabu','shelf_location':'shelf|rafu','item_code':'product code|stock code|sku|barcode|namba ya bidhaa','quantity':'qty|opening stock|opening quantity|idadi','buying_price':'cost price|unit cost|bei ya kununua','reorder_level':'minimum stock|reorder point','plate_number':'registration plate|plate no|vehicle registration|namba ya gari','vehicle_name':'vehicle|bus name|jina la gari','vehicle_type':'type|aina ya gari','academic_year_name':'academic year|year|mwaka wa masomo','invoice_number':'invoice no|opening reference|reference|namba ya ankara','total_amount':'amount|balance|opening balance|outstanding balance|debt|deni','invoice_date':'date|opening date|tarehe','location':'location|mahali','description':'description|maelezo'}


SPECS.update(advanced.SPECS)
MODULES.update(advanced.MODULES)
SHEET_ALIASES.update(advanced.SHEET_ALIASES)
ALIASES.update(advanced.ALIASES)
SPECS.update(recon.SPECS)
MODULES.update(recon.MODULES)
SHEET_ALIASES.update(recon.SHEET_ALIASES)
ALIASES.update(recon.ALIASES)

def allowed(school, kind):
    return not MODULES.get(kind) or feature_enabled(school, MODULES[kind])


def match(model, school, field, value):
    matches = list(model.objects.filter(school_id=school.pk, **{field+'__iexact':value})[:2])
    if len(matches) != 1:
        raise ValueError(f'{field}: not found or ambiguous in this school.')
    return matches[0]


def money(value, positive=False):
    # Accept comma thousands separators only when unambiguous.
    import re
    value = str(value)
    if not re.fullmatch(r'(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d{1,2})?', value):
        raise ValueError('Use a non-negative amount, with at most two decimal places.')
    try:
        result = Decimal(value.replace(',',''))
    except InvalidOperation:
        raise ValueError('Invalid amount.')
    if (positive and result <= 0) or result >= Decimal('10000000000'):
        raise ValueError('Amount is outside the supported range.')
    return result.quantize(Decimal('0.01'))


def whole(value):
    import re
    if not re.fullmatch(r'\d{1,10}', str(value)) or int(value) > 2147483647:
        raise ValueError('Enter a non-negative whole number.')
    return int(value)


def prepare(kind, school, data):
    """Return side-effect metadata; never writes during preview."""
    extra = {}
    if kind == 'books':
        data['total_copies'] = whole(data['total_copies'])
        data['available_copies'] = data['total_copies']
        if 'category_name' in data:
            data['category'] = match(BookCategory,school,'name',data.pop('category_name'))
    if kind == 'inventory items':
        for field in ('quantity','reorder_level'):
            if field in data: data[field] = whole(data[field])
        if 'buying_price' in data: data['buying_price'] = money(data['buying_price'])
        if 'category_name' in data:
            data['category'] = match(InventoryCategory,school,'name',data.pop('category_name'))
            if not data['category'].is_active: raise ValueError('Inventory category is inactive.')
    if kind == 'vehicles' and 'capacity' in data: data['capacity'] = whole(data['capacity'])
    if kind == 'opening balances':
        student = match(Student,school,'admission_number',data.pop('admission_number'))
        year = match(AcademicYear,school,'name',data.pop('academic_year_name'))
        category = match(FeeCategory,school,'name',data.pop('category_name'))
        if year.is_current or year.end_date >= timezone.localdate():
            raise ValueError('Opening balances must use a completed historical academic year, not the current billing year.')
        if not category.is_active: raise ValueError('Fee category is inactive.')
        amount = money(data['total_amount'],positive=True)
        if data['invoice_date'] > timezone.localdate(): raise ValueError('Opening invoice date cannot be in the future.')
        data.update(student=student,academic_year=year,total_amount=amount,notes=('Opening balance — '+data.get('notes','')).strip())
        # One opening invoice per student and historical year. Never double-bill an existing year.
        extra = {'category_id':category.pk,'student_id':student.pk,'year_id':year.pk}
    return extra


def check_opening(school, data, extra, seen):
    qs = StudentInvoice.objects.filter(school_id=school.pk)
    key = (extra['student_id'],extra['year_id'])
    refs = list(qs.filter(invoice_number__iexact=data['invoice_number'])[:2])
    if len(refs) > 1: raise ValueError('Opening reference is ambiguous.')
    ref = refs[0] if refs else None
    if ref:
        if (ref.student_id != key[0] or ref.academic_year_id != key[1] or ref.total_amount != data['total_amount'] or ref.status == 'cancelled' or ref.term_id is not None or ref.discount_amount != 0 or ref.invoice_date != data['invoice_date'] or not ref.notes.startswith('Opening balance —') or ref.items.count()!=1 or not ref.items.filter(category_id=extra['category_id'],amount=data['total_amount']).exists()):
            raise ValueError('Opening reference already exists with different details. Review existing invoices manually.')
        return key, True
    if key in seen or qs.filter(student_id=key[0],academic_year_id=key[1]).exists():
        raise ValueError('A row or invoice already exists for this student and historical year. Reconcile manually.')
    return key, False


def persist(obj, kind):
    if kind in recon.SPECS:
        return recon.persist(obj, kind)
    if kind == 'inventory items':
        opening = obj.quantity
        obj.quantity = 0
        obj.save()
        if opening:
            record = StockIn(school_id=obj.school_id,item=obj,quantity=opening,buying_price=obj.buying_price,reference=f'OPENING-{obj.item_code}',notes='Opening stock from spreadsheet import')
            record.full_clean(); record.save()
            obj.quantity = opening; obj.save(update_fields=['quantity'])
    elif kind == 'opening balances':
        obj.save()
        line = StudentInvoiceItem(school_id=obj.school_id,invoice=obj,category_id=obj._operational_extra['category_id'],description='Imported historical opening balance',amount=obj.total_amount)
        line.full_clean(); line.save(); recalculate_invoice_total(obj)
    else:
        obj.save()
