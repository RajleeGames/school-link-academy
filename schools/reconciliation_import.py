"""Create-only, tenant-scoped historical receipts and current allocations."""
from datetime import date
from decimal import Decimal
from django.utils import timezone
from django.db.models import Sum
from django.core.exceptions import ValidationError
from fees.models import FeePayment, StudentInvoice
from hostel.models import BoardingAllocation, Hostel, HostelRoom, HostelBed
from transport.models import StudentTransportAssignment, TransportRoute, Vehicle
from students.models import Student

SPECS = {
    'historical payments': (FeePayment, 'payments.manage', 'receipt_number invoice_number payment_date amount method reference notes', 'receipt_number invoice_number payment_date amount method', 'receipt_number'),
    'transport assignments': (StudentTransportAssignment, 'transport.manage', 'admission_number route_name start_date pickup_point guardian_phone notes', 'admission_number route_name start_date', 'admission_number'),
    'hostel allocations': (BoardingAllocation, 'hostel.manage', 'admission_number hostel_name room_number bed_number check_in_date guardian_contact notes', 'admission_number hostel_name room_number bed_number check_in_date', 'admission_number'),
}
MODULES = {'transport assignments':'transport','hostel allocations':'hostel'}
SHEET_ALIASES = {'historical payments':{'historical payments','payments','fee payments','malipo'},'transport assignments':{'transport assignments','student transport','usafiri wa wanafunzi'},'hostel allocations':{'hostel allocations','boarding allocations','wanafunzi wa bweni'}}
ALIASES = {'receipt_number':'receipt no|receipt id|namba ya risiti','payment_date':'paid on|date paid|tarehe ya malipo','amount':'paid amount|payment amount|kiasi','method':'payment method|njia ya malipo','reference':'transaction reference|transaction id|kumbukumbu','route_name':'route|transport route|njia','start_date':'start date|tarehe ya kuanza','pickup_point':'pickup point|bus stop|kituo','guardian_phone':'guardian phone|parent phone|simu ya mzazi','check_in_date':'check in|check-in date|tarehe ya kuingia','guardian_contact':'guardian phone|parent phone|simu ya mzazi'}


def prepare(kind, school, data, *, lock=False):
    from .advanced_import import one
    from .operational_import import money
    from .import_engine import phone, norm
    def query(model, **kw):
        qs = model.objects.filter(school_id=school.pk, **kw)
        return qs.select_for_update() if lock else qs
    if kind == 'historical payments':
        invoice = one(query(StudentInvoice, invoice_number__iexact=data.pop('invoice_number')), 'Invoice')
        if invoice.status == 'cancelled': raise ValueError('Cancelled invoices cannot receive payments.')
        if invoice.notes.startswith('Opening balance —'):
            raise ValueError('Do not import historical receipts against a net opening balance. Use a normal gross invoice.')
        if not invoice.items.exists() or invoice.items.aggregate(total=Sum('amount'))['total'] != invoice.total_amount:
            raise ValueError('Invoice items and total must be reconciled first.')
        if invoice.school_id != school.pk or invoice.student.school_id != school.pk:
            raise ValueError('Invoice student belongs to another school.')
        if data['payment_date'] < invoice.invoice_date or data['payment_date'] > timezone.localdate():
            raise ValueError('Payment date must be on or after the invoice date and not in the future.')
        method = norm(data['method'])
        method = {'taslimu':'cash','benki':'bank','simu':'mobile_money','mobile':'mobile_money','m-pesa':'mobile_money','mpesa':'mobile_money','airtel money':'mobile_money','mixx by yas':'mobile_money','halopesa':'mobile_money','hundi':'cheque'}.get(method,method.replace(' ','_'))
        data.update(invoice=invoice, amount=money(data['amount'],positive=True),method=method,status='confirmed')
        return {'invoice_balance':str(invoice.balance),'invoice_total':str(invoice.total_amount),'discount':str(invoice.discount_amount)}
    student = one(query(Student, admission_number__iexact=data.pop('admission_number'), status='active'), 'Student')
    data['student'] = student
    if kind == 'transport assignments':
        route = one(query(TransportRoute, name__iexact=data.pop('route_name'),status='active'), 'Route')
        if data['start_date'] > timezone.localdate(): raise ValueError('Start date cannot be in the future for active assignments.')
        if 'guardian_phone' in data: data['guardian_phone'] = phone(data['guardian_phone'])
        data['route'] = route
        if route.vehicle_id:
            vehicle = one(query(Vehicle,pk=route.vehicle_id,status='active'),'Vehicle')
            return {'vehicle_id':vehicle.pk,'capacity':vehicle.capacity}
        return {'vehicle_id':None,'capacity':None}
    hostel = one(query(Hostel,name__iexact=data.pop('hostel_name'),is_active=True),'Hostel')
    room = one(query(HostelRoom,hostel=hostel,room_number__iexact=data.pop('room_number'),is_active=True),'Room')
    bed = one(query(HostelBed,room=room,bed_number__iexact=data.pop('bed_number')),'Bed')
    if student.boarding_status != 'boarding': raise ValueError('Student must already be registered as a boarding student.')
    if room.room_type != 'mixed' and {'boys':'male','girls':'female'}.get(room.room_type) != student.gender:
        raise ValueError('Student does not match the room type.')
    if data['check_in_date'] > timezone.localdate(): raise ValueError('Check-in date cannot be in the future.')
    if 'guardian_contact' in data: data['guardian_contact'] = phone(data['guardian_contact'])
    data['bed'] = bed
    return {'room_id':room.pk,'room_capacity':room.capacity,'bed_status':bed.status}


def identity(kind, qs, data, seen, norm, objects, extra):
    if kind == 'historical payments':
        key = norm(data['receipt_number'])
        if key in seen: raise ValueError('Repeated receipt number in this file.')
        matches = list(qs.filter(receipt_number__iexact=data['receipt_number'])[:2])
        if len(matches)>1: raise ValueError('Receipt number is ambiguous.')
        if matches:
            old=matches[0]
            if old.status!='confirmed' or old.fee_item_id or any(getattr(old,f)!=data.get(f,'') for f in ('invoice','amount','payment_date','method','reference')):
                raise ValueError('Receipt already exists with different details. Reconcile manually.')
            return key, True
        inv=data['invoice']
        if inv.payments.filter(status='pending').exists(): raise ValueError('Resolve pending payments on this invoice before importing.')
        pending=sum((o.amount for o in objects if o.invoice_id==inv.pk), Decimal('0.00'))
        if pending+data['amount']>inv.balance: raise ValueError('Imported payments exceed remaining invoice balance.')
        extra['balance_after_batch_row']=str(inv.balance-pending-data['amount'])
        return key, False
    student=data['student']; key=student.pk
    if key in seen: raise ValueError('Repeated student in this file.')
    matches=list(qs.filter(student=student,status='active')[:2])
    if len(matches)>1: raise ValueError('Student has multiple existing active assignments.')
    relation='route' if kind=='transport assignments' else 'bed'
    date_field='start_date' if kind=='transport assignments' else 'check_in_date'
    if matches:
        old=matches[0]
        if getattr(old,relation)!=data[relation] or getattr(old,date_field)!=data[date_field]:
            raise ValueError('Student already has an active assignment. Use the existing transfer workflow.')
        if kind=='hostel allocations' and data['bed'].status!='occupied': raise ValueError('Existing bed occupancy is inconsistent. Reconcile manually.')
        if kind=='hostel allocations' and qs.filter(bed=data['bed'],status='active').exclude(pk=old.pk).exists(): raise ValueError('Bed has conflicting allocations. Reconcile manually.')
        return key, True
    if kind=='transport assignments':
        route=data['route']
        if route.vehicle_id:
            # Conservative: count all active students assigned to this vehicle across routes.
            used=qs.filter(route__vehicle_id=route.vehicle_id,status='active').count()
            pending=sum(o.route.vehicle_id==route.vehicle_id for o in objects)
            if extra['capacity']<=0 or used+pending>=extra['capacity']: raise ValueError('Vehicle capacity would be exceeded or is not configured.')
            extra['vehicle_occupied_after']=used+pending+1
    else:
        bed=data['bed']; room=bed.room
        if bed.status!='available' or qs.filter(bed=bed,status='active').exists() or any(o.bed_id==bed.pk for o in objects):
            raise ValueError('Bed is not available or is already assigned in this file.')
        occupied=qs.filter(bed__room=room,status='active').count()
        occupied=max(occupied,room.beds.filter(status='occupied').count())
        pending=sum(o.bed.room_id==room.pk for o in objects)
        if occupied+pending>=room.capacity: raise ValueError('Room capacity would be exceeded.')
        extra['room_occupied_after']=occupied+pending+1
    return key, False


def persist(obj, kind):
    if kind=='historical payments':
        # Re-read the invoice after earlier rows in this transaction.
        inv=StudentInvoice.objects.select_for_update().get(pk=obj.invoice_id,school_id=obj.school_id)
        if inv.status=='cancelled' or inv.notes.startswith('Opening balance —') or inv.payments.filter(status='pending').exists() or obj.amount>inv.balance:
            raise ValidationError('Invoice changed. Preview again.')
        obj.invoice=inv; obj.save() # FeePayment.save refreshes invoice status.
    elif kind=='hostel allocations':
        bed=HostelBed.objects.select_for_update().get(pk=obj.bed_id,school_id=obj.school_id)
        if bed.status!='available' or BoardingAllocation.objects.filter(school_id=obj.school_id,status='active',bed=bed).exists() or BoardingAllocation.objects.filter(school_id=obj.school_id,status='active',student_id=obj.student_id).exists():
            raise ValidationError('Allocation changed. Preview again.')
        obj.bed=bed; obj.save(); bed.status='occupied'; bed.save(update_fields=['status'])
    else:
        if StudentTransportAssignment.objects.filter(school_id=obj.school_id,student_id=obj.student_id,status='active').exists(): raise ValidationError('Transport assignment changed. Preview again.')
        obj.save()
