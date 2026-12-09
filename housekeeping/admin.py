from django.contrib import admin
from .models import RoomItem, RoomType, RoomModelItem, MonthlyReport, MonthlyRecord


@admin.register(RoomItem)
class RoomItemAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'category', 'unit', 'coefficient', 'method', 'is_active')
    list_filter = ('category', 'method', 'is_active')
    search_fields = ('code', 'name', 'name_en')


class RoomModelItemInline(admin.TabularInline):
    model = RoomModelItem
    extra = 1


@admin.register(RoomType)
class RoomTypeAdmin(admin.ModelAdmin):
    list_display = ('name', 'name_en', 'sort_order', 'is_active')
    inlines = [RoomModelItemInline]


class MonthlyRecordInline(admin.TabularInline):
    model = MonthlyRecord
    extra = 0
    readonly_fields = ('coefficient_snapshot', 'emission')


@admin.register(MonthlyReport)
class MonthlyReportAdmin(admin.ModelAdmin):
    list_display = ('year', 'month', 'status', 'total_emission', 'confirmed_at')
    list_filter = ('status', 'year')
    inlines = [MonthlyRecordInline]
    readonly_fields = ('total_emission',)


@admin.register(MonthlyRecord)
class MonthlyRecordAdmin(admin.ModelAdmin):
    list_display = ('report', 'item', 'quantity', 'coefficient_snapshot', 'emission')
    list_filter = ('report__year', 'report__month', 'item__category')
    search_fields = ('item__name', 'item__code')
