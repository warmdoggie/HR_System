from django.db import migrations


def seed(apps, schema_editor):
    db = schema_editor.connection.alias
    Metric = apps.get_model('workforce', 'MetricDefinition')
    Category = apps.get_model('workforce', 'CostCategory')
    Item = apps.get_model('workforce', 'CostItem')
    metrics = [['M01', '期末人数', '期末最后一日在册人数（不含待离职、外包）', '花名册 / 月末快照', '月度', 'HR'], ['M02', '月平均人数', '（月初人数 + 月末人数）÷ 2，与财务保持一致', '月末快照', '月度', 'HR'], ['M03', '精确平均人数', 'Σ每日在册人数 ÷ 日历天数（人员波动大时使用）', '考勤 / 花名册', '月度', 'HR'], ['M04', 'FTE', 'Σ（在岗天数 ÷ 应出勤天数）', '考勤', '月度', 'HR'], ['M05', '编制达成率', '在编人数 ÷ 编制数，>100% 即超编', '编制台账 + 快照', '月度', 'HRBP'], ['C01', '人工成本总额（全口径）', '公司承担的全部人工相关费用，含分摊项', '成本明细表', '月度', '财务+HR'], ['C02', '直接人工成本', '工资 + 社保公积金 + 福利等一至九类，不含分摊', '成本明细表', '月度', '财务+HR'], ['C03', '人均人工成本', '人工成本总额 ÷ 月平均人数（年度口径再 ×12）', 'C01 ÷ M02', '月度/年度', 'HR'], ['P01', '人工成本率', '人工成本总额 ÷ 营业收入', 'C01 ÷ 经营数据', '月度', '财务'], ['P02', '人均营收', '营业收入 ÷ 月平均人数（目标倒推法基准）', '经营数据 ÷ M02', '月度', '财务'], ['P03', '元人工成本产出', '营业收入 ÷ 人工成本总额，跨部门可比', '经营数据 ÷ C01', '月度', 'HR'], ['P04', '离职率', '期间离职人数 ÷ 月平均人数，区分主动/被动', '异动记录', '月度', 'HR'], ['R01', '招聘成本', '期间招聘费用 ÷ 到岗人数，按岗位序列统计', '招聘执行表', '月度', '招聘']]
    for code, name, formula, source, cycle, owner in metrics:
        Metric.objects.using(db).create(code=code, name=name, formula=formula, source=source, cycle=cycle, owner=owner, version='V1.0')
    categories = [['1', '工资性收入', '基本工资、岗位工资、绩效工资、提成佣金、加班费、年终奖、津贴补贴', '是', '固定+变动', '公司'], ['2', '法定社保', '养老、医疗、失业、工伤、生育（企业部分）', '是', '变动', '公司'], ['3', '住房公积金', '公积金（企业部分）', '是', '变动', '公司'], ['4', '其他法定', '残保金、工会经费', '是', '固定', '公司'], ['5', '商业保险', '补充医疗、意外险、雇主责任险', '是', '固定', '公司'], ['6', '福利费', '餐补、住宿、班车、节日福利、体检、团建、工装劳保、培训费', '是', '半变动', '公司'], ['7', '招聘配置', '渠道费、猎头费、内推奖、背调费、入职体检、安家费', '是', '变动', '公司'], ['8', '离职成本', '经济补偿金、代通知金、竞业限制补偿', '是', '变动', '公司'], ['9', '外部用工', '劳务派遣服务费、外包服务费、实习补贴', '是', '变动', '公司'], ['10', '分摊费用', '管理人工分摊、厂房水电折旧分摊、共享服务分摊', '否', '固定', '公司']]
    for code, name, examples, direct, nature, bearer in categories:
        Category.objects.using(db).create(code=code, name=name, direct=direct == '是')
    items = [('1-1-01', '基本工资', '1'), ('1-1-02', '岗位工资', '1'), ('1-1-03', '绩效工资', '1'), ('1-1-04', '提成佣金', '1'), ('1-1-05', '加班费', '1'), ('1-1-06', '奖金', '1'), ('1-1-07', '津贴补贴', '1'), ('2-01', '养老保险（企业）', '2'), ('2-02', '医疗保险（企业）', '2'), ('2-03', '失业保险（企业）', '2'), ('2-04', '工伤保险（企业）', '2'), ('2-05', '生育保险（企业）', '2'), ('2-00', '单位社保', '2'), ('3-01', '单位公积金', '3'), ('4-01', '残保金', '4'), ('4-02', '工会经费', '4'), ('5-01', '补充医疗', '5'), ('5-02', '意外险', '5'), ('5-03', '雇主责任险', '5'), ('6-00', '福利', '6'), ('6-01', '餐补', '6'), ('6-02', '住宿', '6'), ('6-03', '班车', '6'), ('6-04', '节日福利', '6'), ('6-05', '体检', '6'), ('6-06', '团建', '6'), ('6-07', '工装劳保', '6'), ('6-08', '培训费', '6'), ('7-1', '渠道费', '7'), ('7-2', '猎头费', '7'), ('7-3', '内推奖', '7'), ('7-4', '背调费', '7'), ('7-5', '入职体检', '7'), ('7-6', '安家费', '7'), ('8-01', '经济补偿金', '8'), ('8-02', '代通知金', '8'), ('8-03', '竞业限制补偿', '8'), ('9-01', '劳务派遣服务费', '9'), ('9-02', '外包服务费', '9'), ('9-03', '实习补贴', '9'), ('10-0', '共享费用', '10'), ('10-2', '管理人工分摊', '10'), ('10-1', '厂房水电折旧分摊', '10'), ('10-3', '共享服务分摊', '10')]
    for code, name, category in items:
        Item.objects.using(db).create(code=code, name=name, category=Category.objects.using(db).get(code=category))
    Line = apps.get_model('workforce', 'CostLine')
    for item in Item.objects.using(db).all():
        Line.objects.using(db).filter(item=item.name).update(cost_item=item)
    Plan = apps.get_model('workforce', 'Plan')
    PV = apps.get_model('workforce', 'PlanVersion')
    for plan in Plan.objects.using(db).all():
        PV.objects.using(db).create(plan=plan, version=plan.version, headcount=plan.headcount, approved=plan.approved, basis=plan.basis)
    Budget = apps.get_model('workforce', 'Budget')
    BV = apps.get_model('workforce', 'BudgetVersion')
    for budget in Budget.objects.using(db).select_related('plan'):
        BV.objects.using(db).create(budget=budget, version=budget.version, amount=budget.amount, headcount_version=budget.plan.version, basis='迁移时保留现有批准结果')


class Migration(migrations.Migration):
    dependencies = [('workforce', '0005_costcategory_metricdefinition_and_more')]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
