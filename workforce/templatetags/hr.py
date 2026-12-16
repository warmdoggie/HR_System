from decimal import Decimal
from django import template

register = template.Library()


@register.simple_tag(takes_context=True)
def can_manage_profiles(context):
    from workforce.personnel import can_register
    return can_register(context['user'])


@register.simple_tag(takes_context=True)
def account_role(context):
    from workforce.accounts import application_for
    user = context['user']
    if user.is_superuser:
        return '系统管理员'
    application = application_for(user)
    return application.get_approved_role_display() if application and application.approved_role else '成员'


@register.simple_tag
def demo_environment():
    from django.conf import settings
    return settings.DEMO_MODE


@register.simple_tag
def needs_revenue_setup(request):
    from django.db.models import Q
    from workforce.models import RevenueGoal
    return request.method == 'GET' and not RevenueGoal.objects.filter(
        Q(value__isnull=False) | Q(per_capita_value__isnull=False)).exists()


@register.filter
def money(value):
    return '—' if value is None or value == '' else f'{Decimal(value):,.2f}'


@register.filter
def pct(value):
    return '—' if value is None or value == '' else f'{Decimal(value):.2f}%'


@register.filter
def ratio(value):
    return pct(Decimal(value) * 100) if value is not None else '—'


@register.filter
def compact(value):
    if value is None or value == '':
        return '—'
    return f'{Decimal(value):,.2f}'.rstrip('0').rstrip('.')


@register.simple_tag(takes_context=True)
def foundation_months(context):
    from workforce.models import Period
    user = context['user']
    if not user.is_staff or not (user.has_perm('workforce.view_period') or user.has_perm('workforce.change_period')):
        return []
    return list(Period.objects.order_by('-month')[:3])


@register.simple_tag(takes_context=True)
def foundation_groups(context):
    available = {f"{app['app_label']}.{model['object_name'].lower()}": model
                 for app in context['app_list'] for model in app['models']}
    sections = [
        ('组织与人员', '编制测算共用的组织与花名册。', True, [
            ('workforce.staffingdepartment', '组织与业务组', '编制资料中的部门、小组与团队归属。'),
            ('workforce.staffingmember', '编制人员花名册', '编制看板使用的姓名、岗位与人员记录。'),
            ('workforce.staffingroster', '月度人员归属', '按月份保存的花名册、快照日期与来源。'),
            ('workforce.staffingapproval', '核定编制', '编制看板使用的已核定名额与依据。'),
        ]),
        ('经营与财务', '目标、年度预算与实际成本分别留档。', True, [
            ('workforce.revenueunit', '目标团队与业务组', '经营目标模块使用的团队与下属目标单元。'),
            ('workforce.revenuegoal', '经营目标记录', '经营目标看板读取的目标金额及有效期。'),
            ('workforce.personnelbudgetversion', '年度人员预算', '人员预算模块保存的年度版本，历史版本只读。'),
            ('workforce.costline', '人工成本明细', '人工成本与经营分析使用的实际费用明细。'),
        ]),
        ('账号与权限', '审核注册申请，管理账号和已授权的数据范围。', False, [
            ('workforce.accountapplication', '注册账号审核', '核定岗位与授权范围，可同时开通试用；已审核账号可单独配置试用权限。'),
            ('auth.user', '成员账号', '管理登录资格、启停状态及管理员资格。'),
            ('workforce.access', '组织与薪酬权限', '配置可访问组织，单独授权个人薪酬明细。'),
            ('workforce.revenueteamaccess', '团队目标编辑权限', '指定可编辑的经营目标团队。'),
            ('auth.group', '权限角色', '管理已配置的权限分组。'),
        ]),
        ('字典与核查记录', '口径字典和流程记录，日常填报不在这里进行。', False, [
            ('workforce.metricdefinition', '指标字典', '查询指标公式、数据来源与责任部门。'),
            ('workforce.costitem', '成本科目字典', '查询费用科目编码与企业承担属性。'),
            ('workforce.revenuerevision', '营收目标版本记录', '查看保存快照、修改人和时间。'),
            ('workforce.staffingrequest', '招聘与超编申请', '查看部门申请及当前状态。'),
            ('workforce.staffingrevision', '编制测算版本记录', '查看核定编制及调整前后内容。'),
            ('workforce.importbatch', '数据导入批次', '核查上传文件、校验结果与保存状态。'),
            ('workforce.audit', '操作记录', '追溯资料更新与业务操作。'),
        ]),
        ('核算与兼容台账', '仍用于组织核算、批准月度预算和投入产出对账；与编制花名册、年度人员预算的口径不同。', False, [
            ('workforce.organization', '核算组织', '组织编码用于实际成本、收入和经营对账。'),
            ('workforce.employee', '员工核算档案', '工号用于成本匹配，也可关联编制人员。'),
            ('workforce.assignment', '核算人员月度归属', '成本与经营报表使用的组织、岗位及投入口径。'),
            ('workforce.plan', '批准岗位编制', '岗位名额台账，用于招聘占编及批准预算。'),
            ('workforce.budget', '批准月度预算', '用于批准预算记录和月度成本对账。'),
            ('workforce.target', '人效与成本标准', '核算报表使用的人均收入及成本率标准。'),
            ('workforce.businessallocation', '业务投入占比', '用于跨业务成本分配。'),
            ('workforce.output', '业务收入', '经营分析使用的组织、月份和业务实际收入。'),
            ('workforce.planversion', '岗位编制版本历史', '批准岗位编制的历史版本与依据。'),
            ('workforce.budgetversion', '月度预算版本历史', '批准月度预算的历史版本。'),
            ('workforce.annualestimate', '年度测算参考', '独立测算参考，不计入批准月度预算。'),
            ('workforce.recruitment', '招聘占编记录', '核查名额占用、取消与入职核销。'),
        ]),
    ]
    groups = []
    for title, description, primary, entries in sections:
        cards = [dict(available[key], label=label, description=help_text)
                 for key, label, help_text in entries if key in available and available[key].get('admin_url')]
        if cards:
            groups.append(dict(title=title, description=description, primary=primary, cards=cards))
    return groups
