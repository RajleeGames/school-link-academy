"""Plain, permission-gated records reports, not migration/restore templates."""
from io import BytesIO
from datetime import datetime
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from django.core.exceptions import PermissionDenied
from .tenancy import current_school_id, in_school_request

MAX_EXPORT = 20000
# Only explicitly approved fields. No account credentials, NIDA or medical notes.
FIELDS = {
    'branches': 'code name phone email address manager_name is_active',
    'classes': 'name level_type order is_active',
    'streams': 'class_level.name name capacity is_active',
    'subjects': 'code name subject_type is_active',
    'parents': 'full_name phone relationship alternative_phone email address occupation',
    'staff': 'staff_id first_name middle_name last_name gender role phone alternative_phone email date_of_birth employment_date qualification address status',
    'students': 'admission_number first_name middle_name last_name gender class_level.name stream.name parent_guardian.full_name parent_guardian.phone date_of_birth admission_date boarding_status previous_school address status',
    'book categories': 'name description',
    'books': 'book_code title author publisher isbn category.name shelf_location total_copies available_copies status description',
    'inventory categories': 'name description is_active',
    'inventory items': 'item_code name category.name unit quantity reorder_level buying_price location status description',
    'vehicles': 'plate_number vehicle_name vehicle_type capacity status notes',
    'hostels': 'name location description is_active',
    'fee categories': 'name description is_active',
    'opening balances': 'invoice_number student.admission_number academic_year.name total_amount invoice_date status',
    'drivers': 'license_number full_name phone address status',
    'transport routes': 'name pickup_area dropoff_area monthly_fee vehicle.plate_number driver.license_number status notes',
    'hostel rooms': 'hostel.name room_number room_type capacity is_active',
    'hostel beds': 'room.hostel.name room.room_number bed_number status notes',
    'exam results': 'exam.academic_year.name exam.name exam.term.name student.admission_number subject.code marks grade points remark',
    'historical payments': 'receipt_number invoice.invoice_number payment_date amount method reference status',
    'transport assignments': 'student.admission_number route.name start_date end_date pickup_point guardian_phone status notes',
    'hostel allocations': 'student.admission_number bed.room.hostel.name bed.room.room_number bed.bed_number check_in_date check_out_date guardian_contact status',
}

def read_value(obj, path, school_id):
    for part in path.split('.'):
        if obj is None: return ''
        if hasattr(obj, 'school_id') and obj.school_id != school_id:
            raise PermissionDenied('A related record belongs to a different school.')
        obj = getattr(obj, part)
    return obj if obj is not None else ''

def literal_cell(ws, value):
    if isinstance(value, datetime) and value.tzinfo:
        value = value.isoformat()
    cell = WriteOnlyCell(ws, value=value)
    if isinstance(value, str):
        # A student's name or notes beginning with '=' must never be a formula.
        cell.data_type = 's'
        cell.number_format = '@'
    return cell

def build_report(kind, school):
    from .import_engine import SPECS
    if not in_school_request() or current_school_id()!=school.pk or kind not in FIELDS:
        raise PermissionDenied('Select an authorized school and report.')
    fields = FIELDS[kind].split()
    qs = SPECS[kind][0].objects.filter(school_id=school.pk).order_by('pk')
    if kind == 'opening balances': qs = qs.filter(notes__startswith='Opening balance —')
    if kind == 'historical payments': qs = qs.filter(status='confirmed')
    joins = sorted({p.rsplit('.',1)[0].replace('.','__') for p in fields if '.' in p})
    if joins: qs = qs.select_related(*joins)
    if qs.count() > MAX_EXPORT:
        raise ValueError('Report exceeds 20,000 rows. Use the module’s filtered reports.')
    book = Workbook(write_only=True)
    ws = book.create_sheet('Records report')
    ws.append([literal_cell(ws, f.replace('.', ' ').replace('_',' ').title()) for f in fields])
    count = 0
    for obj in qs.iterator(chunk_size=500):
        count += 1
        if count > MAX_EXPORT:
            book.close()
            raise ValueError('Report exceeds 20,000 rows. Use the module’s filtered reports.')
        ws.append([literal_cell(ws, read_value(obj, f, school.pk)) for f in fields])
    out=BytesIO();book.save(out);book.close()
    return out.getvalue(), count
