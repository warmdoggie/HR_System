from contextlib import contextmanager
from contextvars import ContextVar

from django.core.exceptions import ValidationError
from django.db import models


_company = ContextVar('company_id', default=1)


def current_company_id():
    return _company.get()


@contextmanager
def company_scope(company_id):
    token = _company.set(int(company_id))
    try:
        yield
    finally:
        _company.reset(token)


class CurrentCompany(models.Expression):
    """Resolve at SQL execution so class-level form querysets remain reusable."""
    output_field = models.BigIntegerField()

    def as_sql(self, compiler, connection):
        return '%s', [current_company_id()]


def validate_company_values(model, values):
    for name, value in values.items():
        if name in ('company', 'company_id'):
            if getattr(value, 'pk', value) != current_company_id():
                raise ValidationError('不能跨公司移动记录。')
            continue
        field = next((f for f in model._meta.fields if name in (f.name, f.attname)), None)
        if field and field.is_relation and value is not None:
            target = field.remote_field.model
            if hasattr(target, 'all_objects'):
                value = getattr(value, 'pk', value)
                if not target.all_objects.filter(pk=value, company_id=current_company_id()).exists():
                    raise ValidationError('关联资料不属于当前公司，请重新选择。')


class CompanyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        validate_company_values(self.model, kwargs)
        return super().update(**kwargs)

    def bulk_create(self, objs, **kwargs):
        objs = list(objs)
        for obj in objs:
            obj.validate_company()
        return super().bulk_create(objs, **kwargs)

    def bulk_update(self, objs, fields, **kwargs):
        objs = list(objs)
        for obj in objs:
            obj.validate_company()
        queryset = models.QuerySet(model=self.model, using=self.db).filter(
            pk__in=self.values('pk'), company_id=current_company_id())
        return queryset.bulk_update(objs, fields, **kwargs)


class CompanyManager(models.Manager.from_queryset(CompanyQuerySet)):
    def get_queryset(self):
        return super().get_queryset().filter(company_id=CurrentCompany())


class CompanyRecord(models.Model):
    company = models.ForeignKey('workforce.Company', on_delete=models.PROTECT,
        default=current_company_id, editable=False, verbose_name='公司')
    objects = CompanyManager()
    all_objects = models.Manager()

    class Meta:
        abstract = True

    def validate_company(self):
        values = {f.attname: getattr(self, f.attname) for f in self._meta.fields if f.is_relation}
        validate_company_values(type(self), values)
        if self.pk and type(self).all_objects.filter(pk=self.pk).exclude(company_id=self.company_id).exists():
            raise ValidationError('不能跨公司覆盖记录。')

    def save(self, *args, **kwargs):
        self.validate_company()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        self.validate_company()
        return super().delete(*args, **kwargs)
