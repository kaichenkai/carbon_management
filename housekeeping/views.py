import json
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from io import BytesIO
from urllib.parse import quote

import pandas as pd
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Sum
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone, translation
from django.utils.encoding import force_str
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy as _lazy
from django.views.decorators.http import require_POST

from .models import MonthlyRecord, MonthlyReport, RoomItem, RoomModelItem, RoomType


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _lang_filename(zh_name, en_name):
    lang = translation.get_language()
    return zh_name if lang and lang.startswith('zh') else en_name


def _excel_response(df, sheet_name, zh_name, en_name):
    output = BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name=sheet_name)
    output.seek(0)
    response = HttpResponse(
        output.read(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    filename = _lang_filename(zh_name, en_name)
    response['Content-Disposition'] = f"attachment; filename*=UTF-8''{quote(filename)}"
    return response


def room_type_baselines():
    """Theoretical baseline (kg CO2e per standard cleaning) per active room type."""
    category_labels = dict(RoomItem.CATEGORY_CHOICES)
    all_items = list(RoomItem.objects.filter(is_active=True))
    line_map = {(l.item_id, l.room_type_id): l for l in RoomModelItem.objects.select_related('item')}
    baselines = []
    for rt in RoomType.objects.filter(is_active=True).order_by('id').prefetch_related('model_items__item'):
        total = 0
        missing = 0
        pending = 0
        cat_sums = defaultdict(float)
        for item in all_items:
            line = line_map.get((item.id, rt.id))
            if line is None or line.standard_quantity is None or (
                    item.method == 'amortized' and line.amortization_count is None):
                pending += 1
        for line in rt.model_items.all():
            e = line.emission()
            total += e
            cat_sums[line.item.category] += e
            if not line.item.coefficient:
                missing += 1
        cat_share = []
        for cat_key, _ in RoomItem.CATEGORY_CHOICES:
            val = cat_sums.get(cat_key, 0)
            cat_share.append({
                'label': force_str(category_labels.get(cat_key, cat_key)),
                'value': round(val, 4),
                'pct': round(val / total * 100) if total else 0,
            })
        baselines.append({
            'room_type': rt,
            'baseline': total,
            'missing_count': missing,
            'pending_count': pending,
            'complete': missing == 0 and pending == 0,
            'item_count': rt.model_items.count(),
            'cat_share': cat_share,
        })
    return baselines


def _months_in_period(year, period):
    """Return list of months for the given period selector."""
    if period == 'all':
        return list(range(1, 13))
    if period.startswith('q'):
        q = int(period[1])
        return list(range((q - 1) * 3 + 1, (q - 1) * 3 + 4))
    try:
        return [int(period)]
    except ValueError:
        return list(range(1, 13))


def _period_label(year, period):
    if period == 'all':
        return f'{year}{_("年全年")}'
    if period.startswith('q'):
        return f'{year}{_("年 Q")}{period[1]}'
    return _('%(y)s年 %(m)s月') % {'y': year, 'm': period}


# ---------------------------------------------------------------------------
# Dashboard  客房碳排看板
# ---------------------------------------------------------------------------

@login_required
def dashboard(request):
    year = int(request.GET.get('year', timezone.now().year))
    period = request.GET.get('period', 'all')
    months = _months_in_period(year, period)

    reports = MonthlyReport.objects.filter(year=year, month__in=months).prefetch_related('records__item')
    confirmed = [r for r in reports if r.status == 'confirmed']

    total_emission = float(sum(r.total_emission for r in confirmed))
    confirmed_count = len(confirmed)
    monthly_avg = total_emission / confirmed_count if confirmed_count else 0

    # Monthly trend (confirmed months only)
    month_map = {r.month: float(r.total_emission) for r in confirmed}
    trend_labels = [_('%(m)s月') % {'m': m} for m in months]
    trend_values = [round(month_map[m], 2) if m in month_map else None for m in months]

    # Accounting stat cards — switch content by period like the prototype:
    # annual view: 年度总排放/月均排放/已确认月份; month view: 月度排放/季度累计/年度累计
    sel_month = int(period) if period.isdigit() else None
    if sel_month:
        quarter_num = (sel_month - 1) // 3 + 1
        quarter_months = range(quarter_num * 3 - 2, quarter_num * 3 + 1)
        all_confirmed = MonthlyReport.objects.filter(year=year, status='confirmed')
        month_map_all = {r.month: float(r.total_emission) for r in all_confirmed}
        stat_cards = [
            {'label': _('月度排放'), 'value': round(total_emission, 2), 'unit': 'kg CO₂e',
             'icon': 'trend', 'sub': _('%(y)s年%(m)s月') % {'y': year, 'm': sel_month}},
            {'label': _('季度累计'), 'value': round(sum(month_map_all.get(m, 0) for m in quarter_months), 2), 'unit': 'kg CO₂e',
             'icon': 'cal', 'sub': _('第%(q)s季度') % {'q': quarter_num}},
            {'label': _('年度累计'), 'value': round(sum(month_map_all.values()), 2), 'unit': 'kg CO₂e',
             'icon': 'boxes', 'sub': _('已确认 %(d)s/12 个月') % {'d': all_confirmed.count()}},
        ]
    else:
        stat_cards = [
            {'label': _('年度总排放'), 'value': round(total_emission, 2), 'unit': 'kg CO₂e',
             'icon': 'trend', 'sub': _period_label(year, period) if period.startswith('q') else _('%(y)s年 全年') % {'y': year}},
            {'label': _('月均排放'), 'value': round(monthly_avg, 2), 'unit': 'kg CO₂e',
             'icon': 'cal', 'sub': _('按已确认 %(d)s 个月平均') % {'d': confirmed_count}},
            {'label': _('已确认月份'), 'value': confirmed_count, 'unit': _('个月'), 'icon': 'boxes',
             'sub': _('全年共 12 个月'), 'is_int': True},
        ]

    # Category share + stacked monthly trend + top items
    category_labels_map = dict(RoomItem.CATEGORY_CHOICES)
    cat_totals = defaultdict(float)
    cat_monthly = defaultdict(lambda: defaultdict(float))
    item_totals = defaultdict(float)
    for r in confirmed:
        for rec in r.records.all():
            cat_key = rec.item.category
            cat_totals[cat_key] += float(rec.emission)
            cat_monthly[cat_key][r.month] += float(rec.emission)
            item_totals[rec.item.name] += float(rec.emission)

    cat_labels = [force_str(category_labels_map.get(k, k)) for k in cat_totals]
    cat_values = [round(v, 2) for v in cat_totals.values()]

    stacked_datasets = []
    for cat_key, label in category_labels_map.items():
        if cat_key not in cat_totals:
            continue
        stacked_datasets.append({
            'label': force_str(label),
            'data': [round(cat_monthly[cat_key][m], 2) if m in cat_monthly[cat_key] else None for m in months],
        })

    top_items = sorted(item_totals.items(), key=lambda x: x[1], reverse=True)[:10]
    top_total = sum(v for _, v in top_items) or 1

    years = sorted(MonthlyReport.objects.values_list('year', flat=True).distinct(), reverse=True)
    current_year = timezone.now().year
    if current_year not in years:
        years.insert(0, current_year)

    context = {
        'year': year,
        'period': period,
        'period_label': _period_label(year, period),
        'years': years,
        'months_range': range(1, 13),
        'baselines': room_type_baselines(),
        'stat_cards': stat_cards,
        'trend_labels_json': json.dumps(trend_labels),
        'trend_values_json': json.dumps(trend_values),
        'cat_labels_json': json.dumps(cat_labels),
        'cat_values_json': json.dumps(cat_values),
        'stacked_datasets_json': json.dumps(stacked_datasets),
        'top_items': [
            {'name': n, 'value': round(v, 2), 'pct': round(v / top_total * 100),
             'bar_pct': round(v / (top_items[0][1] or 1) * 100)}
            for n, v in top_items
        ],
    }
    return render(request, 'housekeeping/dashboard.html', context)


@login_required
def dashboard_export(request):
    """Export dashboard summary for the selected year+period."""
    year = int(request.GET.get('year', timezone.now().year))
    period = request.GET.get('period', 'all')
    months = _months_in_period(year, period)

    reports = MonthlyReport.objects.filter(year=year, month__in=months).prefetch_related('records__item')
    confirmed = [r for r in reports if r.status == 'confirmed']

    # Category totals
    cat_totals = defaultdict(float)
    for r in confirmed:
        for rec in r.records.all():
            cat_totals[rec.item.category] += float(rec.emission)
    cat_labels = dict(RoomItem.CATEGORY_CHOICES)

    # Baseline sheet
    base_rows = [{
        _('房型'): b['room_type'].name,
        _('理论基准(kgCO2e/次)'): round(b['baseline'], 4),
        _('条目数'): b['item_count'],
        _('缺少系数项'): b['missing_count'],
    } for b in room_type_baselines()]

    month_rows = []
    for r in sorted(confirmed, key=lambda x: x.month):
        month_rows.append({
            _('月份'): f'{r.year}-{r.month:02d}',
            _('总排放(kgCO2e)'): float(r.total_emission),
            _('记录数'): r.records.count(),
        })
    cat_rows = [{
        _('类别'): force_str(cat_labels.get(k, k)),
        _('排放量(kgCO2e)'): round(v, 4),
    } for k, v in cat_totals.items()]

    output = BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        pd.DataFrame(base_rows).to_excel(writer, index=False, sheet_name=_('单房理论基准'))
        pd.DataFrame(month_rows).to_excel(writer, index=False, sheet_name=_('月度总排放'))
        pd.DataFrame(cat_rows).to_excel(writer, index=False, sheet_name=_('分类占比'))
    output.seek(0)
    response = HttpResponse(
        output.read(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    filename = _lang_filename(f'客房碳排汇总_{year}.xlsx', f'guestroom_summary_{year}.xlsx')
    response['Content-Disposition'] = f"attachment; filename*=UTF-8''{quote(filename)}"
    return response


# ---------------------------------------------------------------------------
# Coefficient library  系数库管理
# ---------------------------------------------------------------------------

@login_required
def item_list(request):
    qs = RoomItem.objects.all()
    q = request.GET.get('q', '').strip()
    category = request.GET.get('category', '')
    status = request.GET.get('status', '')

    if q:
        from django.db.models import Q
        qs = qs.filter(Q(code__icontains=q) | Q(name__icontains=q) | Q(name_en__icontains=q))
    if category:
        qs = qs.filter(category=category)
    if status == 'active':
        qs = qs.filter(is_active=True)
    elif status == 'inactive':
        qs = qs.filter(is_active=False)
    method = request.GET.get('method', '')
    if method:
        qs = qs.filter(method=method)

    return render(request, 'housekeeping/item_list.html', {
        'items': qs,
        'q': q,
        'category': category,
        'status': status,
        'method': method,
        'category_choices': RoomItem.CATEGORY_CHOICES,
        'method_choices': RoomItem.METHOD_CHOICES,
    })


@login_required
def item_create(request):
    if request.method == 'POST':
        try:
            RoomItem.objects.create(
                code=request.POST['code'].strip(),
                name=request.POST['name'].strip(),
                name_en=request.POST.get('name_en', '').strip(),
                category=request.POST['category'],
                unit=request.POST['unit'].strip(),
                coefficient=Decimal(request.POST['coefficient']),
                method=request.POST.get('method', 'direct'),
                is_active=request.POST.get('is_active') == 'on',
                special_note=request.POST.get('special_note', '').strip(),
            )
            messages.success(request, _('物品创建成功'))
            return redirect('housekeeping_item_list')
        except (InvalidOperation, KeyError):
            messages.error(request, _('参数格式错误'))
        except Exception as e:
            messages.error(request, str(e))
    return render(request, 'housekeeping/item_form.html', {
        'category_choices': RoomItem.CATEGORY_CHOICES,
        'method_choices': RoomItem.METHOD_CHOICES,
    })


@login_required
def item_edit(request, pk):
    item = get_object_or_404(RoomItem, pk=pk)
    if request.method == 'POST':
        try:
            item.code = request.POST['code'].strip()
            item.name = request.POST['name'].strip()
            item.name_en = request.POST.get('name_en', '').strip()
            item.category = request.POST['category']
            item.unit = request.POST['unit'].strip()
            item.coefficient = Decimal(request.POST['coefficient'])
            item.method = request.POST.get('method', 'direct')
            item.is_active = request.POST.get('is_active') == 'on'
            item.special_note = request.POST.get('special_note', '').strip()
            item.save()
            messages.success(request, _('物品更新成功'))
            return redirect('housekeeping_item_list')
        except (InvalidOperation, KeyError):
            messages.error(request, _('参数格式错误'))
        except Exception as e:
            messages.error(request, str(e))
    return render(request, 'housekeeping/item_form.html', {
        'item': item,
        'category_choices': RoomItem.CATEGORY_CHOICES,
        'method_choices': RoomItem.METHOD_CHOICES,
    })


@login_required
@require_POST
def item_toggle(request, pk):
    item = get_object_or_404(RoomItem, pk=pk)
    item.is_active = not item.is_active
    item.save(update_fields=['is_active', 'updated_at'])
    messages.success(request, _('已%(action)s：%(name)s') % {
        'action': _('启用') if item.is_active else _('停用'),
        'name': item.name,
    })
    return redirect('housekeeping_item_list')


@login_required
def item_export(request):
    data = [{
        _('物品编号'): i.code,
        _('名称'): i.name,
        _('名称(英文)'): i.name_en,
        _('类别'): i.get_category_display(),
        _('核算单位'): i.unit,
        _('默认系数'): float(i.coefficient),
        _('系数单位'): i.coefficient_unit,
        _('单房方式'): i.get_method_display(),
        _('状态'): _('启用') if i.is_active else _('停用'),
        _('特殊备注'): i.special_note,
    } for i in RoomItem.objects.all()]
    df = pd.DataFrame(data)
    return _excel_response(df, _('客房物品'), '客房物品系数.xlsx', 'room_items.xlsx')


@login_required
def item_template(request):
    df = pd.DataFrame([{
        _('物品编号'): 'AMEN-001',
        _('名称'): _('示例物品'),
        _('名称(英文)'): 'Sample item',
        _('类别'): _('客房补充品'),
        _('核算单位'): 'L',
        _('默认系数'): 1.8,
        _('单房方式'): _('直接消耗'),
        _('特殊备注'): '',
    }])
    return _excel_response(df, _('导入模板'), '客房物品导入模板.xlsx', 'room_items_template.xlsx')


@login_required
def item_import(request):
    if request.method == 'POST' and request.FILES.get('file'):
        try:
            df = pd.read_excel(request.FILES['file'], engine='openpyxl')
            # Map headers by position or name
            col_map = {}
            for col in df.columns:
                name = str(col).strip()
                if name in (_('物品编号'), '物品编号', 'code'):
                    col_map['code'] = col
                elif name in (_('名称'), '名称', 'name'):
                    col_map['name'] = col
                elif name in (_('名称(英文)'), 'name_en'):
                    col_map['name_en'] = col
                elif name in (_('类别'), 'category'):
                    col_map['category'] = col
                elif name in (_('核算单位'), 'unit'):
                    col_map['unit'] = col
                elif name in (_('默认系数'), 'coefficient'):
                    col_map['coefficient'] = col
                elif name in (_('单房方式'), 'method'):
                    col_map['method'] = col
                elif name in (_('特殊备注'), 'special_note'):
                    col_map['special_note'] = col

            cat_reverse = {force_str(v): k for k, v in RoomItem.CATEGORY_CHOICES}
            method_reverse = {force_str(v): k for k, v in RoomItem.METHOD_CHOICES}

            created = updated = errors = 0
            for idx, row in df.iterrows():
                try:
                    code = str(row[col_map['code']]).strip()
                    cat_name = str(row[col_map['category']]).strip()
                    category = cat_reverse.get(cat_name, cat_name if cat_name in dict(RoomItem.CATEGORY_CHOICES) else 'other')
                    method_name = str(row[col_map['method']]).strip() if 'method' in col_map else ''
                    method = method_reverse.get(method_name, 'direct')
                    defaults = {
                        'name': str(row[col_map['name']]).strip(),
                        'name_en': str(row[col_map['name_en']]).strip() if 'name_en' in col_map and pd.notna(row[col_map['name_en']]) else '',
                        'category': category,
                        'unit': str(row[col_map['unit']]).strip(),
                        'coefficient': Decimal(str(row[col_map['coefficient']])),
                        'method': method,
                        'special_note': str(row[col_map['special_note']]).strip() if 'special_note' in col_map and pd.notna(row[col_map['special_note']]) else '',
                    }
                    obj, is_created = RoomItem.objects.update_or_create(code=code, defaults=defaults)
                    created += is_created
                    updated += not is_created
                except Exception as e:
                    errors += 1
                    messages.warning(request, _('第 %(row)s 行导入失败：%(error)s') % {'row': idx + 2, 'error': e})
            messages.success(request, _('导入完成：新增 %(c)s 条，更新 %(u)s 条，失败 %(e)s 条') % {
                'c': created, 'u': updated, 'e': errors})
        except Exception as e:
            messages.error(request, _('导入失败：%(error)s') % {'error': e})
        return redirect('housekeeping_item_list')
    return render(request, 'housekeeping/item_import.html')


# ---------------------------------------------------------------------------
# Room standard model  客房标准模型
# ---------------------------------------------------------------------------

@login_required
@login_required
@require_POST
def room_model_cell_save(request):
    """Auto-save a single matrix cell on input blur (prototype behavior)."""
    try:
        data = json.loads(request.body)
    except ValueError:
        data = request.POST
    try:
        item_id, rt_id = int(data.get('item')), int(data.get('rt'))
    except (TypeError, ValueError):
        return JsonResponse({'ok': False}, status=400)
    line, created = RoomModelItem.objects.get_or_create(room_type_id=rt_id, item_id=item_id)
    def dec(v):
        if v in (None, ''):
            return None
        try:
            return Decimal(str(v))
        except InvalidOperation:
            return None
    if 'qty' in data:
        line.standard_quantity = dec(data.get('qty'))
    if 'amort' in data:
        line.amortization_count = dec(data.get('amort'))
    line.save()
    return JsonResponse({'ok': True})


@login_required
def room_model_baselines_json(request):
    """Live baseline data for refreshing the summary cards after cell edits."""
    data = []
    for b in room_type_baselines():
        data.append({
            'rt': b['room_type'].id,
            'baseline': round(b['baseline'], 4),
            'missing': b['missing_count'],
            'pending': b['pending_count'],
            'complete': b['complete'],
            'cat_share': [c['pct'] for c in b['cat_share']],
        })
    return JsonResponse(data, safe=False)


def room_model(request):
    if request.method == 'POST':
        # Each cell posted as qty_<item_id>_<room_type_id>, amort_<item_id>_<room_type_id>
        for key, value in request.POST.items():
            parts = key.split('_')
            if len(parts) != 3 or parts[0] not in ('qty', 'amort'):
                continue
            item_id, rt_id = int(parts[1]), int(parts[2])
            try:
                val = Decimal(value) if value.strip() != '' else None
            except InvalidOperation:
                continue
            line, created = RoomModelItem.objects.get_or_create(
                room_type_id=rt_id, item_id=item_id,
            )
            if parts[0] == 'qty':
                line.standard_quantity = val
            else:
                line.amortization_count = val
            line.save()
        messages.success(request, _('标准模型已保存'))
        return redirect('housekeeping_room_model')

    items = RoomItem.objects.filter(is_active=True)
    room_types = RoomType.objects.filter(is_active=True).prefetch_related('model_items')

    # Build matrix: item -> {room_type_id: line}
    line_map = {}
    for line in RoomModelItem.objects.select_related('item', 'room_type'):
        line_map[(line.item_id, line.room_type_id)] = line

    items_by_cat = defaultdict(list)
    for item in items:
        row = {'item': item, 'cells': []}
        for rt in room_types:
            line = line_map.get((item.id, rt.id))
            qty = float(line.standard_quantity) if line and line.standard_quantity is not None else None
            amort = float(line.amortization_count) if line and line.amortization_count is not None else None
            if qty is None:
                state = 'pending'
                emission = None
            elif item.method == 'amortized' and (amort is None):
                state = 'pending'
                emission = None
            elif item.method == 'amortized' and amort == 0:
                state = 'na'
                emission = None
            else:
                state = 'value'
                emission = round(line.emission(), 4) if line else round(
                    (qty / amort if item.method == 'amortized' else qty) * float(item.coefficient), 4)
            row['cells'].append({
                'room_type_id': rt.id,
                'qty': qty,
                'amort': amort,
                'state': state,
                'emission': emission,
            })
        items_by_cat[item.category].append(row)

    baselines = room_type_baselines()

    context = {
        'room_types': room_types,
        'baselines': baselines,
        'colspan': 2 + room_types.count() * 3,
        'items_by_cat': [
            {'key': k, 'label': force_str(dict(RoomItem.CATEGORY_CHOICES)[k]), 'rows': v}
            for k, v in items_by_cat.items()
        ],
    }
    return render(request, 'housekeeping/room_model.html', context)


# ---------------------------------------------------------------------------
# Monthly actual consumption  月度实际消耗
# ---------------------------------------------------------------------------

@login_required
def monthly(request):
    tab = request.GET.get('tab', 'entry')
    year = int(request.GET.get('year', timezone.now().year))
    month = int(request.GET.get('month', timezone.now().month))

    report, _created = MonthlyReport.objects.get_or_create(year=year, month=month)
    records = report.records.select_related('item').order_by('item__category', 'item__code')
    items = RoomItem.objects.filter(is_active=True)

    # Category breakdown for summary strip
    cat_totals = defaultdict(float)
    for rec in records:
        cat_totals[rec.item.category] += float(rec.emission)

    years = sorted(MonthlyReport.objects.values_list('year', flat=True).distinct(), reverse=True)
    current_year = timezone.now().year
    if current_year not in years:
        years.insert(0, current_year)

    # ---- Annual overview (年度总览) ----
    ov_category = request.GET.get('ov_category', '')
    ov_q = request.GET.get('ov_q', '').strip()
    ov_view = request.GET.get('view', 'emission')          # emission | quantity
    ov_quarter = request.GET.get('quarter', '') == '1'     # 季度合计列

    annual_reports = MonthlyReport.objects.filter(year=year).prefetch_related('records__item')
    report_map = {r.month: r for r in annual_reports}
    confirmed_months = {m for m, r in report_map.items() if r.status == 'confirmed'}
    now = timezone.now()
    month_status = {}
    for m in range(1, 13):
        if year > now.year or (year == now.year and m > now.month):
            month_status[m] = 'not_yet'
        elif m not in report_map:
            month_status[m] = 'not_recorded'
        else:
            month_status[m] = report_map[m].status

    # quarter confirmation counts
    quarter_stats = []
    for qi in range(4):
        qs = range(qi * 3 + 1, qi * 3 + 4)
        quarter_stats.append({
            'label': _('第%(q)s季度') % {'q': '一二三四'[qi]},
            'confirmed': sum(1 for m in qs if m in confirmed_months),
            'total': 3,
        })

    # item -> month -> (emission, quantity), confirmed months only
    item_month = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0]))
    item_has = defaultdict(set)
    for r in annual_reports:
        if r.status != 'confirmed':
            continue
        for rec in r.records.all():
            cell = item_month[rec.item_id][r.month]
            cell[0] += float(rec.emission)
            cell[1] += float(rec.quantity)
            item_has[rec.item_id].add(r.month)

    ov_items = RoomItem.objects.filter(is_active=True)
    if ov_category:
        ov_items = ov_items.filter(category=ov_category)
    if ov_q:
        from django.db.models import Q
        ov_items = ov_items.filter(Q(code__icontains=ov_q) | Q(name__icontains=ov_q) | Q(name_en__icontains=ov_q))

    val_idx = 0 if ov_view == 'emission' else 1
    annual_groups = []
    grand_month = [0.0] * 12
    grand_total = 0.0
    for cat_key, cat_label in RoomItem.CATEGORY_CHOICES:
        cat_item_list = [i for i in ov_items if i.category == cat_key]
        if not cat_item_list:
            continue
        rows = []
        cat_month = [0.0] * 12
        cat_has = [False] * 12
        for item in cat_item_list:
            vals = []
            total = 0.0
            for m in range(1, 13):
                ms = month_status[m]
                if ms != 'confirmed':
                    vals.append({'state': ms, 'v': None})
                elif m not in item_has[item.id]:
                    vals.append({'state': 'pending', 'v': None})
                else:
                    v = round(item_month[item.id][m][val_idx], 2)
                    vals.append({'state': 'value', 'v': v})
                    total += v
                    cat_month[m - 1] += v
                    cat_has[m - 1] = True
            qvals = []
            for qi in range(4):
                qs = range(qi * 3 + 1, qi * 3 + 4)
                if not any(m in confirmed_months for m in qs):
                    qvals.append({'state': 'na', 'v': None})
                else:
                    qvals.append({'state': 'value', 'v': round(sum(
                        vals[m - 1]['v'] or 0 for m in qs), 2)})
            rows.append({'item': item, 'vals': vals, 'qvals': qvals, 'total': round(total, 2)})
        cat_total = round(sum(cat_month), 2)
        cat_total = round(sum(cat_month), 2)
        annual_groups.append({
            'key': cat_key,
            'label': force_str(cat_label),
            'rows': rows,
            'month_cells': [
                {'state': 'value' if cat_has[i] else ('pending' if month_status[i + 1] == 'confirmed' else month_status[i + 1]),
                 'v': round(cat_month[i], 2)}
                for i in range(12)
            ],
            'qcells': [
                {'state': 'value' if any((qi * 3 + j) in confirmed_months for j in (1, 2, 3)) else 'na',
                 'v': round(sum(cat_month[qi * 3 + j - 1] for j in (1, 2, 3)), 2)}
                for qi in range(4)
            ],
            'total': cat_total,
        })
        for i in range(12):
            grand_month[i] += cat_month[i]
        grand_total += cat_total

    # Column layout: plain 12 months, or months interleaved with quarter totals
    status_labels = {
        'confirmed': _('已确认'), 'draft': _('待确认'),
        'not_recorded': _('未录入'), 'not_yet': _('未到期'),
    }

    def _month_header(m):
        return {'type': 'month', 'month': m, 'status': month_status[m],
                'status_label': status_labels[month_status[m]]}

    if ov_quarter:
        col_headers = []
        for qi in range(4):
            for m in range(qi * 3 + 1, qi * 3 + 4):
                col_headers.append(_month_header(m))
            col_headers.append({'type': 'quarter', 'quarter': qi + 1})
    else:
        col_headers = [_month_header(m) for m in range(1, 13)]

    def _interleave(vals, qvals):
        if not ov_quarter:
            return vals
        cells = []
        for qi in range(4):
            cells.extend(vals[qi * 3:qi * 3 + 3])
            cells.append(qvals[qi])
        return cells

    for g in annual_groups:
        g['cells'] = _interleave(g['month_cells'], g['qcells'])
        for r in g['rows']:
            r['cells'] = _interleave(r['vals'], r['qvals'])
    grand_month_cells = [
        {'state': 'value' if month_status[i + 1] == 'confirmed' else month_status[i + 1],
         'v': round(grand_month[i], 2)}
        for i in range(12)
    ]
    grand_qcells = [
        {'state': 'value' if any((qi * 3 + j) in confirmed_months for j in (1, 2, 3)) else 'na',
         'v': round(sum(grand_month[qi * 3 + j - 1] for j in (1, 2, 3)), 2)}
        for qi in range(4)
    ]
    grand_cells = _interleave(grand_month_cells, grand_qcells)

    context = {
        'tab': tab,
        'report': report,
        'records': records,
        'items': items,
        'year': year,
        'month': month,
        'years': years,
        'months': range(1, 13),
        'record_type_choices': MonthlyRecord.RECORD_TYPE_CHOICES,
        'category_choices': RoomItem.CATEGORY_CHOICES,
        'cat_totals': [
            {'key': k, 'label': force_str(dict(RoomItem.CATEGORY_CHOICES)[k]), 'value': round(v, 2)}
            for k, v in cat_totals.items()
        ],
        # annual overview
        'month_status': month_status,
        'confirmed_months': confirmed_months,
        'confirmed_month_count': len(confirmed_months),
        'quarter_stats': quarter_stats,
        'annual_groups': annual_groups,
        'col_headers': col_headers,
        'grand_cells': grand_cells,
        'grand_total': round(grand_total, 2),
        'ov_category': ov_category,
        'ov_q': ov_q,
        'ov_view': ov_view,
        'ov_quarter': ov_quarter,
        'ov_unit': 'kg CO₂e' if ov_view == 'emission' else '',
        'annual_total': round(sum(float(r.total_emission) for r in annual_reports if r.status == 'confirmed'), 2),
    }
    return render(request, 'housekeeping/monthly.html', context)


@login_required
@require_POST
def monthly_record_add(request):
    report = get_object_or_404(MonthlyReport, pk=request.POST['report_id'])
    if report.status == 'confirmed':
        messages.error(request, _('该月份已确认，无法修改记录'))
        return redirect(request.META.get('HTTP_REFERER') or 'housekeeping_monthly')
    item = get_object_or_404(RoomItem, pk=request.POST['item_id'])
    try:
        qty = Decimal(request.POST.get('quantity', '0'))
    except InvalidOperation:
        messages.error(request, _('数量格式错误'))
        return redirect(request.META.get('HTTP_REFERER') or 'housekeeping_monthly')
    record_type = request.POST.get('record_type', 'actual')
    if record_type not in dict(MonthlyRecord.RECORD_TYPE_CHOICES):
        record_type = 'actual'
    entry_unit = request.POST.get('entry_unit', '').strip()
    if entry_unit and entry_unit.lower() != item.unit.strip().lower():
        messages.error(
            request,
            _('录入单位「%(eu)s」与核算单位「%(iu)s」不一致，请先换算') % {'eu': entry_unit, 'iu': item.unit},
        )
        return redirect(request.META.get('HTTP_REFERER') or 'housekeeping_monthly')
    MonthlyRecord.objects.update_or_create(
        report=report, item=item,
        defaults={
            'quantity': qty,
            'entry_unit': entry_unit or item.unit,
            'record_type': record_type,
            'source_note': request.POST.get('source_note', '').strip(),
            'special_note': request.POST.get('special_note', ''),
        },
    )
    report.recalculate_total()
    report.save(update_fields=['total_emission', 'updated_at'])
    messages.success(request, _('记录已保存'))
    return redirect(request.META.get('HTTP_REFERER') or 'housekeeping_monthly')


@login_required
@require_POST
def monthly_batch(request):
    """Batch paste: one line per record -> `物品编号 数量 [备注]` (spaces/tab/comma separated)."""
    report = get_object_or_404(MonthlyReport, pk=request.POST['report_id'])
    if report.status == 'confirmed':
        messages.error(request, _('该月份已确认，无法修改记录'))
        return redirect(request.META.get('HTTP_REFERER') or 'housekeeping_monthly')
    text = request.POST.get('batch_text', '')
    ok = fail = 0
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line:
            continue
        parts = line.replace(',', '\t').replace('，', '\t').split('\t')
        if len(parts) < 2:
            parts = line.split()
        if len(parts) < 2:
            fail += 1
            continue
        code, qty_str = parts[0].strip(), parts[1].strip()
        note = ' '.join(p.strip() for p in parts[2:] if p.strip())
        try:
            qty = Decimal(qty_str)
            item = RoomItem.objects.get(code=code)
            MonthlyRecord.objects.update_or_create(
                report=report, item=item,
                defaults={'quantity': qty, 'special_note': note},
            )
            ok += 1
        except RoomItem.DoesNotExist:
            fail += 1
            messages.warning(request, _('第 %(row)s 行：物品编号 %(code)s 不存在') % {'row': lineno, 'code': code})
        except (InvalidOperation, IndexError):
            fail += 1
            messages.warning(request, _('第 %(row)s 行格式错误：%(line)s') % {'row': lineno, 'line': line})
    report.recalculate_total()
    report.save(update_fields=['total_emission', 'updated_at'])
    messages.success(request, _('批量粘贴完成：成功 %(ok)s 条，失败 %(fail)s 条') % {'ok': ok, 'fail': fail})
    return redirect(request.META.get('HTTP_REFERER') or 'housekeeping_monthly')


@login_required
@require_POST
def monthly_record_delete(request, pk):
    rec = get_object_or_404(MonthlyRecord, pk=pk)
    report = rec.report
    if report.status == 'confirmed':
        messages.error(request, _('该月份已确认，无法修改记录'))
        return redirect(request.META.get('HTTP_REFERER') or 'housekeeping_monthly')
    rec.delete()
    report.recalculate_total()
    report.save(update_fields=['total_emission', 'updated_at'])
    messages.success(request, _('记录已删除'))
    return redirect(request.META.get('HTTP_REFERER') or 'housekeeping_monthly')


@login_required
@require_POST
def monthly_confirm(request, pk):
    report = get_object_or_404(MonthlyReport, pk=pk)
    report.status = 'confirmed'
    report.confirmed_at = timezone.now()
    report.save(update_fields=['status', 'confirmed_at', 'updated_at'])
    messages.success(request, _('%(year)s年%(month)s月已确认归档') % {'year': report.year, 'month': report.month})
    return redirect(request.META.get('HTTP_REFERER') or 'housekeeping_monthly')


@login_required
@require_POST
def monthly_unconfirm(request, pk):
    report = get_object_or_404(MonthlyReport, pk=pk)
    report.status = 'draft'
    report.confirmed_at = None
    report.save(update_fields=['status', 'confirmed_at', 'updated_at'])
    messages.success(request, _('已取消确认，可继续修改'))
    return redirect(request.META.get('HTTP_REFERER') or 'housekeeping_monthly')


@login_required
def annual_export(request):
    """Export the annual overview matrix (类别 × 月份), Excel or CSV."""
    year = int(request.GET.get('year', timezone.now().year))
    view_mode = request.GET.get('view', 'emission')
    fmt = request.GET.get('fmt', 'excel')

    annual_reports = MonthlyReport.objects.filter(year=year).prefetch_related('records__item')
    item_month = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0]))
    for r in annual_reports:
        if r.status != 'confirmed':
            continue
        for rec in r.records.all():
            cell = item_month[rec.item_id][r.month]
            cell[0] += float(rec.emission)
            cell[1] += float(rec.quantity)
    idx = 0 if view_mode == 'emission' else 1

    rows = []
    for cat_key, cat_label in RoomItem.CATEGORY_CHOICES:
        for item in RoomItem.objects.filter(is_active=True, category=cat_key):
            row = {
                _('类别'): force_str(cat_label),
                _('物品编号'): item.code,
                _('名称'): item.name,
                _('单位'): item.unit,
            }
            total = 0
            for m in range(1, 13):
                v = round(item_month[item.id][m][idx], 2)
                row[_('%(m)s月') % {'m': m}] = v if v else ''
                total += v
            row[_('年度累计')] = round(total, 2)
            rows.append(row)
    df = pd.DataFrame(rows)

    if fmt == 'csv':
        import csv
        response = HttpResponse(content_type='text/csv; charset=utf-8-sig')
        filename = _lang_filename(f'客房年度总览_{year}.csv', f'guestroom_annual_{year}.csv')
        response['Content-Disposition'] = f"attachment; filename*=UTF-8''{quote(filename)}"
        df.to_csv(response, index=False, encoding='utf-8-sig')
        return response
    return _excel_response(df, _('年度总览'), f'客房年度总览_{year}.xlsx', f'guestroom_annual_{year}.xlsx')


@login_required
def monthly_template(request):
    df = pd.DataFrame([{
        _('物品编号'): 'AMEN-001',
        _('消耗数量'): 100,
        _('录入单位'): '瓶',
        _('数据口径'): _('实际消耗'),
        _('数据来源说明'): '',
        _('特殊备注'): '',
    }])
    return _excel_response(df, _('月度消耗模板'), '月度消耗导入模板.xlsx', 'monthly_consumption_template.xlsx')


@login_required
def monthly_import(request):
    if request.method == 'POST' and request.FILES.get('file'):
        report = get_object_or_404(MonthlyReport, pk=request.POST['report_id'])
        if report.status == 'confirmed':
            messages.error(request, _('该月份已确认，无法导入'))
            return redirect(request.META.get('HTTP_REFERER') or 'housekeeping_monthly')
        try:
            df = pd.read_excel(request.FILES['file'], engine='openpyxl')
            type_reverse = {force_str(v): k for k, v in MonthlyRecord.RECORD_TYPE_CHOICES}
            unit_col = next(
                (c for c in df.columns if str(c).strip() in (_('录入单位'), '录入单位', '单位', '核算单位')),
                None,
            )
            created = updated = errors = 0
            for idx, row in df.iterrows():
                try:
                    code = str(row[_('物品编号')]).strip()
                    qty = Decimal(str(row[_('消耗数量')]))
                    note = str(row[_('特殊备注')]).strip() if _('特殊备注') in df.columns and pd.notna(row[_('特殊备注')]) else ''
                    rtype = ''
                    if _('数据口径') in df.columns and pd.notna(row[_('数据口径')]):
                        rtype = type_reverse.get(str(row[_('数据口径')]).strip(), 'actual')
                    src = str(row[_('数据来源说明')]).strip() if _('数据来源说明') in df.columns and pd.notna(row[_('数据来源说明')]) else ''
                    item = RoomItem.objects.get(code=code)
                    entry_unit = str(row[unit_col]).strip() if unit_col is not None and pd.notna(row[unit_col]) else ''
                    if entry_unit and entry_unit.lower() != item.unit.strip().lower():
                        raise ValueError(
                            _('录入单位「%(eu)s」与核算单位「%(iu)s」不一致，请先换算') % {'eu': entry_unit, 'iu': item.unit}
                        )
                    MonthlyRecord.objects.update_or_create(
                        report=report, item=item,
                        defaults={
                            'quantity': qty,
                            'entry_unit': entry_unit or item.unit,
                            'special_note': note,
                            'source_note': src,
                            **({'record_type': rtype} if rtype else {}),
                        },
                    )
                    created += 1
                except RoomItem.DoesNotExist:
                    errors += 1
                    messages.warning(request, _('第 %(row)s 行：物品编号 %(code)s 不存在') % {'row': idx + 2, 'code': code})
                except Exception as e:
                    errors += 1
                    messages.warning(request, _('第 %(row)s 行导入失败：%(error)s') % {'row': idx + 2, 'error': e})
            report.recalculate_total()
            report.save(update_fields=['total_emission', 'updated_at'])
            messages.success(request, _('导入完成：成功 %(c)s 条，失败 %(e)s 条') % {'c': created, 'e': errors})
        except Exception as e:
            messages.error(request, _('导入失败：%(error)s') % {'error': e})
    return redirect(request.META.get('HTTP_REFERER') or 'housekeeping_monthly')


@login_required
def monthly_export(request, pk):
    report = get_object_or_404(MonthlyReport, pk=pk)
    data = [{
        _('物品编号'): r.item.code,
        _('名称'): r.item.name,
        _('类别'): r.item.get_category_display(),
        _('消耗数量'): float(r.quantity),
        _('核算单位'): r.entry_unit or r.item.unit,
        _('数据口径'): r.get_record_type_display(),
        _('系数'): float(r.coefficient_snapshot),
        _('排放量(kgCO2e)'): float(r.emission),
        _('数据来源说明'): r.source_note,
        _('特殊备注'): r.special_note,
    } for r in report.records.select_related('item').order_by('item__category', 'item__code')]
    df = pd.DataFrame(data)
    return _excel_response(
        df, f'{report.year}-{report.month:02d}',
        f'月度消耗明细_{report.year}_{report.month:02d}.xlsx',
        f'monthly_consumption_{report.year}_{report.month:02d}.xlsx',
    )
