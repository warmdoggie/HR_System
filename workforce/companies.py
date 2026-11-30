from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from .company_scope import company_scope
from .models import Company, CompanyMembership, CostCategory, CostItem, MetricDefinition


def available_companies(user):
    return Company.objects.filter(is_active=True, companymembership__user=user)


def company_context(request):
    return {'current_company': getattr(request, 'company', None)}


class CompanyMiddleware:
    public_paths = ('/companies/', '/login/', '/logout/', '/register/', '/setup/', '/account/', '/health/', '/admin/login/')

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.company = None
        if not request.user.is_authenticated or request.path.startswith(self.public_paths):
            with company_scope(1):
                return self.get_response(request)
        if request.session.get('needs_company_selection'):
            return redirect('companies')
        company_id = request.session.get('company_id', 1)
        company = available_companies(request.user).filter(pk=company_id).first()
        if company is None:
            return redirect('companies') if request.method in ('GET', 'HEAD') else HttpResponse('没有该公司的访问权限。', status=403)
        request.company = company
        if request.method not in ('GET', 'HEAD', 'OPTIONS') and 'company_id' in request.session:
            token = request.headers.get('X-Company-ID') or request.POST.get('_company')
            if token != str(company.pk):
                message = '当前公司已变化，请刷新页面后重新操作。'
                if request.headers.get('X-Company-ID') or 'application/json' in request.headers.get('Accept', ''):
                    return JsonResponse({'error': message}, status=409)
                return render(request, 'workforce/company_conflict.html', status=409)
        with company_scope(company.pk):
            response = self.get_response(request)
            response['Cache-Control'] = 'private, no-store'
            return response


class CompanyForm(forms.Form):
    name = forms.CharField(label='公司名称', max_length=120)

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.company = company

    def clean_name(self):
        name = self.cleaned_data['name'].strip()
        if Company.objects.filter(name__iexact=name).exclude(pk=self.company.pk if self.company else None).exists():
            raise forms.ValidationError('公司名称已存在，请填写不同名称。')
        return name


@transaction.atomic
def create_company(name, user):
    if not user.is_superuser:
        raise PermissionDenied('创建公司需要管理员权限。')
    company = Company.objects.create(name=name)
    CompanyMembership.objects.get_or_create(company=company, user=user)
    # New companies start with reference dictionaries only, never with another company's people or structure.
    categories = list(CostCategory.all_objects.filter(company_id=1).values('code', 'name', 'direct'))
    items = list(CostItem.all_objects.filter(company_id=1).values('code', 'name', 'category__code', 'company_borne'))
    metrics = list(MetricDefinition.all_objects.filter(company_id=1).values('code', 'name', 'formula', 'source', 'cycle', 'owner', 'version'))
    with company_scope(company.pk):
        category_map = {row['code']: CostCategory.objects.create(**row) for row in categories}
        for row in items:
            CostItem.objects.create(category=category_map[row.pop('category__code')], **row)
        for row in metrics:
            MetricDefinition.objects.create(**row)
    return company


@login_required
@never_cache
@require_GET
def directory(request):
    return render(request, 'workforce/companies.html', {'companies': available_companies(request.user), 'form': CompanyForm()})


@login_required
@require_POST
def switch(request):
    value = request.POST.get('company', '')
    if not value.isdigit() or not available_companies(request.user).filter(pk=value).exists():
        raise PermissionDenied('没有该公司的访问权限。')
    request.session['company_id'] = int(value)
    request.session.pop('needs_company_selection', None)
    return redirect('overview')


@login_required
@require_POST
def create(request):
    if not request.user.is_superuser:
        raise PermissionDenied
    form = CompanyForm(request.POST)
    if not form.is_valid():
        return render(request, 'workforce/companies.html', {'companies': available_companies(request.user), 'form': form}, status=400)
    company = create_company(form.cleaned_data['name'], request.user)
    request.session['company_id'] = company.pk
    request.session.pop('needs_company_selection', None)
    return redirect('overview')


@login_required
@require_POST
def rename(request, pk):
    if not request.user.is_superuser:
        raise PermissionDenied
    company = get_object_or_404(available_companies(request.user), pk=pk)
    form = CompanyForm(request.POST, company=company)
    if form.is_valid():
        company.name = form.cleaned_data['name']
        company.save(update_fields=['name'])
    else:
        messages.error(request, '请填写公司名称，最多120字。')
    return redirect('companies')


@login_required
@require_POST
def add_member(request, pk):
    if not request.user.is_superuser:
        raise PermissionDenied
    company = get_object_or_404(available_companies(request.user), pk=pk)
    user = get_user_model().objects.filter(username=request.POST.get('username', '').strip(), is_active=True).first()
    if not user:
        messages.error(request, '未找到已启用的账号。')
    else:
        CompanyMembership.objects.get_or_create(company=company, user=user)
        messages.success(request, '已加入公司。组织和薪资权限请在基础资料中授权。')
    return redirect('companies')
