from django import forms
from decimal import Decimal
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction

from .models import AccountApplication, Employee, Target
from .identity import identity_parts, normalize_identity_number


class EmployeeForm(forms.ModelForm):
    identity_number = forms.CharField(label='身份证号', required=False, max_length=18,
        widget=forms.PasswordInput(render_value=False, attrs={'autocomplete': 'new-password'}),
        help_text='用于人员匹配；只保存匹配指纹和尾号。已有号码留空保留。')

    class Meta:
        model = Employee
        fields = ['number', 'name', 'identity_number']

    def clean_identity_number(self):
        value = normalize_identity_number(self.cleaned_data['identity_number'])
        if value:
            fingerprint, _ = identity_parts(value)
            if Employee.objects.filter(identity_hash=fingerprint).exclude(pk=self.instance.pk).exists():
                raise forms.ValidationError('该身份证号已有员工档案，请使用已有档案。')
            if self.instance.pk and self.instance.identity_hash and self.instance.identity_hash != fingerprint and self.instance.staffing_members.exists():
                raise forms.ValidationError('该档案已关联编制人员，不能直接更换身份证号。')
            self.instance.set_identity_number(value)
        return value


class OwnerSetupForm(UserCreationForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['username'].label = '账号名称'
        self.fields['username'].help_text = '支持中文名称，也可使用字母、数字和 @ . + - _，用于以后登录。'
        self.fields['username'].widget.attrs['placeholder'] = '例如：张三'
        self.fields['password1'].label = '设置密码'
        self.fields['password2'].label = '再次输入密码'
        self.fields['password1'].help_text = '至少8位，避免纯数字或过于常见的密码。'
        self.fields['password2'].help_text = ''


class RegistrationForm(OwnerSetupForm):
    role = forms.ChoiceField(label='岗位角色', choices=[('', '请选择岗位角色'), *AccountApplication.Role.choices])
    field_order = ['username', 'role', 'password1', 'password2']

    @transaction.atomic
    def save(self):
        user = super().save(commit=False)
        user.is_active = user.is_staff = user.is_superuser = False
        user.save()
        AccountApplication.objects.create(user=user, requested_role=self.cleaned_data['role'])
        return user


class ReviewedAuthenticationForm(AuthenticationForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['username'].label = '账号名称'
        self.fields['username'].widget.attrs['placeholder'] = '请输入账号名称，支持中文'

    def get_invalid_login_error(self):
        user = get_user_model().objects.filter(username=self.cleaned_data.get('username')).first()
        if user and user.check_password(self.cleaned_data.get('password', '')):
            application = AccountApplication.objects.filter(user=user).first()
            if application and application.status == AccountApplication.Status.PENDING:
                return forms.ValidationError('账号正在等待管理员审核，请联系管理员开通后再登录。', code='pending')
            if application and application.status == AccountApplication.Status.REJECTED:
                return forms.ValidationError('注册申请未通过审核，请联系管理员核对。', code='rejected')
            if not user.is_active:
                return forms.ValidationError('账号已停用，请联系管理员。', code='inactive')
        return super().get_invalid_login_error()

    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if user.is_superuser:
            return
        try:
            application = user.account_application
        except ObjectDoesNotExist:
            return
        if application.status != AccountApplication.Status.APPROVED:
            raise forms.ValidationError('账号申请尚未通过审核，请联系管理员。', code='unapproved')


class TargetForm(forms.ModelForm):
    class Meta:
        model = Target
        fields = ['organization', 'metric', 'value', 'basis']
        widgets = {'basis': forms.Textarea(attrs={'rows': 3}), 'value': forms.NumberInput(attrs={'step': '.01', 'min': '0'})}

    def clean_value(self):
        value = self.cleaned_data['value']
        if value is not None and value < 0:
            raise forms.ValidationError('目标值不能小于0。')
        return value


class TimeAnalysisForm(forms.Form):
    mode = forms.ChoiceField(label='周期', choices=[
        ('month', '单月'), ('quarter', '季度（按参考月）'), ('custom', '自选月份'),
    ])
    month = forms.DateField(label='参考月份', required=False, input_formats=['%Y-%m'],
        widget=forms.DateInput(format='%Y-%m', attrs={'type': 'month', 'placeholder': 'YYYY-MM'}))
    start_month = forms.DateField(label='开始月份', required=False, input_formats=['%Y-%m'],
        widget=forms.DateInput(format='%Y-%m', attrs={'type': 'month', 'placeholder': 'YYYY-MM'}))
    end_month = forms.DateField(label='结束月份', required=False, input_formats=['%Y-%m'],
        widget=forms.DateInput(format='%Y-%m', attrs={'type': 'month', 'placeholder': 'YYYY-MM'}))
    start_date = forms.DateField(label='开始日期', required=False, input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}))
    end_date = forms.DateField(label='结束日期', required=False, input_formats=['%Y-%m-%d'],
        widget=forms.DateInput(format='%Y-%m-%d', attrs={'type': 'date'}))

    def __init__(self, *args, allow_dates=False, **kwargs):
        super().__init__(*args, **kwargs)
        if allow_dates:
            self.fields['mode'].choices = [*self.fields['mode'].choices, ('dates', '自选日期')]
        else:
            del self.fields['start_date']
            del self.fields['end_date']

    def clean(self):
        cleaned = super().clean()
        if self.errors:
            return cleaned
        mode = cleaned['mode']
        if mode in ('custom', 'dates'):
            unit, label = ('date', '日期') if mode == 'dates' else ('month', '月份')
            start, end = cleaned[f'start_{unit}'], cleaned[f'end_{unit}']
            if not start or not end:
                raise forms.ValidationError(f'请选择开始和结束{label}。')
            if end < start:
                raise forms.ValidationError(f'结束{label}不能早于开始{label}。')
        else:
            start = end = cleaned['month']
            if not start:
                raise forms.ValidationError('请选择参考月份。')
            if mode == 'quarter':
                start = start.replace(month=((start.month - 1) // 3) * 3 + 1)
                end = start.replace(month=start.month + 2)
        if start.year < 2:
            raise forms.ValidationError('请选择公元 2 年及以后的月份。')
        cleaned['window'] = (start, end)
        return cleaned


class StaffingSimulationForm(forms.Form):
    department = forms.CharField(label='部门', max_length=80)
    position = forms.CharField(label='岗位', max_length=80)
    revenue = forms.DecimalField(label='月度营收目标 / 元', min_value=0, max_digits=16, decimal_places=2)
    per_capita = forms.DecimalField(label='月度人均营收目标 / 元/人', min_value=Decimal('0.01'), max_digits=16, decimal_places=2)
    business_people = forms.IntegerField(label='业务人数 / 人', min_value=0, max_value=100000)
    support_ratio = forms.DecimalField(label='支撑比例 / %', min_value=0, max_value=100, max_digits=5, decimal_places=2)
    work_hours = forms.DecimalField(label='月度总标准工时 / 小时', min_value=0, max_digits=12, decimal_places=2)
    person_hours = forms.DecimalField(label='单人月度可用工时 / 小时', min_value=Decimal('0.01'), max_digits=8, decimal_places=2)
    attendance = forms.DecimalField(label='出勤率 / %', min_value=Decimal('0.01'), max_value=100, max_digits=5, decimal_places=2)
    approved = forms.IntegerField(label='核定编制 / 人', min_value=0, max_value=100000, required=False,
        help_text='实际开放名额，以人工核定为准；未核定可留空，0表示明确不开放。')
    on_job = forms.IntegerField(label='实际在岗 / 人', min_value=0, max_value=100000)

    def __init__(self, *args, method, **kwargs):
        super().__init__(*args, **kwargs)
        parameters = {'revenue': ['revenue', 'per_capita'], 'ratio': ['business_people', 'support_ratio'],
                      'hours': ['work_hours', 'person_hours', 'attendance']}[method]
        self.parameters = parameters
        names = ['department', 'position', *parameters, 'approved', 'on_job']
        self.fields = {name: self.fields[name] for name in names}
        for name in parameters:
            self.fields[name].required = False
        for name, field in self.fields.items():
            if isinstance(field, forms.DecimalField):
                field.widget.attrs.update(step='0.01', inputmode='decimal')
            elif isinstance(field, forms.IntegerField):
                field.widget.attrs.update(step='1', inputmode='numeric')
            field.widget.attrs['aria-describedby'] = f'{name}-errors'

    def clean(self):
        values = super().clean()
        provided = [values.get(name) is not None for name in self.parameters]
        if any(provided) and not all(provided):
            for name in self.parameters:
                if values.get(name) is None and name not in self.errors:
                    self.add_error(name, '请补齐测算参数，或全部留空仅登记核定编制。')
        if not any(provided) and values.get('approved') is None:
            raise forms.ValidationError('请填写测算参数或核定编制数。')
        return values

