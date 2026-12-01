from io import BytesIO
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from openpyxl import Workbook, load_workbook
from academics.models import ClassLevel
from students.models import ParentGuardian, Student
from schools.models import SchoolProfile
from schools.tenancy import school_context
from . import import_engine as engine


class ImportEngineTests(TestCase):
    def setUp(self):
        self.a = SchoolProfile.objects.create(name='School A')
        self.b = SchoolProfile.objects.create(name='School B')

    def test_plain_template_and_mapping(self):
        wb = load_workbook(BytesIO(engine.template('students')))
        ws = wb.active
        self.assertEqual(ws['A1'].value, 'Admission Number')
        self.assertEqual(ws['A1'].fill.patternType, None)
        self.assertFalse(ws['A1'].font.bold)
        self.assertEqual(ws.column_dimensions['A'].number_format,'@')
        self.assertEqual(engine.suggest('students', ['Reg No','Darasa','Mzazi','Simu ya mzazi','Pupil Name']), ['admission_number','class_name','parent_name','parent_phone','full_name'])

    def test_sheet_discovery(self):
        book = Workbook()
        book.active.title = 'Classes'
        book.active.append(['Name', 'Level Type', 'Order'])
        students = book.create_sheet('Students')
        students.append(['Admission Number', 'Full Name', 'Gender', 'Class', 'Parent Name', 'Parent Phone'])
        hidden = book.create_sheet('Hidden')
        hidden.sheet_state = 'hidden'
        out = BytesIO(); book.save(out)
        f = SimpleUploadedFile('school.xlsx', out.getvalue())
        result = engine.read_file(f, discover_kind='students')
        self.assertEqual(result['suggested'], 1)
        self.assertEqual([o['name'] for o in result['worksheets']], ['Classes','Students'])
        self.assertFalse(result['worksheets'][0]['compatible'])
        self.assertTrue(result['worksheets'][1]['compatible'])
        tied = engine.worksheet_choices('students', [(0,'A',['Admission Number','Full Name','Gender','Class','Parent Name','Parent Phone']), (1,'B',['Admission Number','Full Name','Gender','Class','Parent Name','Parent Phone'])])
        self.assertIsNone(tied['suggested'])
        csv_result = engine.read_file(SimpleUploadedFile('data.csv', b'Name,Phone\nJane Doe,0755123456\n'), discover_kind='parents')
        self.assertEqual(csv_result['suggested'], 0)

    def test_csv_and_limit(self):
        f = SimpleUploadedFile('data.csv', b'Name,Phone\nJane Doe,0755123456\n')
        h,r,s,digest = engine.read_file(f)
        self.assertEqual(r, [(2,['Jane Doe','0755123456'])])
        self.assertEqual(engine.phone(r[0][1][1]), '+255755123456')
        with self.assertRaises(ValueError):
            engine.parse_rows([['Name'], ['=1+1']])
        with self.assertRaises(ValueError):
            engine.validate_mapping('parents', ['a','b'], ['phone','phone'])

    def test_student_guardian_isolation_and_preview(self):
        with school_context(self.a.pk):
            ClassLevel.objects.create(name='Form 1',level_type='secondary')
        with school_context(self.b.pk):
            ParentGuardian.objects.create(full_name='Jane Doe',phone='+255755123456')
        mapping = ['admission_number','full_name','gender','class_name','parent_name','parent_phone']
        rows = [(2,['0001','Mary Jane Doe','F','Form 1','Jane Doe','0755123456'])]
        with school_context(self.a.pk):
            objs, preview, digest = engine.plan('students',self.a,mapping,rows,mapping)
            self.assertEqual(preview[0]['state'],'invalid')
            guardian = ParentGuardian.objects.create(full_name='Jane Doe',phone='+255755123456')
            objs, preview, digest = engine.plan('students',self.a,mapping,rows,mapping)
            self.assertEqual(preview[0]['state'],'ready')
            self.assertEqual(Student.objects.count(),0)
            self.assertEqual(objs[0].parent_guardian_id,guardian.pk)
            self.assertEqual(objs[0].admission_number,'0001')
            objs[0].save()
            objs, preview, digest = engine.plan('students',self.a,mapping,rows,mapping)
            self.assertEqual(preview[0]['state'],'duplicate')
            self.assertEqual(Student.objects.count(),1)
        with school_context(self.b.pk):
            self.assertEqual(Student.objects.count(),0)

    def test_duplicate_guardian_is_not_merged_by_phone(self):
        with school_context(self.a.pk):
            ParentGuardian.objects.create(full_name='Jane Doe',phone='+255755123456')
            m=['full_name','phone']
            rows=[(2,['John Doe','0755123456']),(3,['Jane Doe','0755123456'])]
            objs, results, _ = engine.plan('parents',self.a,m,rows,m)
            self.assertEqual([r['state'] for r in results],['ready','duplicate'])
            self.assertEqual(len(objs),1)

    def test_profile_update_preview_and_protected_guardian(self):
        m = ['admission_number','first_name','last_name','gender','class_name','parent_name','parent_phone','address']
        rows = [(2,['0001','Mary','Doe','F','Form 1','Jane Doe','0755123456','New address'])]
        with school_context(self.a.pk):
            cl = ClassLevel.objects.create(name='Form 1',level_type='secondary')
            guardian = ParentGuardian.objects.create(full_name='Jane Doe',phone='+255755123456')
            other = ParentGuardian.objects.create(full_name='Other Doe',phone='+255755123457')
            student = Student.objects.create(admission_number='0001',first_name='Maria',middle_name='Keep',last_name='Doe',gender='female',class_level=cl,parent_guardian=guardian,address='Old address')
            objs, result, digest = engine.plan('students',self.a,m,rows,m,'update')
            self.assertEqual(result[0]['state'],'update')
            self.assertEqual(set(objs[0]._import_fields),{'first_name','address'})
            student.refresh_from_db()
            self.assertEqual(student.first_name,'Maria')
            self.assertEqual(student.address,'Old address')
            student.address = 'Changed concurrently'; student.save()
            objs, result, digest2 = engine.plan('students',self.a,m,rows,m,'update')
            self.assertNotEqual(digest,digest2)
            objs[0].save(update_fields=[*objs[0]._import_fields,'updated_at'])
            student.refresh_from_db()
            self.assertEqual(student.middle_name,'Keep')
            self.assertEqual(student.first_name,'Mary')
            self.assertEqual(student.address,'New address')
            self.assertEqual(student.parent_guardian_id,guardian.pk)
            objs, result, _ = engine.plan('students',self.a,m,rows,m,'update')
            self.assertEqual(result[0]['state'],'duplicate')
            changed_guardian = [(2,['0001','Mary','Doe','F','Form 1',other.full_name,other.phone,'New address'])]
            self.assertEqual(engine.plan('students',self.a,m,changed_guardian,m,'update')[1][0]['state'],'invalid')
            repeated = rows + [(3,rows[0][1])]
            self.assertEqual(engine.plan('students',self.a,m,repeated,m,'upsert')[1][1]['state'],'invalid')
        with school_context(self.b.pk):
            self.assertEqual(Student.objects.count(),0)

    def test_staff_update_preserves_role_and_contact(self):
        from staff.models import StaffProfile
        m = ['staff_id','full_name','gender','role','phone','qualification']
        with school_context(self.a.pk):
            staff = StaffProfile.objects.create(staff_id='EMP01',first_name='John',last_name='Doe',gender='male',role='teacher',phone='+255755123456')
            rows = [(2,['EMP01','John Doe','Male','Teacher','0755123456','Diploma'])]
            objs, results, _ = engine.plan('staff',self.a,m,rows,m,'update')
            self.assertEqual(results[0]['state'],'update')
            self.assertEqual(objs[0]._import_fields,['qualification'])
            bad = [(2,['EMP01','John Doe','Male','Accountant','0755123456','Diploma'])]
            self.assertEqual(engine.plan('staff',self.a,m,bad,m,'update')[1][0]['state'],'invalid')
            missing = [(2,['EMP02','John Doe','Male','Teacher','0755123456','Diploma'])]
            self.assertEqual(engine.plan('staff',self.a,m,missing,m,'update')[1][0]['state'],'invalid')
            self.assertEqual(engine.plan('staff',self.a,m,missing,m,'upsert')[1][0]['state'],'ready')
