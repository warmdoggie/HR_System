from django.contrib.auth import logout
from django.contrib.auth.views import LoginView
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.db import IntegrityError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from urllib.parse import urlencode
from django.contrib.auth.decorators import login_required
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from .forms import RegistrationForm, ReviewedAuthenticationForm
from .models import AccountApplication


def application_for(user):
    if not user.is_authenticated:
        return None
    try:
        return user.account_application
    except ObjectDoesNotExist:
        return None


def return_path(request):
    value = request.POST.get('next') or request.GET.get('next', '')
    return value if value and url_has_allowed_host_and_scheme(value,
        allowed_hosts={request.get_host()}, require_https=request.is_secure()) else ''


class ReviewedLoginView(LoginView):
    template_name = 'registration/login.html'
    authentication_form = ReviewedAuthenticationForm

    def get_success_url(self):
        user = self.request.user
        if application_for(user) and not user.is_superuser and not user.has_perm('workforce.access_workspace'):
            query = urlencode({'next': return_path(self.request)}) if return_path(self.request) else ''
            return reverse('account_home') + ('?' + query if query else '')
        self.request.session['needs_company_selection'] = True
        self.request.session.pop('company_id', None)
        return reverse('companies')

    def get_context_data(self, **kwargs):
        data = super().get_context_data(**kwargs)
        data['next'] = return_path(self.request)
        return data


@never_cache
@sensitive_post_parameters('password1', 'password2')
@require_http_methods(['GET', 'POST'])
def register(request):
    if request.user.is_authenticated:
        return redirect('account_home')
    form = RegistrationForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        try:
            form.save()
        except IntegrityError:
            form.add_error('username', '该账号已被使用，请更换账号。')
        else:
            query = urlencode({'next': return_path(request)}) if return_path(request) else ''
            return redirect(reverse('registration_submitted') + ('?' + query if query else ''))
    return render(request, 'registration/register.html', {'form': form, 'next': return_path(request)})


@never_cache
@require_http_methods(['GET'])
def registration_submitted(request):
    return render(request, 'registration/submitted.html', {'next': return_path(request)})


@login_required
@never_cache
@require_http_methods(['GET'])
def account_home(request):
    application = application_for(request.user)
    return render(request, 'registration/account.html', {
        'application': application,
        'can_enter': request.user.is_superuser or application is None or request.user.has_perm('workforce.access_workspace'),
        'workspace_url': return_path(request) or reverse('overview'),
    })


class AccountApprovalMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view, args, kwargs):
        if not request.user.is_authenticated or request.user.is_superuser:
            return
        application = application_for(request.user)
        if application is None:
            return
        if application.status != AccountApplication.Status.APPROVED:
            logout(request)
            return redirect('login')
        match = request.resolver_match
        if match.url_name in {'login', 'logout', 'register', 'registration_submitted', 'account_home',
                              'password_change', 'password_change_done', 'health', 'companies', 'company_switch',
                              'company_create', 'company_rename', 'company_add_member'}:
            return
        if request.user.has_perm('workforce.access_workspace'):
            return
        if match.url_name == 'overview' and request.method in {'GET', 'HEAD'}:
            return redirect('account_home')
        raise PermissionDenied('业务权限尚未配置，请联系管理员。')
