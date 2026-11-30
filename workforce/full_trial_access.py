from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction

from .company_scope import company_scope
from .models import AccountApplication, Audit, Company, CompanyMembership


@transaction.atomic
def enable_full_trial_access(user):
    if not settings.FULL_TRIAL_ACCESS:
        return False
    user = get_user_model().objects.select_for_update().get(pk=user.pk)
    if not user.is_active or not AccountApplication.objects.filter(user=user, status='approved').exists():
        return False
    before = dict(is_staff=user.is_staff, is_superuser=user.is_superuser)
    memberships = []
    for company_id in Company.objects.filter(is_active=True).values_list('pk', flat=True):
        membership, created = CompanyMembership.objects.get_or_create(company_id=company_id, user=user)
        if created:
            memberships.append(membership.pk)
    changed = not user.is_staff or not user.is_superuser
    if changed:
        get_user_model().objects.filter(pk=user.pk).update(is_staff=True, is_superuser=True)
    if changed or memberships:
        with company_scope(1):
            Audit.objects.create(action='开通全功能试用', detail=dict(
                source='FULL_TRIAL_ACCESS', user_id=user.pk, before=before,
                created_membership_ids=memberships))
    return changed or bool(memberships)


@transaction.atomic
def revoke_full_trial_access():
    with company_scope(1):
        reverted = set()
        for detail in Audit.objects.filter(action='撤销全功能试用').values_list('detail', flat=True):
            reverted.update(detail['audit_ids'])
        grants = list(Audit.objects.select_for_update().filter(action='开通全功能试用')
            .exclude(pk__in=reverted).order_by('-pk'))
        for grant in grants:
            data = grant.detail
            get_user_model().objects.filter(pk=data['user_id']).update(**data['before'])
            CompanyMembership.objects.filter(pk__in=data['created_membership_ids'], user_id=data['user_id']).delete()
        if grants:
            Audit.objects.create(action='撤销全功能试用', detail={'audit_ids': [grant.pk for grant in grants]})
        return len(grants)
