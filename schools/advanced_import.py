"""Create-only imports for related operational records and unpublished results."""
from decimal import Decimal
from django.core.exceptions import ValidationError
from transport.models import Driver, TransportRoute, Vehicle
from hostel.models import Hostel, HostelRoom, HostelBed
from exams.models import Exam, ExamResult, GradeScale
from academics.models import AcademicYear, Subject
from students.models import Student

SPECS = {
    'drivers': (Driver, 'transport.manage', 'license_number full_name phone address', 'license_number full_name phone', 'license_number'),
    'transport routes': (TransportRoute, 'transport.manage', 'name pickup_area dropoff_area monthly_fee plate_number license_number notes', 'name pickup_area', 'name'),
    'hostel rooms': (HostelRoom, 'hostel.manage', 'hostel_name room_number room_type capacity', 'hostel_name room_number room_type capacity', 'room_number'),
    'hostel beds': (HostelBed, 'hostel.manage', 'hostel_name room_number bed_number notes', 'hostel_name room_number bed_number', 'bed_number'),
    'exam results': (ExamResult, 'results.manage', 'academic_year_name exam_name admission_number subject_code marks', 'academic_year_name exam_name admission_number subject_code marks', 'admission_number'),
}
MODULES = {'drivers':'transport','transport routes':'transport','hostel rooms':'hostel','hostel beds':'hostel'}
SHEET_ALIASES = {'drivers':{'drivers','driver','madereva'},'transport routes':{'transport routes','routes','njia za usafiri'},'hostel rooms':{'hostel rooms','rooms','vyumba'},'hostel beds':{'hostel beds','beds','vitanda'},'exam results':{'exam results','results','marks','matokeo'}}
ALIASES = {'license_number':'license no|driving licence|licence number|namba ya leseni', 'pickup_area':'pickup|pickup location|eneo la kupandia', 'dropoff_area':'dropoff|drop off|eneo la kushukia', 'monthly_fee':'monthly charge|ada ya mwezi', 'hostel_name':'hostel|dormitory|bweni|jina la bweni', 'room_number':'room|room no|namba ya chumba', 'room_type':'aina ya chumba', 'bed_number':'bed|bed no|namba ya kitanda', 'exam_name':'exam|examination|mtihani', 'subject_code':'subject|subject id|kodi ya somo', 'marks':'score|mark|alama'}

def one(qs, label):
    rows = list(qs[:2])
    if len(rows) != 1: raise ValueError(f'{label}: not found or ambiguous in this school.')
    return rows[0]

def prepare(kind, school, data, *, lock=False):
    from .operational_import import money, whole
    def query(model, **kwargs):
        qs = model.objects.filter(school_id=school.pk, **kwargs)
        return qs.select_for_update() if lock else qs
    if kind == 'transport routes':
        if 'monthly_fee' in data: data['monthly_fee'] = money(data['monthly_fee'])
        if 'plate_number' in data:
            data['vehicle'] = one(query(Vehicle, plate_number__iexact=data.pop('plate_number'), status='active'), 'Vehicle')
        if 'license_number' in data:
            data['driver'] = one(query(Driver, license_number__iexact=data.pop('license_number'), status='active'), 'Driver')
    if kind in ('hostel rooms','hostel beds'):
        hostel = one(query(Hostel, name__iexact=data.pop('hostel_name'), is_active=True), 'Hostel')
        if kind == 'hostel rooms':
            data['hostel'] = hostel
            data['capacity'] = whole(data['capacity'])
            if not data['capacity']: raise ValueError('Room capacity must be at least one.')
            val = data['room_type'].strip().casefold()
            data['room_type'] = {'wavulana':'boys','wasichana':'girls','mchanganyiko':'mixed'}.get(val,val)
        else:
            data['room'] = one(query(HostelRoom, hostel=hostel, room_number__iexact=data.pop('room_number'), is_active=True), 'Room')
    if kind == 'exam results':
        student = one(query(Student, admission_number__iexact=data.pop('admission_number'), status='active'), 'Student')
        year = one(query(AcademicYear, name__iexact=data.pop('academic_year_name')), 'Academic year')
        exam = one(query(Exam, name__iexact=data.pop('exam_name'), academic_year=year, class_level=student.class_level, is_active=True), 'Exam')
        if exam.status not in ('draft','open'): raise ValueError('Only draft or open exams can receive imported marks.')
        subject = one(query(Subject, code__iexact=data.pop('subject_code'), is_active=True), 'Subject code')
        if subject.class_levels.exists() and not subject.class_levels.filter(pk=exam.class_level_id,school_id=school.pk).exists():
            raise ValueError('Subject is not assigned to this exam class.')
        marks = money(data['marks'])
        if marks > Decimal('100'): raise ValueError('Marks must be between 0 and 100.')
        scales = list(query(GradeScale, is_active=True, min_score__lte=marks, max_score__gte=marks)[:2])
        if len(scales)!=1: raise ValueError('Configure exactly one matching grade scale for these marks.')
        grade = scales[0]
        data.update(student=student,exam=exam,subject=subject,marks=marks,grade=grade.grade,points=grade.points,remark=grade.remark)
    return {}

def identity(kind, qs, data, seen, norm):
    if kind=='drivers':
        key = norm(data['license_number']); matches = qs.filter(license_number__iexact=data['license_number'])
    elif kind=='transport routes':
        key = norm(data['name']); matches = qs.filter(name__iexact=data['name'])
    elif kind=='hostel rooms':
        key = (data['hostel'].pk,norm(data['room_number'])); matches = qs.filter(hostel=data['hostel'],room_number__iexact=data['room_number'])
    elif kind=='hostel beds':
        room = data['room']; key = (room.pk,norm(data['bed_number'])); matches = qs.filter(room=room,bed_number__iexact=data['bed_number'])
        if not matches.exists() and key not in seen:
            pending = sum(isinstance(k,tuple) and k[0]==room.pk for k in seen)
            if qs.filter(room=room).count()+pending >= room.capacity: raise ValueError('Room capacity would be exceeded.')
    else:
        key = (data['exam'].pk,data['student'].pk,data['subject'].pk)
        matches = qs.filter(exam=data['exam'],student=data['student'],subject=data['subject'])
    if key in seen: raise ValueError('Repeated identifier in this file; keep one row per record.')
    existing = list(matches[:2])
    if len(existing)>1: raise ValueError('Existing identifier is ambiguous.')
    if existing:
        # Do not silently ignore a conflicting score or driver identity.
        obj=existing[0]
        if kind=='exam results' and obj.marks!=data['marks']: raise ValueError('Existing marks differ; use the authorized result correction workflow.')
        if kind=='drivers' and (norm(obj.full_name)!=norm(data['full_name']) or obj.phone!=data['phone']): raise ValueError('License number already exists with different contact details.')
    return key, bool(existing)
