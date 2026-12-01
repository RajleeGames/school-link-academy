from datetime import date
from decimal import Decimal
from django.test import TestCase
from django.db import transaction
from schools.models import SchoolProfile
from schools.tenancy import school_context
from schools import import_engine as engine, operational_import as op
from academics.models import AcademicYear, ClassLevel
from students.models import Student, ParentGuardian
from fees.models import StudentInvoice, StudentInvoiceItem, FeeCategory, FeePayment
from hostel.models import Hostel, HostelRoom, HostelBed, BoardingAllocation
from transport.models import Vehicle, TransportRoute, StudentTransportAssignment

class ReconciliationImportTests(TestCase):
    def setUp(self):
        self.school=SchoolProfile.objects.create(name='A'); self.other=SchoolProfile.objects.create(name='B')
    def plan(self,kind,*rows):
        fields=list(rows[0]);return engine.plan(kind,self.school,fields,[(i+2,[row.get(f,'') for f in fields]) for i,row in enumerate(rows)],fields)
    def student(self,number):
        cl=ClassLevel.objects.create(name='Form '+number)
        parent=ParentGuardian.objects.create(full_name='Demo Guardian '+number,phone='+255755123456')
        return Student.objects.create(admission_number=number,first_name='Demo',last_name='Student',gender='female',class_level=cl,parent_guardian=parent,boarding_status='boarding')
    def test_payment_cumulative_replay_and_net_opening(self):
        with school_context(self.school.pk):
            student=self.student('S1');year=AcademicYear.objects.create(name='2020',start_date=date(2020,1,1),end_date=date(2020,12,31))
            cat=FeeCategory.objects.create(name='Tuition'); inv=StudentInvoice.objects.create(student=student,academic_year=year,invoice_number='INV1',total_amount=100,invoice_date=date(2020,1,1))
            StudentInvoiceItem.objects.create(invoice=inv,category=cat,amount=100)
            row=dict(receipt_number='R1',invoice_number='INV1',payment_date='2020-01-02',amount='60',method='cash')
            second={**row,'receipt_number':'R2','amount':'50'}
            objs,results,_=self.plan('historical payments',row,second)
            self.assertEqual([r['state'] for r in results],['ready','invalid']);self.assertEqual(FeePayment.objects.count(),0)
            second['amount']='40';objs,results,_=self.plan('historical payments',row,second)
            self.assertEqual([r['state'] for r in results],['ready','ready'])
            with transaction.atomic():
                for o in objs:op.persist(o,'historical payments')
            inv.refresh_from_db();self.assertEqual(inv.balance,Decimal('0'));self.assertEqual(inv.status,'paid')
            self.assertEqual(self.plan('historical payments',row)[1][0]['state'],'duplicate')
            inv.notes='Opening balance — test';inv.save(update_fields=['notes']);self.assertEqual(self.plan('historical payments',row)[1][0]['state'],'invalid')
    def test_allocations(self):
        with school_context(self.other.pk):Hostel.objects.create(name='Other hostel')
        with school_context(self.school.pk):
            self.student('S1');self.student('S2');h=Hostel.objects.create(name='Girls');room=HostelRoom.objects.create(hostel=h,room_number='1',room_type='girls',capacity=1);bed=HostelBed.objects.create(room=room,bed_number='B1')
            row=dict(admission_number='S1',hostel_name='Girls',room_number='1',bed_number='B1',check_in_date='2020-01-02')
            self.assertEqual(self.plan('hostel allocations',{**row,'hostel_name':'Other hostel'})[1][0]['state'],'invalid')
            objs,rs,_=self.plan('hostel allocations',row,{**row,'admission_number':'S2'});self.assertEqual([r['state'] for r in rs],['ready','invalid']);self.assertEqual(BoardingAllocation.objects.count(),0)
            with transaction.atomic():op.persist(objs[0],'hostel allocations')
            bed.refresh_from_db();self.assertEqual(bed.status,'occupied');self.assertEqual(self.plan('hostel allocations',row)[1][0]['state'],'duplicate')
    def test_transport_capacity(self):
        with school_context(self.school.pk):
            self.student('S1');self.student('S2');v=Vehicle.objects.create(vehicle_name='Bus',plate_number='T1',capacity=1);TransportRoute.objects.create(name='North',pickup_area='Town',vehicle=v)
            row=dict(admission_number='S1',route_name='North',start_date='2020-01-02')
            objs,rs,_=self.plan('transport assignments',row,{**row,'admission_number':'S2'});self.assertEqual([r['state'] for r in rs],['ready','invalid'])
            with transaction.atomic():op.persist(objs[0],'transport assignments')
            self.assertEqual(StudentTransportAssignment.objects.count(),1);self.assertEqual(self.plan('transport assignments',row)[1][0]['state'],'duplicate')
