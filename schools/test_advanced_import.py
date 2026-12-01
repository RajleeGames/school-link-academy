from django.test import TestCase
from schools.models import SchoolProfile
from schools.tenancy import school_context
from schools import import_engine as engine
from schools import operational_import as op
from hostel.models import Hostel, HostelRoom, HostelBed
from transport.models import Driver, Vehicle, TransportRoute
from academics.models import AcademicYear, ClassLevel, Subject
from students.models import ParentGuardian, Student
from exams.models import Exam, ExamType, GradeScale, ExamResult
from datetime import date

class AdvancedImportTests(TestCase):
    def setUp(self):
        self.a=SchoolProfile.objects.create(name='A'); self.b=SchoolProfile.objects.create(name='B')
    def plan(self,kind,data):
        fields=list(data)
        return engine.plan(kind,self.a,fields,[(2,list(data.values()))],fields)
    def test_driver_route_isolation(self):
        with school_context(self.b.pk): Vehicle.objects.create(vehicle_name='Bus',plate_number='T100ABC')
        with school_context(self.a.pk):
            data=dict(name='North',pickup_area='Town',plate_number='T100ABC')
            self.assertEqual(self.plan('transport routes',data)[1][0]['state'],'invalid')
            Vehicle.objects.create(vehicle_name='Bus',plate_number='T100ABC')
            objs,rows,_=self.plan('drivers',dict(license_number='DL001',full_name='Jane Doe',phone='0755123456'))
            self.assertEqual(rows[0]['state'],'ready');op.persist(objs[0],'drivers')
            data['license_number']='DL001';objs,rows,_=self.plan('transport routes',data)
            self.assertEqual(rows[0]['state'],'ready');op.persist(objs[0],'transport routes')
            self.assertEqual(TransportRoute.objects.get().driver.license_number,'DL001')
    def test_bed_capacity(self):
        with school_context(self.a.pk):
            h=Hostel.objects.create(name='A')
            HostelRoom.objects.create(hostel=h,room_number='1',capacity=1)
            data=dict(hostel_name='A',room_number='1',bed_number='B1')
            objs,rows,_=self.plan('hostel beds',data)
            self.assertEqual(rows[0]['state'],'ready');op.persist(objs[0],'hostel beds')
            self.assertEqual(HostelBed.objects.get().status,'available')
            data['bed_number']='B2';self.assertEqual(self.plan('hostel beds',data)[1][0]['state'],'invalid')
    def test_marks(self):
        with school_context(self.a.pk):
            year=AcademicYear.objects.create(name='2026',start_date=date(2026,1,1),end_date=date(2026,12,31))
            cl=ClassLevel.objects.create(name='Form 1'); parent=ParentGuardian.objects.create(full_name='Jane Doe',phone='+255755123456')
            Student.objects.create(admission_number='S1',first_name='Mary',last_name='Doe',gender='female',class_level=cl,parent_guardian=parent)
            subj=Subject.objects.create(name='Math',code='MAT');subj.class_levels.add(cl)
            typ=ExamType.objects.create(name='Final'); exam=Exam.objects.create(name='Final',exam_type=typ,academic_year=year,class_level=cl)
            GradeScale.objects.create(grade='A',min_score=80,max_score=100)
            data=dict(academic_year_name='2026',exam_name='Final',admission_number='S1',subject_code='MAT',marks='90')
            objs,rows,_=self.plan('exam results',data);self.assertEqual(rows[0]['state'],'ready');self.assertEqual(ExamResult.objects.count(),0)
            op.persist(objs[0],'exam results');self.assertEqual(ExamResult.objects.get().grade,'A')
            self.assertEqual(self.plan('exam results',data)[1][0]['state'],'duplicate')
            data['marks']='91';self.assertEqual(self.plan('exam results',data)[1][0]['state'],'invalid')
            exam.status='published';exam.save();self.assertEqual(self.plan('exam results',data)[1][0]['state'],'invalid')
