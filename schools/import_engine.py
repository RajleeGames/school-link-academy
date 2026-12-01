"""Phase 21: bounded, tenant-scoped, spreadsheet import with controlled profile updates."""
import csv
import hashlib
import io
import json
import re
import unicodedata
import zipfile
from datetime import date, datetime
from decimal import Decimal

from django.core.exceptions import ValidationError
from openpyxl import Workbook, load_workbook

from academics.models import ClassLevel, Stream, Subject
from staff.models import StaffProfile
from students.models import ParentGuardian, Student
from .models import SchoolBranch
from .platform_services import enforced_school_plan
from .tenancy import current_school_id, in_school_request
from . import operational_import as operational
from .import_file_guard import validate_package

MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 2000
MAX_COLS = 80
MAX_CELL = 2000

# (model, permission, columns, required columns, stable identity fields)
SPECS = {
    'branches': (SchoolBranch, 'school.branches.manage', 'code name phone email address manager_name', 'code name', 'code'),
    'classes': (ClassLevel, 'academics.manage', 'name level_type order', 'name level_type', 'name'),
    'streams': (Stream, 'academics.manage', 'class_name name capacity', 'class_name name', 'class_name name'),
    'subjects': (Subject, 'subjects.manage', 'code name subject_type', 'code name', 'code'),
    'parents': (ParentGuardian, 'parents.manage', 'full_name phone relationship alternative_phone email address occupation', 'full_name phone', 'full_name phone'),
    'staff': (StaffProfile, 'staff.manage', 'staff_id first_name middle_name last_name full_name gender role phone alternative_phone email date_of_birth employment_date qualification address status', 'staff_id gender role phone', 'staff_id'),
    'students': (Student, 'students.manage', 'admission_number first_name middle_name last_name full_name gender class_name stream_name parent_name parent_phone date_of_birth admission_date boarding_status previous_school address status', 'admission_number gender class_name parent_name parent_phone', 'admission_number'),
}
ALIASES = {
    'full_name': 'name|student name|pupil name|staff name|parent full name|guardian name|jina|majina|jina kamili|jina la mwanafunzi|jina la mzazi',
    'first_name': 'first name|given name|jina la kwanza', 'middle_name': 'middle name|jina la kati', 'last_name': 'surname|family name|last name|jina la mwisho',
    'admission_number': 'admission no|adm no|adm number|reg no|registration number|student id|student number|namba ya usajili',
    'staff_id': 'staff no|employee id|employee number|staff number|namba ya mfanyakazi',
    'class_name': 'class|class level|grade|darasa|form', 'stream_name': 'stream|mkondo',
    'parent_name': 'parent|guardian|mzazi|mlezi|guardian name|parent full name|jina la mzazi',
    'parent_phone': 'parent mobile|guardian phone|simu ya mzazi|simu ya mlezi|parent phone number',
    'phone': 'mobile|telephone|phone number|contact number|simu|namba ya simu', 'alternative_phone': 'other phone|alternate phone|simu nyingine',
    'gender': 'sex|jinsia', 'date_of_birth': 'dob|birth date|tarehe ya kuzaliwa', 'admission_date': 'date admitted|tarehe ya kujiunga',
    'name': 'jina|class name|stream name|subject name|branch name|darasa|mkondo|somo|tawi',
    'code': 'subject code|branch code|kodi', 'role': 'position|job title|wadhifa', 'level_type': 'level|school level|ngazi',
    'relationship': 'relation|uhusiano', 'email': 'email address|barua pepe', 'address': 'anwani|makazi',
    'status': 'hali', 'boarding_status': 'boarding|day boarding', 'subject_type': 'type|aina ya somo', 'order': 'sort order|mpangilio',
}


SPECS.update(operational.SPECS)
ALIASES.update(operational.ALIASES)


def norm(value):
    return ' '.join(unicodedata.normalize('NFKC', str(value)).strip().casefold().split())


def heading(value):
    return re.sub(r'[^\w]+', ' ', norm(value).replace('_', ' ')).strip()


def phone(value):
    value = re.sub(r'[\s().-]', '', value)
    if re.fullmatch(r'0[1-9]\d{8}', value):
        value = '+255' + value[1:]
    elif re.fullmatch(r'255\d{9}', value):
        value = '+' + value
    elif re.fullmatch(r'[67]\d{8}', value):
        value = '+255' + value
    if not re.fullmatch(r'\+[1-9]\d{7,14}', value):
        raise ValueError('Enter a valid phone number with country code (e.g. +255...).')
    return value


def safe_phone(value):
    try:
        return phone(value)
    except ValueError:
        return None


def cell(value):
    if value is None:
        return ''
    if isinstance(value, (date, datetime)):
        value = value.date().isoformat() if isinstance(value, datetime) else value.isoformat()
    elif isinstance(value, float) and value.is_integer():
        value = str(int(value))
    value = str(value).strip()
    if value.startswith('='):
        raise ValueError('Replace formulas with their values before importing.')
    if len(value) > MAX_CELL:
        raise ValueError('A cell exceeds the maximum length.')
    return value


def read_file(upload, sheet_index=0, *, discover_kind=None):
    if upload is None or upload.size > MAX_BYTES:
        raise ValueError('Choose an Excel or CSV file no larger than 5 MB.')
    raw = upload.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError('File exceeds 5 MB.')
    ext = upload.name.lower().rsplit('.', 1)[-1]
    sheets = ['CSV']
    if ext == 'csv':
        if sheet_index != 0:
            raise ValueError('CSV has only one worksheet.')
        content = raw.decode('utf-8-sig')
        try:
            dialect = csv.Sniffer().sniff(content[:8192], delimiters=',;\t')
        except csv.Error:
            dialect = csv.excel
        source = csv.reader(io.StringIO(content, newline=''), dialect)
        result = parse_rows(source)
        if discover_kind is not None:
            return worksheet_choices(discover_kind, [(0, 'CSV', result[0])])
    elif ext == 'xlsx':
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            validate_package(archive, MAX_ROWS + 1, MAX_COLS)
        book = load_workbook(io.BytesIO(raw), read_only=True, data_only=False, keep_links=False)
        try:
            sheets = book.sheetnames
            if discover_kind is not None:
                if len(sheets) > 100:
                    raise ValueError('Use a workbook with no more than 100 worksheets.')
                candidates = []
                for index, ws in enumerate(book.worksheets):
                    if ws.sheet_state != 'visible':
                        continue
                    headers = []
                    if (ws.max_column or 0) <= MAX_COLS and (ws.max_row or 0) <= MAX_ROWS + 1:
                        try:
                            ws.reset_dimensions()
                            row = next(ws.iter_rows(min_row=1, max_row=1, max_col=MAX_COLS + 1), ())
                            if not any(c.data_type in ('f', 'e') for c in row):
                                values = [cell(c.value) for c in row]
                                while values and not values[-1]:
                                    values.pop()
                                if values and len(values) <= MAX_COLS and all(values):
                                    headers = values
                        except ValueError:
                            pass
                    candidates.append((index, ws.title, headers))
                return worksheet_choices(discover_kind, candidates)
            if not 0 <= sheet_index < len(sheets):
                raise ValueError('Choose an existing worksheet.')
            ws = book.worksheets[sheet_index]
            if ws.sheet_state != 'visible':
                raise ValueError('Choose a visible worksheet.')
            if (ws.max_column or 0) > MAX_COLS or (ws.max_row or 0) > MAX_ROWS + 1:
                raise ValueError('Worksheet exceeds the row or column limit.')
            ws.reset_dimensions()
            def rows():
                for row in ws.iter_rows():
                    if any(c.data_type in ('f', 'e') for c in row):
                        raise ValueError('Replace spreadsheet formulas and error cells with their values before importing.')
                    yield [c.value for c in row]
            result = parse_rows(rows())
        finally:
            book.close()
    else:
        raise ValueError('Use .xlsx or UTF-8 .csv. Save legacy .xls files as .xlsx first.')
    return (*result, sheets, hashlib.sha256(raw).hexdigest())


def parse_rows(source):
    headers, records = None, []
    for n, row in enumerate(source, 1):
        if n > MAX_ROWS + 1 or len(row) > MAX_COLS:
            raise ValueError('Maximum 2,000 data rows and 80 columns per import.')
        values = [cell(v) for v in row]
        if not any(values):
            continue
        if headers is None:
            if n != 1:
                raise ValueError('Put the column headings in row 1.')
            headers = values
            while headers and not headers[-1]:
                headers.pop()
            if not headers or any(not v for v in headers):
                raise ValueError('Every used column needs a heading.')
            continue
        if any(values[len(headers):]):
            raise ValueError(f'Row {n} contains values without a heading.')
        records.append((n, (values + [''] * len(headers))[:len(headers)]))
    if not headers:
        raise ValueError('No headings found.')
    return headers, records


def suggest(kind, headers):
    fields = SPECS[kind][2].split()
    out, used = [], set()
    for h in headers:
        h = heading(h)
        exact = [f for f in fields if heading(f) == h]
        candidates = exact or [f for f in fields if h in {heading(a) for a in ALIASES.get(f, '').split('|')}]
        value = candidates[0] if len(candidates) == 1 and candidates[0] not in used else ''
        out.append(value)
        if value:
            used.add(value)
    return out


def validate_mapping(kind, headers, mapping):
    if not isinstance(mapping, list) or len(mapping) != len(headers) or any(not isinstance(x, str) for x in mapping):
        raise ValueError('Map each Excel column.')
    allowed = set(SPECS[kind][2].split())
    selected = [x for x in mapping if x]
    if set(selected) - allowed or len(set(selected)) != len(selected):
        raise ValueError('A destination field may be mapped only once.')
    missing = set(SPECS[kind][3].split()) - set(selected)
    if kind in ('staff', 'students'):
        if 'full_name' not in selected:
            missing |= {'first_name', 'last_name'} - set(selected)
        elif {'first_name', 'middle_name', 'last_name'} & set(selected):
            raise ValueError('Map either full name or separate name columns, not both.')
    if missing:
        raise ValueError('Map required fields: ' + ', '.join(sorted(missing)))


SHEET_ALIASES = {
    'students': {'student', 'students', 'pupils', 'wanafunzi'},
    'parents': {'parent', 'parents', 'guardians', 'wazazi', 'walezi'},
    'staff': {'staff', 'teachers', 'employees', 'walimu', 'wafanyakazi'},
    'classes': {'class', 'classes', 'madarasa'},
    'streams': {'stream', 'streams', 'mikondo'},
    'subjects': {'subject', 'subjects', 'masomo'},
    'branches': {'branch', 'branches', 'matawi'},
}


SHEET_ALIASES.update(operational.SHEET_ALIASES)


def worksheet_choices(kind, candidates):
    """Suggest only a unique, compatible visible sheet. Never guess ties."""
    options = []
    for index, name, headers in candidates:
        compatible = False
        if headers:
            try:
                validate_mapping(kind, headers, suggest(kind, headers))
                compatible = True
            except ValueError:
                pass
        options.append({'index': index, 'name': name, 'compatible': compatible})
    matching = [o for o in options if o['compatible']]
    named = [o for o in matching if heading(o['name']) in SHEET_ALIASES[kind]]
    selected = named[0] if len(named) == 1 else matching[0] if len(matching) == 1 else options[0] if len(options) == 1 else None
    return {'worksheets': options, 'suggested': selected['index'] if selected else None}


def template(kind):
    book = Workbook()
    ws = book.active
    ws.title = kind.title()
    fields = SPECS[kind][2].split()
    if kind in ('staff', 'students'):
        fields.remove('full_name')
    ws.append([f.replace('_', ' ').title() for f in fields])
    for i, field in enumerate(fields, 1):
        col = ws.cell(1, i).column_letter
        ws.column_dimensions[col].width = max(15, len(field) + 4)
        ws.column_dimensions[col].number_format = '@'
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def unique_match(queryset, label):
    matches = list(queryset[:2])
    if len(matches) != 1:
        raise ValueError(f'{label}: not found or ambiguous in this school.')
    return matches[0]


def names(data):
    full = data.pop('full_name', '')
    if not data.get('first_name') and not data.get('last_name') and full:
        parts = full.split()
        if len(parts) < 2:
            raise ValueError('A full name needs at least two parts; map first and last name explicitly.')
        data.update(first_name=parts[0], middle_name=' '.join(parts[1:-1]), last_name=parts[-1])
    if not data.get('first_name') or not data.get('last_name'):
        raise ValueError('First and last names are required.')


CHOICES = {
    'gender': {'m':'male','f':'female','mwanaume':'male','mvulana':'male','me':'male','mwanamke':'female','msichana':'female','ke':'female'},
    'relationship': {'baba':'father','mama':'mother','mzazi':'guardian','mlezi':'guardian'},
    'level_type': {'msingi':'primary','sekondari':'secondary','advanced secondary':'advanced'},
    'boarding_status': {'day student':'day','boarding student':'boarding','kutwa':'day','bweni':'boarding'},
    'role': {'mwalimu':'teacher','mwalimu mkuu':'head_teacher','bursar':'accountant','receptionist':'secretary'},
    'status': {'hai':'active','active':'active'},
}


UPDATE_FIELDS = {
    'students': {'first_name', 'middle_name', 'last_name', 'gender', 'date_of_birth', 'previous_school', 'address', 'admission_date'},
    'staff': {'first_name', 'middle_name', 'last_name', 'gender', 'date_of_birth', 'qualification', 'address', 'employment_date'},
}
MODES = {'create', 'update', 'upsert'}


def snapshot(obj):
    return {f.attname: str(getattr(obj, f.attname)) for f in obj._meta.concrete_fields
            if not getattr(f, 'auto_now', False) and not getattr(f, 'auto_now_add', False)}


def plan(kind, school, headers, records, mapping, mode='create', *, lock=False):
    if mode not in MODES or (mode != 'create' and kind not in UPDATE_FIELDS):
        raise ValueError('Updates are currently available only for students and staff.')
    if not in_school_request() or current_school_id() != school.pk:
        raise ValueError('Select an authorized school first.')
    if not operational.allowed(school, kind):
        raise ValueError('This module is not available on your plan.')
    validate_mapping(kind, headers, mapping)
    model = SPECS[kind][0]
    qs = model.objects.filter(school_id=school.pk)
    guardian_index = {}
    if kind in ('students', 'parents'):
        for g in ParentGuardian.objects.filter(school_id=school.pk).iterator():
            key = (norm(g.full_name), safe_phone(g.phone))
            guardian_index.setdefault(key, []).append(g)
    seen, objects, results = set(), [], []
    seen_opening_refs = set()
    for n, cells in records:
        data = {field: value for field, value in zip(mapping, cells) if field and value != ''}
        label = data.get('admission_number') or data.get('staff_id') or data.get('full_name') or data.get('name') or data.get('code') or data.get('book_code') or data.get('item_code') or data.get('plate_number') or data.get('invoice_number') or ''
        guardian = ''
        try:
            missing = [f for f in SPECS[kind][3].split() if not data.get(f)]
            if missing:
                raise ValueError('Required: ' + ', '.join(missing))
            if kind in ('staff','students'):
                names(data)
            for field in ('phone','alternative_phone','parent_phone'):
                if field in data:
                    data[field] = phone(data[field])
            for field in ('date_of_birth','admission_date','employment_date','invoice_date','payment_date','start_date','check_in_date'):
                if field in data:
                    try:
                        data[field] = (datetime.strptime(data[field], '%d/%m/%Y').date() if re.fullmatch(r'\d{1,2}/\d{1,2}/\d{4}', data[field]) else date.fromisoformat(data[field]))
                    except ValueError:
                        raise ValueError(f'{field}: use YYYY-MM-DD, DD/MM/YYYY or an Excel date cell.')
            for field in list(data):
                if field in CHOICES or field == 'subject_type':
                    val = norm(data[field])
                    model_choices = {norm(label): key for key, label in model._meta.get_field(field).flatchoices}
                    data[field] = CHOICES.get(field, {}).get(val, model_choices.get(val, val.replace(' ', '_')))
            if kind in ('staff','students'):
                label += ' · ' + ' '.join(data[f] for f in ('first_name','middle_name','last_name') if data.get(f))
            if kind in ('streams','students'):
                cl = unique_match(ClassLevel.objects.filter(school_id=school.pk, name__iexact=data.pop('class_name'), is_active=True), 'Class')
                data['class_level'] = cl
                if kind == 'students':
                    label += ' · ' + cl.name
            if kind == 'students':
                if data.get('stream_name'):
                    data['stream'] = unique_match(Stream.objects.filter(school_id=school.pk, class_level=cl, name__iexact=data.pop('stream_name'), is_active=True), 'Stream')
                    label += ' / ' + data['stream'].name
                matches = guardian_index.get((norm(data.pop('parent_name')), data.pop('parent_phone')), [])
                if len(matches) != 1:
                    raise ValueError('Guardian name and phone must match exactly one existing guardian in this school. Import guardians first.')
                data['parent_guardian'] = matches[0]
                guardian = f'{matches[0].full_name} · #{matches[0].pk} · ••••{data["parent_guardian"].phone[-4:]}'
            extra = (operational.recon.prepare(kind, school, data, lock=lock) if kind in operational.recon.SPECS
                     else operational.advanced.prepare(kind, school, data, lock=lock) if kind in operational.advanced.SPECS
                     else operational.prepare(kind, school, data) if kind in operational.SPECS else {})
            if kind in operational.recon.SPECS:
                key, exists = operational.recon.identity(kind, qs, data, seen, norm, objects, extra)
                if kind == 'historical payments':
                    label = f"{data['receipt_number']} · {data['invoice'].invoice_number} · {data['invoice'].student.admission_number} · {data['payment_date']} · {data['amount']:,.2f} {school.currency} · {data['method']}"
                elif kind == 'transport assignments':
                    label = f"{data['student'].admission_number} · {data['route'].name} · {data['start_date']}"
                else:
                    label = f"{data['student'].admission_number} · {data['bed']} · {data['check_in_date']}"
            elif kind in operational.advanced.SPECS:
                key, exists = operational.advanced.identity(kind, qs, data, seen, norm)
                if kind == 'exam results':
                    label = f"{data['student'].admission_number} · {data['exam'].name} · {data['subject'].code} · {data['marks']} ({data['grade']})"
                elif kind == 'hostel rooms':
                    label = f"{data['hostel'].name} · {data['room_number']}"
                elif kind == 'hostel beds':
                    label = f"{data['room']} · {data['bed_number']}"
                elif kind == 'drivers':
                    label = f"{data['license_number']} · {data['full_name']}"
            elif kind == 'opening balances':
                ref_key = norm(data['invoice_number'])
                if ref_key in seen_opening_refs:
                    raise ValueError('Repeated opening invoice reference in this file.')
                seen_opening_refs.add(ref_key)
                label += f" · {data['student'].admission_number} · {data['academic_year'].name} · {data['total_amount']:,.2f} {school.currency}"
                key, exists = operational.check_opening(school, data, extra, seen)
            elif kind == 'parents':
                key = (norm(data['full_name']), data['phone'])
                exists = bool(guardian_index.get(key))
            elif kind == 'streams':
                key = (cl.pk, norm(data['name']))
                exists = qs.filter(class_level=cl,name__iexact=data['name']).exists()
            else:
                field = SPECS[kind][4]
                key = norm(data[field]); exists = qs.filter(**{field+'__iexact':data[field]}).exists()
            if mode != 'create':
                if key in seen:
                    raise ValueError('Repeated identifier in this file; keep one row per record.')
                seen.add(key)
                matches = qs.filter(**{field + '__iexact': data[field]})
                if lock:
                    matches = matches.select_for_update()
                matches = list(matches[:2])
                if len(matches) > 1:
                    raise ValueError('Identifier is ambiguous in this school.')
                if matches:
                    obj = matches[0]
                    before = snapshot(obj)
                    changes = []
                    for name, value in data.items():
                        if name == field or value == '':
                            continue
                        old = getattr(obj, name)
                        if name in UPDATE_FIELDS[kind]:
                            if old != value:
                                changes.append({'field': name, 'before': str(old if old is not None else ''), 'after': str(value)})
                                setattr(obj, name, value)
                        elif name in ('phone', 'alternative_phone'):
                            if safe_phone(old) != safe_phone(value):
                                raise ValueError('Contact changes must be made in the existing profile form.')
                        elif old != value:
                            raise ValueError(f'{name}: protected field differs. Use the existing school workflow to change it.')
                    if not changes:
                        results.append({'row':n,'label':label,'state':'duplicate','message':'No changes needed.','guardian':guardian})
                        continue
                    obj.full_clean()
                    obj._import_before = before
                    obj._import_fields = [c['field'] for c in changes]
                    objects.append(obj)
                    results.append({'row':n,'label':label,'state':'update','message':'Profile update','guardian':guardian,'changes':changes})
                    continue
                if mode == 'update':
                    raise ValueError('No existing record with this identifier in the selected school.')
            if exists or (mode == 'create' and key in seen):
                results.append({'row':n,'label':label,'state':'duplicate','message':'Existing or repeated record; not changed.','guardian':guardian})
                continue
            obj = model(school=school, **data)
            obj.full_clean()
            if extra: obj._operational_extra = extra
            seen.add(key)
            objects.append(obj)
            detail = ''
            if kind == 'historical payments': detail = f"Remaining invoice balance after this row: {extra['balance_after_batch_row']} {school.currency}"
            elif kind == 'transport assignments': detail = 'New active transport assignment; no fee invoice created.'
            elif kind == 'hostel allocations': detail = 'New active allocation; bed will be marked occupied.'
            elif kind == 'inventory items': detail = f'Opening stock: {obj.quantity} {obj.unit}'
            elif kind == 'books': detail = f'{obj.total_copies} copies, all initially available'
            elif kind == 'opening balances': detail = 'New historical opening invoice; no payment recorded.'
            results.append({'row':n,'label':label,'state':'ready','message':detail,'guardian':guardian})
        except (ValueError, ValidationError) as exc:
            message = '; '.join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
            results.append({'row':n,'label':label,'state':'invalid','message':message,'guardian':guardian})
    capacity_kind = {'students':'student','staff':'staff','branches':'branch'}.get(kind)
    subplan = enforced_school_plan(school)
    if capacity_kind and subplan:
        limit = getattr(subplan, capacity_kind + '_limit', None)
        if limit is not None:
            active = {'is_active':True} if kind == 'branches' else {'status':'active'}
            count = qs.filter(**active).count()
            new = sum(obj.pk is None and all(getattr(obj,k)==v for k,v in active.items()) for obj in objects)
            if new and count + new > limit:
                raise ValueError(f'Import exceeds the active {capacity_kind} subscription limit ({limit}).')
    # Bind confirmation to resolved foreign keys, normalized values and outcomes.
    fingerprint = []
    for obj in objects:
        fingerprint.append({'before': getattr(obj, '_import_before', None), 'after': snapshot(obj), 'operational': getattr(obj, '_operational_extra', {})})
    digest = hashlib.sha256(json.dumps([results,fingerprint],sort_keys=True).encode()).hexdigest()
    return objects, results, digest
