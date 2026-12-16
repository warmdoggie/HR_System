from django.conf import settings
from django.db import models, transaction
from django.db.models import Q
from django.core.exceptions import ValidationError
from .company_scope import CompanyRecord


class Company(models.Model):
    name = models.CharField('公司名称', max_length=120, unique=True)
    is_active = models.BooleanField('启用', default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = verbose_name_plural = '公司工作空间'
        ordering = ['pk']

    def __str__(self):
        return self.name


class CompanyMembership(models.Model):
    company = models.ForeignKey(Company, on_delete=models.PROTECT)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['company', 'user'], name='unique_company_member')]


def validate_open_month(instance, period):
    if period and Period.objects.filter(pk=period.pk, closed=True).exists():
        raise ValidationError('该月份已关账，不能新增或修改资料。')
    if instance.pk and hasattr(instance, 'period_id'):
        previous = type(instance).objects.get(pk=instance.pk)
        if Period.objects.filter(pk=previous.period_id, closed=True).exists():
            raise ValidationError('原月份已关账，不能通过调整月份移动历史资料。')


class Organization(CompanyRecord):
    code = models.CharField('组织编码', max_length=30)
    name = models.CharField('组织名称', max_length=80)

    class Meta:
        verbose_name = verbose_name_plural = '组织架构'
        constraints = [models.UniqueConstraint(fields=['company', 'code'], name='company_org_code')]

    def __str__(self):
        return self.name


class Access(CompanyRecord):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name='成员账号', on_delete=models.CASCADE)
    organization = models.ForeignKey(Organization, verbose_name='组织', on_delete=models.CASCADE)
    salary = models.BooleanField('可查看及导入薪酬明细', default=False)

    class Meta:
        verbose_name = verbose_name_plural = '组织与薪酬权限'
        constraints = [models.UniqueConstraint(fields=['user', 'organization'], name='unique_access')]


class AccountApplication(models.Model):
    class Role(models.TextChoices):
        HRBP = 'hrbp', 'HRBP'
        HR = 'hr', 'HR 专员'
        PAYROLL = 'payroll', '薪酬专员'
        FINANCE = 'finance', '财务'
        RECRUITMENT = 'recruitment', '招聘专员'
        FINANCE_MANAGER = 'finance_manager', '财务经理'

    class Status(models.TextChoices):
        PENDING = 'pending', '待审核'
        APPROVED = 'approved', '已通过'
        REJECTED = 'rejected', '未通过'

    user = models.OneToOneField(settings.AUTH_USER_MODEL, verbose_name='申请账号',
                                related_name='account_application', on_delete=models.CASCADE)
    requested_role = models.CharField('申请岗位角色', max_length=30, choices=Role.choices)
    approved_role = models.CharField('核定岗位角色', max_length=30, choices=Role.choices, blank=True)
    status = models.CharField('审核状态', max_length=12, choices=Status.choices, default=Status.PENDING)
    review_note = models.CharField('审核说明', max_length=500, blank=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name='审核人', null=True,
                                    blank=True, related_name='reviewed_account_applications', on_delete=models.SET_NULL)
    created_at = models.DateTimeField('申请时间', auto_now_add=True)
    reviewed_at = models.DateTimeField('审核时间', null=True, blank=True)

    class Meta:
        verbose_name = verbose_name_plural = '注册账号审核'
        ordering = ['-created_at']
        permissions = [('access_workspace', '进入业务工作台')]
        constraints = [models.CheckConstraint(condition=~Q(status='approved') | ~Q(approved_role=''),
                                               name='approved_account_has_role')]

    def __str__(self):
        return self.user.username


class Period(CompanyRecord):
    month = models.DateField('月份（每月1日）')
    closed = models.BooleanField('已关账', default=False)

    class Meta:
        verbose_name = verbose_name_plural = '经营月份与关账'
        constraints = [models.UniqueConstraint(fields=['company', 'month'], name='company_month')]
        ordering = ['-month']

    def __str__(self):
        return self.month.strftime('%Y-%m')

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.month and self.month.day != 1:
            raise ValidationError('月份请填写当月1日')
        if self.pk:
            previous = Period.objects.get(pk=self.pk)
            if previous.month != self.month and (previous.closed or any(getattr(self, rel.get_accessor_name()).exists() for rel in self._meta.related_objects)):
                raise ValidationError('已有业务数据或已关账的月份不可改日期，请新建正确月份；历史记录保持原期间。')


class IdentityRecord(CompanyRecord):
    identity_hash = models.CharField('身份证匹配指纹', max_length=64, blank=True, editable=False, db_index=True)
    identity_tail = models.CharField('身份证尾号', max_length=4, blank=True, editable=False)

    class Meta:
        abstract = True

    def set_identity_number(self, value):
        from .identity import identity_parts
        self.identity_hash, self.identity_tail = identity_parts(value)

    @property
    def identity_masked(self):
        return '**************' + self.identity_tail if self.identity_tail else ''


class Employee(IdentityRecord):
    number = models.CharField('工号', max_length=40, blank=True, null=True)
    name = models.CharField('姓名', max_length=80)
    birth_date = models.DateField('出生日期', null=True, blank=True)
    gender = models.CharField('性别', max_length=10, blank=True, choices=[('male', '男'), ('female', '女')])
    phone = models.CharField('手机', max_length=30, blank=True)
    email = models.EmailField('个人邮箱', blank=True)
    work_email = models.EmailField('工作邮箱', blank=True)
    address = models.CharField('联系地址', max_length=300, blank=True)
    employment_type = models.CharField('用工类型', max_length=20, blank=True,
        choices=[('full_time', '全职'), ('part_time', '兼职'), ('intern', '实习'), ('outsourced', '外包'), ('other', '其他')])
    hire_date = models.DateField('首次入职日期', null=True, blank=True)
    employer = models.CharField('劳动关系单位', max_length=120, blank=True)
    contract_type = models.CharField('合同类型', max_length=20, blank=True,
        choices=[('fixed', '固定期限'), ('indefinite', '无固定期限'), ('intern', '实习协议'), ('other', '其他')])
    contract_start = models.DateField('合同开始日期', null=True, blank=True)
    contract_end = models.DateField('合同到期日期', null=True, blank=True)
    probation_end = models.DateField('试用期截止日期', null=True, blank=True)
    education = models.CharField('最高学历', max_length=20, blank=True,
        choices=[('secondary', '高中 / 中专及以下'), ('college', '大专'), ('bachelor', '本科'),
                 ('master', '硕士'), ('doctor', '博士'), ('other', '其他')])
    school = models.CharField('毕业院校', max_length=120, blank=True)
    major = models.CharField('专业', max_length=80, blank=True)
    graduation_date = models.DateField('毕业日期', null=True, blank=True)
    emergency_name = models.CharField('紧急联系人', max_length=80, blank=True)
    emergency_relationship = models.CharField('与本人关系', max_length=30, blank=True)
    emergency_phone = models.CharField('紧急联系电话', max_length=30, blank=True)
    notes = models.TextField('档案备注', max_length=1000, blank=True)
    version = models.PositiveIntegerField('档案版本', default=0)
    updated_at = models.DateTimeField('档案更新时间', null=True, blank=True)

    class Meta:
        verbose_name = verbose_name_plural = '员工档案'
        constraints = [models.UniqueConstraint(fields=['company', 'number'], name='company_employee_number'),
                       models.UniqueConstraint(fields=['company', 'identity_hash'], condition=~Q(identity_hash=''),
                                               name='unique_employee_identity')]

    def __str__(self):
        return f'{self.number} {self.name}' if self.number else self.name


class Assignment(CompanyRecord):
    employee = models.ForeignKey(Employee, verbose_name='员工', on_delete=models.PROTECT)
    period = models.ForeignKey(Period, verbose_name='月份', on_delete=models.PROTECT)
    organization = models.ForeignKey(Organization, verbose_name='组织', on_delete=models.PROTECT)
    position = models.CharField('岗位', max_length=80)
    grade = models.CharField('职级', max_length=30)
    average_fte = models.DecimalField('历史手填FTE（仅保留，不作计算依据）', max_digits=5, decimal_places=3, null=True, blank=True)

    at_start = models.BooleanField('月初在册', null=True, blank=True)
    at_end = models.BooleanField('月末在册', null=True, blank=True)
    in_headcount = models.BooleanField('计入编制', default=True)
    on_duty_days = models.DecimalField('在岗工作日', max_digits=5, decimal_places=2, null=True, blank=True)
    required_days = models.DecimalField('应出勤工作日', max_digits=5, decimal_places=2, null=True, blank=True)

    @property
    def computed_fte(self):
        if self.on_duty_days is None or self.required_days is None or self.required_days <= 0:
            return None
        return self.on_duty_days / self.required_days

    class Meta:
        verbose_name = verbose_name_plural = '月度人员归属'
        constraints = [
            models.UniqueConstraint(fields=['employee', 'period'], name='unique_employee_month'),
            models.CheckConstraint(condition=Q(average_fte__gte=0, average_fte__lte=1), name='valid_fte'),
        ]

    def __str__(self):
        return f'{self.period} / {self.employee}'

    def clean(self):
        if (self.on_duty_days is None) != (self.required_days is None):
            raise ValidationError('在岗和应出勤工作日请成对填写或同时留空。')
        if self.on_duty_days is not None and not (0 <= self.on_duty_days <= self.required_days <= 31 and self.required_days > 0):
            raise ValidationError('请满足0≤在岗工作日≤应出勤工作日≤31，应出勤须大于0。')
        if self.period_id:
            validate_open_month(self, self.period)
        if self.pk:
            previous = Assignment.objects.get(pk=self.pk)
            if any(getattr(previous, f) != getattr(self, f) for f in ['employee_id', 'period_id', 'organization_id', 'position', 'grade']):
                raise ValidationError('已保存的人员归属快照不可移动；调动请建立下一月快照。')


class Plan(CompanyRecord):
    organization = models.ForeignKey(Organization, verbose_name='组织', on_delete=models.PROTECT)
    period = models.ForeignKey(Period, verbose_name='月份', on_delete=models.PROTECT)
    position = models.CharField('岗位', max_length=80)
    grade = models.CharField('职级', max_length=30)
    headcount = models.PositiveIntegerField('编制人数')
    approved = models.BooleanField('已批准', default=False)
    version = models.CharField('批准版本', max_length=50, default='V1')
    basis = models.TextField('批准依据', blank=True)

    class Meta:
        verbose_name = verbose_name_plural = '批准编制'
        constraints = [models.UniqueConstraint(fields=['organization', 'period', 'position', 'grade'], name='unique_plan_bucket')]

    def __str__(self):
        return f'{self.organization} / {self.period} / {self.position} {self.grade}'

    def clean(self):
        if self.period_id:
            validate_open_month(self, self.period)
        if self.approved and (not self.version.strip() or not self.basis.strip()):
            raise ValidationError('批准编制必须填写版本与批准依据。')
        if self.pk:
            frozen = PlanVersion.objects.filter(plan=self, version=self.version).first()
            if frozen and (frozen.headcount != self.headcount or frozen.approved != self.approved or frozen.basis != self.basis):
                raise ValidationError('该编制版本已保存，请填写新版本号后调整；历史版本不可改写。')
            previous = Plan.objects.get(pk=self.pk)
            if any(getattr(previous, f) != getattr(self, f) for f in ['period_id', 'organization_id', 'position', 'grade']):
                raise ValidationError('已有岗位编制的组织、月份、岗位和职级不可移动，请新建对应编制。')


class Recruitment(CompanyRecord):
    plan = models.ForeignKey(Plan, verbose_name='关联编制', on_delete=models.PROTECT)
    count = models.PositiveIntegerField('人数')
    remaining = models.PositiveIntegerField('剩余占编人数')
    reason = models.CharField('申请依据', max_length=200)
    status = models.CharField('状态', max_length=20, default='reserved', choices=[('reserved', '已占编'), ('cancelled', '已取消'), ('onboarded', '已入职')])
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name='成员账号', on_delete=models.PROTECT)
    created_at = models.DateTimeField('创建时间', auto_now_add=True)

    class Meta:
        verbose_name = verbose_name_plural = '招聘占编记录'


class Budget(CompanyRecord):
    plan = models.OneToOneField(Plan, verbose_name='关联编制', on_delete=models.PROTECT)
    amount = models.DecimalField('批准月度预算', max_digits=16, decimal_places=2)
    version = models.CharField('预算版本', max_length=50)
    headcount_version = models.CharField('关联编制版本', max_length=50, blank=True, editable=False)

    def save(self, *args, **kwargs):
        if not self.pk and not self.headcount_version:
            self.headcount_version = self.plan.version
        super().save(*args, **kwargs)

    class Meta:
        verbose_name = verbose_name_plural = '批准月度预算'
        constraints = [models.CheckConstraint(condition=Q(amount__gte=0), name='nonnegative_budget')]

    def clean(self):
        if self.plan_id:
            self.headcount_version = self.plan.version
            if self.pk:
                frozen = BudgetVersion.objects.filter(budget=self, version=self.version).first()
                if frozen and (frozen.amount != self.amount or frozen.headcount_version != self.headcount_version):
                    raise ValidationError('该预算版本已保存，请使用新版本号确认新的金额与编制依据。')
            validate_open_month(self, self.plan.period)
            if not self.plan.approved:
                raise ValidationError('请先批准关联岗位编制，再建立预算。')
        if self.pk and Budget.objects.get(pk=self.pk).plan_id != self.plan_id:
            raise ValidationError('已有预算不可转移到其他编制，请新建对应预算。')


class RevenueUnit(CompanyRecord):
    name = models.CharField('团队 / 部门名称', max_length=80)
    is_team = models.BooleanField('大团队', default=False)
    created_in_staffing = models.BooleanField('从编制名单登记', default=False, editable=False)
    department_targets_enabled = models.BooleanField('填写部门营收目标', default=False, editable=False)
    parent = models.ForeignKey('self', verbose_name='所属大团队', null=True, blank=True,
                               related_name='departments', on_delete=models.PROTECT)
    organization = models.OneToOneField(Organization, verbose_name='关联组织（用于数据权限）',
                                        null=True, blank=True, on_delete=models.PROTECT)

    class Meta:
        verbose_name = verbose_name_plural = '营收目标团队与部门'
        ordering = ['pk']
        constraints = [
            models.UniqueConstraint(fields=['parent', 'name'], name='unique_revenue_department'),
            models.UniqueConstraint(fields=['company', 'name'], condition=Q(is_team=True), name='unique_revenue_team'),
        ]

    def __str__(self):
        return self.name

    def clean(self):
        if self.is_team and (self.parent_id or self.organization_id):
            raise ValidationError('大团队不设置上级或关联组织。')
        if self.parent_id and (self.parent_id == self.pk or not self.parent.is_team):
            raise ValidationError('小部门只能归属大团队，不支持第三级。')


class RevenueTeamAccess(CompanyRecord):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name='成员账号', on_delete=models.CASCADE)
    team = models.ForeignKey(RevenueUnit, verbose_name='可编辑团队', on_delete=models.PROTECT,
                             limit_choices_to={'is_team': True})

    class Meta:
        verbose_name = verbose_name_plural = '团队目标编辑权限'
        constraints = [models.UniqueConstraint(fields=['user', 'team'], name='unique_revenue_team_access')]

    def clean(self):
        if self.team_id and not self.team.is_team:
            raise ValidationError('请选择大团队。')


class RevenueRevision(CompanyRecord):
    team = models.ForeignKey(RevenueUnit, verbose_name='团队 / 待归属部门', on_delete=models.PROTECT)
    period = models.ForeignKey(Period, verbose_name='归档月份', on_delete=models.PROTECT)
    version = models.PositiveIntegerField('版本号')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name='修改人', on_delete=models.PROTECT)
    action = models.CharField('操作', max_length=80, default='保存营收目标')
    before = models.JSONField('修改前完整快照', default=list)
    after = models.JSONField('保存后完整快照', default=list)
    created_at = models.DateTimeField('保存时间', auto_now_add=True)

    class Meta:
        verbose_name = verbose_name_plural = '营收目标版本记录'
        ordering = ['-created_at', '-pk']
        constraints = [models.UniqueConstraint(fields=['team', 'period', 'version'], name='unique_revenue_revision')]

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError('历史版本不可覆盖。')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('历史版本不可删除。')


class RevenueGoal(CompanyRecord):
    unit = models.ForeignKey(RevenueUnit, verbose_name='团队 / 部门', on_delete=models.PROTECT)
    period = models.ForeignKey(Period, verbose_name='月份', on_delete=models.PROTECT)
    value = models.DecimalField('营收目标（元）', max_digits=16, decimal_places=2, null=True, blank=True)
    per_capita_value = models.DecimalField('人均营收目标（元/人）', max_digits=16, decimal_places=2, null=True, blank=True)
    basis = models.TextField('目标依据', blank=True)
    start_date = models.DateField('开始日期', null=True, blank=True, help_text='留空时按归档月份首日。')
    end_date = models.DateField('结束日期', null=True, blank=True, help_text='留空时按归档月份末日。')

    @property
    def effective_dates(self):
        from calendar import monthrange
        from datetime import date
        month = self.period.month
        return (self.start_date or month,
                self.end_date or date(month.year, month.month, monthrange(month.year, month.month)[1]))

    class Meta:
        verbose_name = verbose_name_plural = '月度营收目标'
        constraints = [
            models.UniqueConstraint(fields=['unit', 'period'], name='unique_revenue_goal'),
            models.CheckConstraint(condition=Q(value__gte=0) | Q(value__isnull=True), name='nonnegative_revenue_goal'),
            models.CheckConstraint(condition=Q(per_capita_value__gte=0) | Q(per_capita_value__isnull=True),
                                   name='nonnegative_revenue_per_capita'),
            models.CheckConstraint(condition=(Q(start_date__isnull=True, end_date__isnull=True) |
                Q(start_date__isnull=False, end_date__isnull=False, end_date__gte=models.F('start_date'))),
                name='valid_revenue_dates'),
        ]

    def clean(self):
        if self.period_id:
            validate_open_month(self, self.period)
        if self.value is not None and self.value < 0:
            raise ValidationError('营收目标不能小于0。')
        if self.per_capita_value is not None and self.per_capita_value < 0:
            raise ValidationError('人均营收目标不能小于0。')
        if (self.start_date is None) != (self.end_date is None):
            raise ValidationError('开始日期和结束日期请成对填写。')
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValidationError('结束日期不能早于开始日期。')


class Target(CompanyRecord):
    METRICS = [('revenue', '经营收入'), ('per_capita', '人均收入'), ('cost_rate', '人工成本率')]
    organization = models.ForeignKey(Organization, verbose_name='组织', on_delete=models.PROTECT)
    period = models.ForeignKey(Period, verbose_name='月份', on_delete=models.PROTECT)
    metric = models.CharField('目标指标', max_length=30, choices=METRICS)
    value = models.DecimalField('目标值（允许留空）', max_digits=16, decimal_places=2, null=True, blank=True)
    basis = models.TextField('调研依据 / 年度目标版本', blank=True)

    class Meta:
        verbose_name = verbose_name_plural = '目标与标准'
        constraints = [models.UniqueConstraint(fields=['organization', 'period', 'metric'], name='unique_target')]

    def clean(self):
        if self.period_id:
            validate_open_month(self, self.period)
        if self.value is not None and self.value < 0:
            raise ValidationError('目标值不能小于0。')


class ImportBatch(CompanyRecord):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name='成员账号', on_delete=models.PROTECT)
    kind = models.CharField('数据类型', max_length=20, default='legacy')
    metadata = models.JSONField('预览摘要', default=dict)
    filename = models.CharField('文件名', max_length=200, blank=True)
    rows = models.JSONField('来源记录', default=list)
    errors = models.JSONField('校验错误', default=list)
    committed = models.BooleanField('已入账', default=False)
    created_at = models.DateTimeField('创建时间', auto_now_add=True)

    class Meta:
        verbose_name = verbose_name_plural = '数据导入批次'


class CostLine(CompanyRecord):
    source_system = models.CharField('来源系统', max_length=40)
    source_id = models.CharField('来源记录ID', max_length=100)
    period = models.ForeignKey(Period, verbose_name='月份', on_delete=models.PROTECT)
    organization = models.ForeignKey(Organization, verbose_name='组织', on_delete=models.PROTECT)
    employee = models.ForeignKey(Employee, verbose_name='员工', null=True, blank=True, on_delete=models.PROTECT)
    item = models.CharField('成本科目', max_length=80)
    amount = models.DecimalField('金额', max_digits=16, decimal_places=2)
    kind = models.CharField('成本类型', max_length=10, choices=[('direct', '直接人工'), ('shared', '共享分摊')])
    note = models.CharField('分摊或冲回依据', max_length=300, blank=True)
    batch = models.ForeignKey(ImportBatch, verbose_name='导入批次', on_delete=models.PROTECT)
    source_row = models.PositiveIntegerField('文件行号')
    cost_item = models.ForeignKey('CostItem', verbose_name='标准科目', on_delete=models.PROTECT, null=True, blank=True)
    reported_amount = models.DecimalField('本次报送余额', max_digits=16, decimal_places=2, null=True, blank=True)
    source_document = models.CharField('业务批次号', max_length=100, blank=True)
    source_kind = models.CharField('数据来源', max_length=80, blank=True)
    occurred_on = models.DateField('发生日期', null=True, blank=True)
    expense = models.ForeignKey('Expense', verbose_name='补充费用单', null=True, blank=True,
        on_delete=models.PROTECT, related_name='lines')

    class Meta:
        verbose_name = verbose_name_plural = '原始成本台账'
        constraints = [models.UniqueConstraint(fields=['company', 'source_system', 'source_id'], name='unique_cost_source')]
        indexes = [models.Index(fields=['period', 'organization'])]


class PersonalContribution(CompanyRecord):
    period = models.ForeignKey(Period, on_delete=models.PROTECT)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT)
    cost_item = models.ForeignKey('CostItem', on_delete=models.PROTECT)
    amount = models.DecimalField('个人缴纳金额（不另计企业成本）', max_digits=16, decimal_places=2)
    batch = models.ForeignKey(ImportBatch, on_delete=models.PROTECT)
    note = models.CharField(max_length=300, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['company', 'period', 'organization', 'employee', 'cost_item'],
            name='unique_personal_contribution'),
            models.CheckConstraint(condition=Q(amount__gte=0), name='nonnegative_personal_contribution')]


class Expense(CompanyRecord):
    reference = models.CharField('费用单号', max_length=100)
    period = models.ForeignKey(Period, verbose_name='归属月份', on_delete=models.PROTECT)
    occurred_on = models.DateField('发生日期')
    organization = models.ForeignKey(Organization, verbose_name='归属部门', on_delete=models.PROTECT)
    cost_item = models.ForeignKey('CostItem', verbose_name='费用科目', on_delete=models.PROTECT)
    amount = models.DecimalField('费用总额', max_digits=16, decimal_places=2)
    note = models.CharField('费用说明／更正依据', max_length=300)
    allocation_mode = models.CharField('分配方式', max_length=12, choices=[
        ('pending', '暂不分配到人'), ('equal', '按所选对象均分'),
        ('amount', '按指定金额'), ('percent', '按指定比例（%）')])
    version = models.PositiveIntegerField(default=1)
    voided = models.BooleanField('已作废', default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = verbose_name_plural = '补充费用单'
        constraints = [
            models.UniqueConstraint(fields=['company', 'reference'], name='unique_company_expense_reference'),
            models.CheckConstraint(condition=Q(amount__gt=0), name='positive_expense_amount')]


class ExpenseShare(CompanyRecord):
    expense = models.ForeignKey(Expense, on_delete=models.CASCADE, related_name='shares')
    organization = models.ForeignKey(Organization, verbose_name='分配部门', on_delete=models.PROTECT)
    employee = models.ForeignKey(Employee, verbose_name='分配人员', null=True, blank=True, on_delete=models.PROTECT)
    value = models.DecimalField('填写的金额／比例', max_digits=16, decimal_places=2, default=0)
    amount = models.DecimalField('分配金额', max_digits=16, decimal_places=2)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(amount__gte=0), name='nonnegative_expense_share')]


class BusinessAllocation(CompanyRecord):
    assignment = models.ForeignKey(Assignment, verbose_name='当月人员归属', on_delete=models.PROTECT)
    business = models.CharField('业务 / 渠道', max_length=80)
    ratio = models.DecimalField('投入占比（0至1）', max_digits=5, decimal_places=4)

    class Meta:
        verbose_name = verbose_name_plural = '业务投入占比'
        constraints = [
            models.UniqueConstraint(fields=['assignment', 'business'], name='unique_business_allocation'),
            models.CheckConstraint(condition=Q(ratio__gt=0, ratio__lte=1), name='valid_allocation_ratio'),
        ]

    def clean(self):
        if self.assignment_id:
            validate_open_month(self, self.assignment.period)
        if self.pk:
            previous = BusinessAllocation.objects.select_related('assignment__period').get(pk=self.pk)
            validate_open_month(self, previous.assignment.period)


class Output(CompanyRecord):
    organization = models.ForeignKey(Organization, verbose_name='组织', on_delete=models.PROTECT)
    period = models.ForeignKey(Period, verbose_name='月份', on_delete=models.PROTECT)
    business = models.CharField('业务 / 渠道', max_length=80)
    revenue = models.DecimalField('业务收入', max_digits=16, decimal_places=2)
    occurred_on = models.DateField('营收日期', null=True, blank=True, help_text='填写实际营收日期，须在归属月份内。留空时按整月汇总。')

    class Meta:
        verbose_name = verbose_name_plural = '业务收入'
        constraints = [
            models.UniqueConstraint(fields=['organization', 'period', 'business'],
                condition=Q(occurred_on__isnull=True), name='unique_monthly_business_output'),
            models.UniqueConstraint(fields=['organization', 'period', 'business', 'occurred_on'],
                condition=Q(occurred_on__isnull=False), name='unique_daily_business_output'),
        ]

    def clean(self):
        if self.period_id:
            validate_open_month(self, self.period)
            if self.occurred_on and self.occurred_on.replace(day=1) != self.period.month:
                raise ValidationError({'occurred_on': '营收日期必须在归属月份内。'})
        if self.period_id and self.organization_id and self.business and Output.objects.filter(
            period_id=self.period_id, organization_id=self.organization_id, business=self.business,
            occurred_on__isnull=self.occurred_on is not None,
        ).exclude(pk=self.pk).exists():
            raise ValidationError({'occurred_on': '同部门、月份和渠道已经有另一种归档口径，请按月或按日择一录入，避免重复计算。'})


class Audit(CompanyRecord):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name='成员账号', null=True, on_delete=models.SET_NULL)
    action = models.CharField('操作', max_length=60)
    detail = models.JSONField('操作详情', default=dict)
    created_at = models.DateTimeField('创建时间', auto_now_add=True)

    class Meta:
        verbose_name = verbose_name_plural = '操作记录'


class AccountSetup(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    token_digest = models.CharField(max_length=64, blank=True)
    completed = models.BooleanField(default=False)


class MetricDefinition(CompanyRecord):
    code = models.CharField('指标编码', max_length=10)
    name = models.CharField('指标名称', max_length=80)
    formula = models.TextField('计算口径')
    source = models.CharField('数据来源', max_length=300)
    cycle = models.CharField('统计周期', max_length=80)
    owner = models.CharField('责任部门', max_length=80)
    version = models.CharField('口径版本', max_length=20, default='V1.0')

    class Meta:
        verbose_name = verbose_name_plural = '指标字典'
        constraints = [models.UniqueConstraint(fields=['company', 'code'], name='company_metric_code')]
        ordering = ['code']


class CostCategory(CompanyRecord):
    code = models.CharField('分类编码', max_length=10)
    name = models.CharField('分类名称', max_length=80)
    direct = models.BooleanField('计入直接人工', default=True)

    class Meta:
        verbose_name = verbose_name_plural = '成本分类字典'
        constraints = [models.UniqueConstraint(fields=['company', 'code'], name='company_category_code')]

    def __str__(self):
        return self.name


class CostItem(CompanyRecord):
    code = models.CharField('科目编码', max_length=30)
    name = models.CharField('科目名称', max_length=80)
    category = models.ForeignKey(CostCategory, verbose_name='成本分类', on_delete=models.PROTECT)
    company_borne = models.BooleanField('企业承担', default=True)

    class Meta:
        verbose_name = verbose_name_plural = '成本科目字典'
        constraints = [models.UniqueConstraint(fields=['company', 'code'], name='company_item_code')]

    def __str__(self):
        return f'{self.code} {self.name}'


class PlanVersion(CompanyRecord):
    plan = models.ForeignKey(Plan, verbose_name='关联编制', on_delete=models.PROTECT)
    version = models.CharField('版本号', max_length=50)
    headcount = models.PositiveIntegerField('编制数')
    approved = models.BooleanField('生效', default=False)
    basis = models.TextField('依据', blank=True)
    method = models.CharField('测算方法', max_length=80, blank=True)
    position_code = models.CharField('岗位编码', max_length=40, blank=True)
    created_at = models.DateTimeField('记录时间', auto_now_add=True)

    class Meta:
        verbose_name = verbose_name_plural = '编制版本历史'
        constraints = [models.UniqueConstraint(fields=['plan', 'version'], name='unique_plan_version')]


class BudgetVersion(CompanyRecord):
    budget = models.ForeignKey(Budget, verbose_name='关联预算', on_delete=models.PROTECT)
    version = models.CharField('预算版本', max_length=50)
    headcount_version = models.CharField('编制版本', max_length=50)
    amount = models.DecimalField('批准月度预算', max_digits=16, decimal_places=2)
    basis = models.TextField('批准依据', blank=True)
    created_at = models.DateTimeField('记录时间', auto_now_add=True)

    class Meta:
        verbose_name = verbose_name_plural = '预算版本历史'
        constraints = [models.UniqueConstraint(fields=['budget', 'version'], name='unique_budget_version')]


class AnnualEstimate(CompanyRecord):
    organization = models.ForeignKey(Organization, verbose_name='组织', on_delete=models.PROTECT)
    year = models.PositiveSmallIntegerField('参考年度')
    position = models.CharField('岗位', max_length=80)
    grade = models.CharField('职级', max_length=30)
    version = models.CharField('参考版本', max_length=50)
    amount = models.DecimalField('年度测算合计', max_digits=16, decimal_places=2)
    assumptions = models.JSONField('测算参数', default=dict)
    batch = models.ForeignKey(ImportBatch, verbose_name='来源批次', on_delete=models.PROTECT)

    class Meta:
        verbose_name = verbose_name_plural = '年度预算测算参考'
        constraints = [models.UniqueConstraint(fields=['organization', 'year', 'position', 'grade', 'version'], name='unique_annual_estimate')]


class StaffingDepartment(CompanyRecord):
    name = models.CharField('部门名称', max_length=80)
    is_active = models.BooleanField('可选部门/小组', default=True)
    team = models.ForeignKey(RevenueUnit, verbose_name='所属团队', null=True, blank=True,
                             on_delete=models.PROTECT, limit_choices_to={'is_team': True})
    group = models.CharField('组织架构分组', max_length=80, blank=True)
    directory_confirmed = models.BooleanField('已登记组织归属', default=False, editable=False)
    method = models.CharField('测算方法', max_length=20, default='ratio',
                              choices=[('revenue', '目标倒推法'), ('ratio', '比例法'), ('hours', '工时法')])
    revenue_unit = models.OneToOneField(RevenueUnit, verbose_name='关联营收目标部门', null=True, blank=True,
                                        related_name='staffing_department', on_delete=models.PROTECT)
    organization = models.OneToOneField(Organization, verbose_name='核算组织', null=True, blank=True,
                                        editable=False, related_name='staffing_department', on_delete=models.PROTECT)

    class Meta:
        verbose_name = verbose_name_plural = '编制部门目录'
        ordering = ['pk']
        constraints = [
            models.UniqueConstraint(fields=['team', 'name'], name='unique_staffing_department'),
            models.UniqueConstraint(fields=['company', 'name'], condition=Q(team__isnull=True), name='unique_shared_staffing_department'),
        ]

    def __str__(self):
        return self.name

    @transaction.atomic
    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if not self.organization_id:
            linked = self.revenue_unit.organization_id if self.revenue_unit_id else None
            organization = (Organization.objects.get(pk=linked) if linked else
                            Organization.objects.create(code=f'BG-{self.pk}', name=self.name))
            type(self).objects.filter(pk=self.pk).update(organization=organization)
            self.organization = organization
        if not kwargs.get('update_fields') or 'name' in kwargs['update_fields']:
            Organization.objects.filter(pk=self.organization_id, code=f'BG-{self.pk}').exclude(name=self.name).update(name=self.name)
        if self.revenue_unit_id:
            RevenueUnit.objects.filter(pk=self.revenue_unit_id, organization__isnull=True).update(
                organization_id=self.organization_id)

    def clean(self):
        if self.team_id and not self.team.is_team:
            raise ValidationError('所属团队必须选择大团队。')
        previous = type(self).objects.filter(pk=self.pk).first() if self.pk else None
        if previous and previous.revenue_unit_id and previous.revenue_unit_id != self.revenue_unit_id:
            raise ValidationError({'revenue_unit': '已建立的目标与核算组织关联不可更换，请保留历史归属并新建业务组。'})
        if (self.organization_id and self.revenue_unit_id and self.revenue_unit.organization_id
                and self.revenue_unit.organization_id != self.organization_id):
            raise ValidationError({'revenue_unit': '该营收目标已关联其他核算组织，不能与本业务组混用。'})
        if self.revenue_unit_id and (self.revenue_unit.is_team or self.revenue_unit.parent_id != self.team_id):
            raise ValidationError('营收目标部门必须属于同一团队。')
        if self.method == 'revenue' and not self.revenue_unit_id:
            raise ValidationError('目标倒推法需要关联营收目标部门。')


class StaffingWorksheet(CompanyRecord):
    key = models.SlugField('测算编号', max_length=30)
    department = models.OneToOneField(StaffingDepartment, verbose_name='编制部门', null=True, blank=True,
                                      related_name='worksheet', on_delete=models.PROTECT)
    team = models.ForeignKey(RevenueUnit, verbose_name='可编辑团队', null=True, blank=True,
                             on_delete=models.PROTECT, limit_choices_to={'is_team': True})
    method = models.CharField('测算方法', max_length=20,
                              choices=[('revenue', '目标倒推法'), ('ratio', '比例法'), ('hours', '工时法')])
    inputs = models.JSONField('测算参数', default=dict)
    target_unit = models.ForeignKey(RevenueUnit, verbose_name='关联目标部门', null=True, blank=True,
                                    related_name='staffing_worksheets', on_delete=models.PROTECT)
    target_period = models.ForeignKey(Period, verbose_name='目标归档月份', null=True, blank=True, on_delete=models.PROTECT)
    target_snapshot = models.JSONField('上次保存时的目标依据', default=dict, blank=True)
    start_date = models.DateField('开始日期')
    end_date = models.DateField('结束日期')
    is_demo = models.BooleanField('模拟数据', default=True)
    basis = models.TextField('数据来源与核定依据')
    version = models.PositiveIntegerField('当前版本', default=0)
    updated_at = models.DateTimeField('更新时间', auto_now=True)

    class Meta:
        verbose_name = verbose_name_plural = '编制测算工作表'
        constraints = [models.UniqueConstraint(fields=['company', 'key'], name='company_worksheet_key'),
                      models.CheckConstraint(condition=Q(end_date__gte=models.F('start_date')),
                                              name='valid_staffing_worksheet_dates')]


class StaffingMeasurement(CompanyRecord):
    department = models.ForeignKey(StaffingDepartment, verbose_name='编制部门', on_delete=models.PROTECT)
    period = models.ForeignKey(Period, verbose_name='测算月份', on_delete=models.PROTECT)
    method = models.CharField('测算方法', max_length=20, choices=[('ratio', '比例法'), ('hours', '工时法')])
    inputs = models.JSONField('测算参数', default=dict)
    basis = models.TextField('测算依据')
    updated_at = models.DateTimeField('更新时间', auto_now=True)

    class Meta:
        verbose_name = verbose_name_plural = '月度编制测算'
        constraints = [models.UniqueConstraint(fields=['department', 'period'], name='unique_staffing_measurement')]


class StaffingApproval(CompanyRecord):
    department = models.ForeignKey(StaffingDepartment, verbose_name='编制部门', on_delete=models.PROTECT)
    period = models.ForeignKey(Period, verbose_name='核定月份', on_delete=models.PROTECT)
    headcount = models.PositiveIntegerField('核定编制数')
    position_headcounts = models.JSONField('已核定岗位名额', default=dict, blank=True)
    basis = models.TextField('核定依据')
    is_demo = models.BooleanField('模拟数据', default=False)
    updated_at = models.DateTimeField('更新时间', auto_now=True)

    class Meta:
        verbose_name = verbose_name_plural = '核定编制台账'
        constraints = [models.UniqueConstraint(fields=['department', 'period'], name='unique_staffing_approval')]


class PersonnelBudgetVersion(CompanyRecord):
    department = models.ForeignKey(StaffingDepartment, verbose_name='业务组', on_delete=models.PROTECT)
    year = models.PositiveSmallIntegerField('预算年度')
    version = models.CharField('预算版本', max_length=50)
    rows = models.JSONField('岗位职级预算明细', default=list)
    batch = models.ForeignKey(ImportBatch, verbose_name='来源批次', on_delete=models.PROTECT)
    created_at = models.DateTimeField('保存时间', auto_now_add=True)

    class Meta:
        verbose_name = verbose_name_plural = '人员预算版本'
        constraints = [models.UniqueConstraint(fields=['department', 'year', 'version'],
                                               name='unique_personnel_budget_version')]

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError('历史预算版本不可覆盖，请新建版本。')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('历史预算版本不可删除。')


class AnnualBudgetRelease(CompanyRecord):
    year = models.PositiveSmallIntegerField('预算年度')
    rows = models.JSONField('下达时的业务组预算')
    total = models.DecimalField('公司年度批准总额', max_digits=24, decimal_places=2)
    basis = models.CharField('批准依据', max_length=500)
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name='下达人', on_delete=models.PROTECT)
    issued_at = models.DateTimeField('下达时间', auto_now_add=True)

    class Meta:
        verbose_name = verbose_name_plural = '年初预算下达记录'
        constraints = [models.UniqueConstraint(fields=['company', 'year'], name='unique_annual_budget_release')]

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError('已下达的年初预算不可覆盖。')
        super().save(*args, **kwargs)


class StaffingRevision(CompanyRecord):
    worksheet = models.ForeignKey(StaffingWorksheet, related_name='revisions', on_delete=models.PROTECT)
    version = models.PositiveIntegerField('版本号')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name='修改人', on_delete=models.PROTECT)
    before = models.JSONField('修改前', default=dict)
    after = models.JSONField('保存后', default=dict)
    created_at = models.DateTimeField('保存时间', auto_now_add=True)

    class Meta:
        verbose_name = verbose_name_plural = '编制测算版本记录'
        ordering = ['-version']
        constraints = [models.UniqueConstraint(fields=['worksheet', 'version'], name='unique_staffing_revision')]

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValidationError('历史版本不可覆盖。')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('历史版本不可删除。')


class StaffingRoster(CompanyRecord):
    department = models.ForeignKey(StaffingDepartment, verbose_name='二级部门', on_delete=models.PROTECT)
    period = models.ForeignKey(Period, verbose_name='月份', on_delete=models.PROTECT)
    as_of = models.DateField('花名册快照日期')
    source = models.CharField('来源文件', max_length=255)
    first_organization = models.CharField('快照一级组织', max_length=80, blank=True)
    positions = models.JSONField('岗位在岗人数', default=dict)
    people_initialized = models.BooleanField('已登记人员明细', default=False)

    class Meta:
        verbose_name = verbose_name_plural = '部门岗位花名册快照'
        constraints = [models.UniqueConstraint(fields=['department', 'period'], name='unique_staffing_roster')]


class StaffingMember(IdentityRecord):
    LEVELS = [(f'L{i}', f'L{i}') for i in range(5)]
    roster = models.ForeignKey(StaffingRoster, related_name='members', on_delete=models.PROTECT)
    employee = models.ForeignKey(Employee, verbose_name='关联员工档案', null=True, blank=True,
                                 related_name='staffing_members', on_delete=models.PROTECT)
    name = models.CharField('姓名', max_length=80)
    employee_number = models.CharField('工号', max_length=40, blank=True)
    position = models.CharField('岗位', max_length=80, blank=True)
    business_level = models.CharField('业务等级', max_length=2, blank=True, choices=LEVELS)
    salary_grade = models.CharField('薪酬职级', max_length=30, blank=True)
    source_department = models.CharField('原始花名册分类', max_length=80, blank=True)
    left_on = models.DateField('离职生效日期', null=True, blank=True)
    version = models.PositiveIntegerField('资料版本', default=0)

    class Meta:
        verbose_name = verbose_name_plural = '编制在岗人员'
        ordering = ['name', 'pk']


class StaffingRosterDay(CompanyRecord):
    roster = models.ForeignKey(StaffingRoster, related_name='days', on_delete=models.CASCADE)
    day = models.DateField('快照日期')
    positions = models.JSONField('岗位人数', default=dict)
    people = models.JSONField('人员明细', default=list)
    people_initialized = models.BooleanField('已登记人员明细', default=False)
    created_at = models.DateTimeField('记录时间', auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['roster', 'day'], name='unique_staffing_roster_day')]


class StaffingRequest(CompanyRecord):
    kind = models.CharField('申请类型', max_length=20,
                            choices=[('recruitment', '招聘申请'), ('overstaffing', '超编申请'),
                                     ('increase', '历史增编招聘'), ('headcount_increase', '增编申请'), ('decrease', '减编申请')])
    department = models.ForeignKey(StaffingDepartment, verbose_name='申请部门', on_delete=models.PROTECT)
    period = models.ForeignKey(Period, verbose_name='月份', on_delete=models.PROTECT)
    position = models.CharField('岗位', max_length=80)
    count = models.PositiveIntegerField('申请人数')
    reason = models.TextField('申请原因', max_length=2000)
    job_description = models.TextField('岗位JD', max_length=4000, blank=True)
    effective_period = models.ForeignKey(Period, verbose_name='审批生效月份', null=True, blank=True,
                                         related_name='effective_staffing_requests', on_delete=models.PROTECT)
    status = models.CharField('状态', max_length=20, default='pending', choices=[
        ('pending', '待审核'), ('ready', '待人事执行'), ('approved', '招聘中'), ('rejected', '已驳回'),
        ('cancelled', '已取消'), ('completed', '已完成')])
    stage = models.CharField('招聘阶段', max_length=20, default='sourcing', choices=[
        ('sourcing', '寻访中'), ('interview', '面试中'), ('offer', '待到岗')])
    channel = models.CharField('招聘渠道', max_length=80, blank=True)
    expected_on = models.DateField('预计到岗日期', null=True, blank=True)
    review_reason = models.TextField('审核 / 取消说明', max_length=1000, blank=True)
    approver = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name='指定审批人', null=True, blank=True,
                                 related_name='assigned_staffing_requests', on_delete=models.PROTECT)
    headcount_effect = models.JSONField('编制审批结果', default=dict, blank=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name='审核人', null=True, blank=True,
                                   related_name='reviewed_staffing_requests', on_delete=models.PROTECT)
    reviewed_at = models.DateTimeField('审核时间', null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name='申请人', on_delete=models.PROTECT)
    created_at = models.DateTimeField('申请时间', auto_now_add=True)

    class Meta:
        verbose_name = verbose_name_plural = '招聘与超编申请'
        ordering = ['-created_at']
        constraints = [models.CheckConstraint(condition=Q(count__gt=0), name='positive_staffing_request_count')]


class RecruitmentHold(CompanyRecord):
    application = models.ForeignKey(StaffingRequest, verbose_name='招聘需求', related_name='holds', on_delete=models.PROTECT)
    name = models.CharField('待到岗姓名', max_length=80, blank=True)
    expected_on = models.DateField('预计到岗日期', null=True, blank=True)
    status = models.CharField('状态', max_length=20, default='waiting', choices=[
        ('waiting', '待到岗'), ('arrived', '已到岗'), ('released', '已释放')])
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name='登记人', on_delete=models.PROTECT)
    created_at = models.DateTimeField('登记时间', auto_now_add=True)
    resolved_by = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name='处理人', null=True, blank=True,
                                    related_name='resolved_recruitment_holds', on_delete=models.PROTECT)
    resolved_at = models.DateTimeField('处理时间', null=True, blank=True)
    release_reason = models.TextField('释放原因', max_length=1000, blank=True)

    class Meta:
        verbose_name = verbose_name_plural = '待到岗占编'
        ordering = ['expected_on', 'pk']


class RecruitmentArrival(CompanyRecord):
    application = models.ForeignKey(StaffingRequest, verbose_name='招聘需求', related_name='arrivals', on_delete=models.PROTECT)
    hold = models.OneToOneField(RecruitmentHold, verbose_name='待到岗登记', null=True, blank=True,
                                related_name='arrival', on_delete=models.PROTECT)
    member = models.OneToOneField(StaffingMember, verbose_name='到岗人员', on_delete=models.PROTECT)
    effective_on = models.DateField('实际到岗日期')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name='登记人', on_delete=models.PROTECT)
    created_at = models.DateTimeField('登记时间', auto_now_add=True)

    class Meta:
        verbose_name = verbose_name_plural = '招聘到岗记录'
        ordering = ['-effective_on', '-pk']


class PersonnelMovement(CompanyRecord):
    KINDS = [('arrival', '入职'), ('regularization', '转正'), ('transfer', '调岗'),
             ('salary', '调薪'), ('promotion', '晋升'), ('departure', '离职')]
    STATUSES = [('', '待核对'), ('probation', '试用'), ('regular', '在职'), ('left', '离职')]
    period = models.ForeignKey(Period, verbose_name='生效月份', on_delete=models.PROTECT)
    member = models.ForeignKey(StaffingMember, verbose_name='人员记录', on_delete=models.PROTECT)
    employee = models.ForeignKey(Employee, verbose_name='员工档案', null=True, blank=True, on_delete=models.PROTECT)
    kind = models.CharField('异动类型', max_length=20, choices=KINDS)
    effective_on = models.DateField('生效日期')
    from_department = models.ForeignKey(StaffingDepartment, verbose_name='原业务组', null=True, blank=True,
        related_name='outgoing_movements', on_delete=models.PROTECT)
    to_department = models.ForeignKey(StaffingDepartment, verbose_name='新业务组', null=True, blank=True,
        related_name='incoming_movements', on_delete=models.PROTECT)
    before = models.JSONField('变更前资料', default=dict)
    after = models.JSONField('变更后资料', default=dict)
    old_salary = models.DecimalField('原月薪', max_digits=12, decimal_places=2, null=True, blank=True)
    new_salary = models.DecimalField('新月薪', max_digits=12, decimal_places=2, null=True, blank=True)
    reason = models.TextField('原因及依据', max_length=1000, blank=True)
    source_key = models.CharField('来源记录', max_length=80)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name='登记人', null=True, on_delete=models.PROTECT)
    created_at = models.DateTimeField('登记时间', auto_now_add=True)

    @property
    def salary_change(self):
        return self.new_salary - self.old_salary if self.new_salary is not None and self.old_salary is not None else None

    class Meta:
        verbose_name = verbose_name_plural = '人事异动流水'
        constraints = [models.UniqueConstraint(fields=['company', 'source_key'], name='company_movement_source')]
        ordering = ['-effective_on', '-pk']
        indexes = [models.Index(fields=['employee', 'effective_on']), models.Index(fields=['period', 'kind'])]
