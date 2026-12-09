from django.db import models
from django.utils.translation import gettext_lazy as _


class RoomItem(models.Model):
    """Guest-room item in the coefficient library (物料/耗材/布草等)"""

    CATEGORY_CHOICES = [
        ('daily_cleaning', _('日常清洁耗材')),
        ('guest_amenity', _('客房补充品')),
        ('linen_laundry', _('布草洗涤项目')),
        ('periodic_loss', _('周期性物资损耗')),
        ('other', _('其他物品消耗')),
    ]

    METHOD_CHOICES = [
        ('direct', _('直接消耗')),
        ('laundry', _('洗涤')),
        ('amortized', _('寿命摊销')),
    ]

    code = models.CharField(_('物品编号'), max_length=50, unique=True)
    name = models.CharField(_('名称'), max_length=200)
    name_en = models.CharField(_('名称(英文)'), max_length=200, blank=True)
    spec = models.CharField(_('规格'), max_length=100, blank=True)
    category = models.CharField(_('类别'), max_length=30, choices=CATEGORY_CHOICES)
    unit = models.CharField(_('核算单位'), max_length=20)
    coefficient = models.DecimalField(_('默认系数'), max_digits=10, decimal_places=6)
    method = models.CharField(_('单房方式'), max_length=20, choices=METHOD_CHOICES, default='direct')
    is_active = models.BooleanField(_('是否启用'), default=True)
    special_note = models.TextField(_('特殊备注'), blank=True)
    created_at = models.DateTimeField(_('创建时间'), auto_now_add=True)
    updated_at = models.DateTimeField(_('更新时间'), auto_now=True)

    class Meta:
        verbose_name = _('客房物品')
        verbose_name_plural = _('客房物品')
        ordering = ['category', 'code']

    @property
    def coefficient_unit(self):
        return f"kg CO2e/{self.unit}"

    def __str__(self):
        return f"{self.code} - {self.name}"


class RoomType(models.Model):
    """Room type for the standard model (大床房/双床房/套房)"""

    name = models.CharField(_('房型名称'), max_length=100)
    name_en = models.CharField(_('房型名称(英文)'), max_length=100, blank=True)
    sort_order = models.IntegerField(_('排序'), default=0)
    is_active = models.BooleanField(_('是否启用'), default=True)

    class Meta:
        verbose_name = _('房型')
        verbose_name_plural = _('房型')
        ordering = ['sort_order', 'id']

    def __str__(self):
        return self.name


class RoomModelItem(models.Model):
    """Standard-model line: per room type, quantity & amortization of an item"""

    room_type = models.ForeignKey(
        RoomType,
        on_delete=models.CASCADE,
        verbose_name=_('房型'),
        related_name='model_items',
    )
    item = models.ForeignKey(
        RoomItem,
        on_delete=models.CASCADE,
        verbose_name=_('物品'),
        related_name='model_lines',
    )
    standard_quantity = models.DecimalField(
        _('标准数量'), max_digits=10, decimal_places=6, null=True, blank=True)
    amortization_count = models.DecimalField(
        _('摊销次数'),
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
    )

    class Meta:
        verbose_name = _('标准模型条目')
        verbose_name_plural = _('标准模型条目')
        unique_together = [['room_type', 'item']]

    def emission(self):
        """Theoretical emission of this line for one standard cleaning"""
        qty = float(self.standard_quantity or 0)
        coef = float(self.item.coefficient)
        if self.item.method == 'amortized':
            if not self.amortization_count or float(self.amortization_count) == 0:
                return 0
            return qty / float(self.amortization_count) * coef
        return qty * coef

    def __str__(self):
        return f"{self.room_type} × {self.item}"


class MonthlyReport(models.Model):
    """Monthly actual consumption report (月度实际消耗, confirm-to-archive workflow)"""

    STATUS_CHOICES = [
        ('draft', _('草稿')),
        ('confirmed', _('已确认')),
    ]

    year = models.IntegerField(_('年份'))
    month = models.IntegerField(_('月份'))
    status = models.CharField(_('状态'), max_length=20, choices=STATUS_CHOICES, default='draft')
    total_emission = models.DecimalField(
        _('月度总排放(kgCO2e)'),
        max_digits=14,
        decimal_places=6,
        default=0,
        editable=False,
    )
    notes = models.TextField(_('备注'), blank=True)
    confirmed_at = models.DateTimeField(_('确认时间'), null=True, blank=True)
    created_at = models.DateTimeField(_('创建时间'), auto_now_add=True)
    updated_at = models.DateTimeField(_('更新时间'), auto_now=True)

    class Meta:
        verbose_name = _('月度报表')
        verbose_name_plural = _('月度报表')
        ordering = ['-year', '-month']
        unique_together = [['year', 'month']]
        indexes = [
            models.Index(fields=['year', 'month']),
            models.Index(fields=['status']),
        ]

    def recalculate_total(self):
        from django.db.models import Sum
        total = self.records.aggregate(t=Sum('emission'))['t'] or 0
        self.total_emission = total
        return total

    def __str__(self):
        return f"{self.year}-{self.month:02d} ({self.get_status_display()})"


class MonthlyRecord(models.Model):
    """One consumption line inside a MonthlyReport"""

    RECORD_TYPE_CHOICES = [
        ('actual', _('实际消耗')),
        ('outbound', _('出库')),
        ('laundry', _('送洗')),
    ]

    report = models.ForeignKey(
        MonthlyReport,
        on_delete=models.CASCADE,
        verbose_name=_('月度报表'),
        related_name='records',
    )
    item = models.ForeignKey(
        RoomItem,
        on_delete=models.PROTECT,
        verbose_name=_('物品'),
        related_name='monthly_records',
    )
    quantity = models.DecimalField(_('消耗数量'), max_digits=12, decimal_places=6, default=0)
    entry_unit = models.CharField(_('录入单位'), max_length=20, blank=True)
    record_type = models.CharField(_('数据口径'), max_length=20, choices=RECORD_TYPE_CHOICES, default='actual')
    source_note = models.CharField(_('数据来源说明'), max_length=200, blank=True)
    coefficient_snapshot = models.DecimalField(_('系数快照'), max_digits=10, decimal_places=6, default=0)
    emission = models.DecimalField(
        _('排放量(kgCO2e)'),
        max_digits=14,
        decimal_places=6,
        default=0,
        editable=False,
    )
    special_note = models.TextField(_('特殊备注'), blank=True)
    created_at = models.DateTimeField(_('创建时间'), auto_now_add=True)
    updated_at = models.DateTimeField(_('更新时间'), auto_now=True)

    class Meta:
        verbose_name = _('月度消耗记录')
        verbose_name_plural = _('月度消耗记录')
        unique_together = [['report', 'item']]
        indexes = [
            models.Index(fields=['item']),
        ]

    def save(self, *args, **kwargs):
        if not self.coefficient_snapshot:
            self.coefficient_snapshot = self.item.coefficient
        self.emission = self.quantity * self.coefficient_snapshot
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.report} - {self.item.name} x{self.quantity}"
