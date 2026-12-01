"""No raw spreadsheets are retained on the server after the request."""
import csv
import json
import logging
import zipfile
from xml.etree.ElementTree import ParseError
from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_POST
from openpyxl.utils.exceptions import InvalidFileException
from accounts.permissions import user_has_permission
from audit.models import AuditLog
from . import import_engine as engine
from .models import SchoolProfile
from .platform_services import subscription_access, subscription_rules_enforced, feature_enabled
from .import_exports import build_report, FIELDS as EXPORT_FIELDS
from .tenancy import current_school_id, in_school_request

SALT = 'schoollink-import-preview-v2'
logger = logging.getLogger(__name__)


def school_for(request):
    school = getattr(request, 'school', None)
    if not school or not in_school_request() or current_school_id() != school.pk:
        raise PermissionDenied('Select a school first.')
    return school


def check_page_school(school, supplied):
    # The selected school comes only from middleware; the posted ID is a
    # stale-tab check, never an authorization or ownership selector.
    if supplied != str(school.pk):
        raise PermissionDenied('School changed. Reopen Data Import before continuing.')


def permitted(request, kind):
    return (kind in engine.SPECS and engine.operational.allowed(school_for(request), kind)
            and user_has_permission(request.user, engine.SPECS[kind][1]))


def check_kind(request, kind):
    school = school_for(request)
    if not permitted(request, kind):
        raise PermissionDenied('You do not have permission for this import.')
    return school


@login_required
@require_GET
@never_cache
def home(request):
    school = school_for(request)
    kinds = [k for k in engine.SPECS if permitted(request,k)]
    if not kinds:
        raise PermissionDenied
    history = AuditLog.objects.filter(school_id=school.pk, app_label='data_import', action='create', model_name__in=kinds).select_related('user')[:50]
    history_kind = request.GET.get('history_kind', '')
    if history_kind in kinds:
        history = AuditLog.objects.filter(school_id=school.pk, app_label='data_import', action='create', model_name=history_kind).select_related('user')[:50]
    requested_kind = request.GET.get('kind', '')
    # A shortcut can preselect only a kind permitted for the current school/user.
    selected_kind = requested_kind if requested_kind in kinds else kinds[0]
    return_routes = {'students': 'student_list', 'parents': 'parent_list', 'staff': 'staff_list', 'branches': 'school_branch_list', 'classes': 'class_level_list', 'streams': 'stream_list', 'subjects': 'subject_list', 'book categories': 'book_category_list', 'books': 'book_list', 'inventory categories': 'inventory_category_list', 'inventory items': 'inventory_item_list', 'vehicles': 'vehicle_list', 'hostels': 'hostel_list', 'fee categories': 'fee_category_list', 'opening balances': 'invoice_list', 'drivers': 'driver_list', 'transport routes': 'transport_route_list', 'hostel rooms': 'hostel_room_list', 'hostel beds': 'hostel_bed_list', 'exam results': 'result_list', 'historical payments': 'payment_list', 'transport assignments': 'transport_assignment_list', 'hostel allocations': 'boarding_allocation_list'}
    return_route = return_routes.get(requested_kind) if requested_kind in kinds else None
    return render(request,'schools/import_center.html', {
        'kinds': kinds, 'history': history, 'selected_kind': selected_kind,
        'import_return_route': return_route,
        'history_kind': history_kind if history_kind in kinds else '',
        'export_kinds': [k for k in kinds if k in EXPORT_FIELDS] if feature_enabled(school, 'advanced_reports') else [],
    })


@login_required
@require_GET
@never_cache
def download(request, kind):
    school = check_kind(request,kind)
    if request.GET.get('export') == 'records':
        check_page_school(school, request.GET.get('page_school'))
        if kind not in EXPORT_FIELDS or not feature_enabled(school, 'advanced_reports'):
            raise PermissionDenied('Records export is not available for this plan or module.')
        try:
            data, count = build_report(kind, school)
        except ValueError as exc:
            return HttpResponse(str(exc), status=400, content_type='text/plain')
        AuditLog.objects.create(school=school,user=request.user,action='export',app_label='data_import',model_name=kind,object_repr=kind,message='Records spreadsheet export',new_values={'count':count})
        response = HttpResponse(data, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        response['Content-Disposition'] = f'attachment; filename="{kind}-records-report.xlsx"'
        return response
    response = HttpResponse(engine.template(kind), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="{kind}.xlsx"'
    return response


def payload_error(message, status=400):
    return JsonResponse({'error':str(message)},status=status)


@login_required
@require_POST
@csrf_protect
@never_cache
def process(request):
    kind = request.POST.get('kind','')
    school = check_kind(request,kind)
    if request.POST.get('page_school') != str(school.pk):
        return payload_error('School changed. Reopen Data Import before continuing.',409)
    action = request.POST.get('action','')
    if action not in ('discover','inspect','preview','commit'):
        return payload_error('Invalid action.')
    if subscription_rules_enforced(school) and subscription_access(school)['state']=='read_only':
        return payload_error('Your subscription is read-only.',403)
    try:
        if action == 'discover':
            return JsonResponse(engine.read_file(request.FILES.get('file'), discover_kind=kind))
        sheet = int(request.POST.get('sheet','0'))
        if sheet < 0 or sheet > 1000:
            raise ValueError('Invalid worksheet number.')
        headers, records, sheets, file_hash = engine.read_file(request.FILES.get('file'),sheet)
        if action == 'inspect':
            suggested = engine.suggest(kind,headers)
            compatible = True
            try:
                engine.validate_mapping(kind,headers,suggested)
            except ValueError:
                compatible = False
            return JsonResponse({'headers':headers,'mapping':suggested,'fields':engine.SPECS[kind][2].split(),'required':engine.SPECS[kind][3].split(),'sheets':sheets,'total':len(records),'compatible':compatible})
        mapping = json.loads(request.POST.get('mapping','[]'))
        mode = request.POST.get('mode', 'create')
        def state(current_school, lock=False):
            return engine.plan(kind,current_school,headers,records,mapping,mode,lock=lock)
        def counts(results):
            return {k:sum(r['state']==k for r in results) for k in ('ready','update','duplicate','invalid')}
        binding = {'user':request.user.pk,'school':school.pk,'kind':kind,'sheet':sheet,'file':file_hash,'mapping':mapping,'mode':mode}
        if action == 'preview':
            objs, results, digest = state(school)
            summary = counts(results)
            token = signing.dumps({**binding,'digest':digest},salt=SALT) if (summary['ready'] or summary['update']) and not summary['invalid'] else ''
            return JsonResponse({'rows':results,'counts':summary,'token':token})
        if request.POST.get('confirmed') != 'yes':
            return payload_error('Review and confirm the preview before importing.')
        try:
            approved = signing.loads(request.POST.get('token',''),salt=SALT,max_age=900)
        except signing.BadSignature:
            return payload_error('Preview expired or invalid. Preview the file again.')
        if not isinstance(approved,dict) or any(approved.get(k)!=v for k,v in binding.items()):
            return payload_error('The file, mapping, school or user changed. Preview again.')
        with transaction.atomic():
            locked_school = SchoolProfile.objects.select_for_update().get(pk=school.pk)
            if subscription_rules_enforced(locked_school) and subscription_access(locked_school)['state']=='read_only':
                return payload_error('Your subscription is read-only.',403)
            if not engine.operational.allowed(locked_school, kind):
                return payload_error('This module is no longer available on your plan.',403)
            objs, results, digest = state(locked_school, lock=True)
            summary = counts(results)
            if digest != approved.get('digest') or summary['invalid'] or not objs:
                return payload_error('Records changed since the preview. Preview again.',409)
            for obj in objs:
                if hasattr(obj, '_import_fields'):
                    obj.save(update_fields=[*obj._import_fields, 'updated_at'])
                else:
                    engine.operational.persist(obj, kind)
            # Store aggregate counts only: no uploaded names, phone numbers or file content.
            AuditLog.objects.create(school=school,user=request.user,action='create',app_label='data_import',model_name=kind,
                object_repr=kind, message='Spreadsheet import', new_values={'created':summary['ready'],'updated':summary['update'],'duplicates':summary['duplicate'], **({'payment_total':str(sum(o.amount for o in objs)), 'currency':school.currency} if kind=='historical payments' else {})})
        return JsonResponse({'created':summary['ready'],'updated':summary['update'],'duplicates':summary['duplicate']})
    except (ValueError, ValidationError, UnicodeError, zipfile.BadZipFile, InvalidFileException, ParseError, KeyError, TypeError, csv.Error) as exc:
        # Validation messages do not get persisted in logs. Unexpected parse exceptions get a generic message.
        if isinstance(exc, ValidationError):
            return payload_error('; '.join(exc.messages))
        if isinstance(exc, ValueError) and not isinstance(exc, UnicodeError):
            return payload_error(str(exc)[:500])
        return payload_error('Cannot read this spreadsheet. Save it as a plain .xlsx or UTF-8 .csv file.')
    except DatabaseError:
        logger.warning('Import transaction rejected by database (school=%s, module=%s)',school.pk,kind)
        return payload_error('Import rolled back. No rows were saved. Check the preview and try again.',409)


