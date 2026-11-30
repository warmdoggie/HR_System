from datetime import date
from html.parser import HTMLParser

from django.contrib.auth import get_user_model
from django.test import TestCase

from workforce.models import Period, RevenueGoal, RevenueTeamAccess, RevenueUnit, StaffingDepartment, StaffingMember, StaffingRoster


class DivisionSelectParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_select = False
        self.group = None
        self.options = {}

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'select':
            self.in_select = attrs.get('name') == 'division'
        elif self.in_select and tag == 'optgroup':
            self.group = attrs['label']
        elif self.in_select and tag == 'option':
            self.options[attrs['value']] = (self.group, 'selected' in attrs)

    def handle_endtag(self, tag):
        if tag == 'select':
            self.in_select = False
        elif tag == 'optgroup':
            self.group = None


class StaffingDivisionTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('division-admin', password=None)
        self.client.force_login(self.user)
        self.period = Period.objects.create(month=date(2026, 11, 1))
        self.sales = StaffingDepartment.objects.get(name='美洲业务组')
        self.factory = StaffingDepartment.objects.get(name='仓库管理组')
        self.shared = StaffingDepartment.objects.get(name='C端仓储部')
        self.roster(self.sales, '业务客户事业部', '业务人员', '业务员')
        self.roster(self.factory, '订单统筹事业部', '工厂人员', '收货')
        self.roster(self.shared, '订单统筹事业部', '共享人员', '包装')

    def roster(self, department, division, name, position):
        roster = StaffingRoster.objects.create(department=department, period=self.period,
            first_organization=division, source='测试花名册', as_of=date(2026, 11, 12),
            positions={position: 1}, people_initialized=True)
        StaffingMember.objects.create(roster=roster, name=name, position=position)
        return roster

    def dashboard(self, **params):
        response = self.client.get('/headcount/planning/', dict(month='2026-11', **params))
        self.assertEqual(response.status_code, 200)
        return response

    def test_target_groups_without_rosters_stay_in_their_division_and_update_live(self):
        europe = StaffingDepartment.objects.get(name='欧洲业务组')
        asia = StaffingDepartment.objects.get(name='欧亚组')
        RevenueGoal.objects.create(unit=self.sales.revenue_unit, period=self.period, value=10, per_capita_value=1)
        RevenueGoal.objects.create(unit=europe.revenue_unit, period=self.period, value=10, per_capita_value=1)
        goal = RevenueGoal.objects.create(unit=asia.revenue_unit, period=self.period, value=10, per_capita_value=2)
        before = list(StaffingRoster.objects.order_by('pk').values())
        response = self.dashboard(division='业务客户事业部')
        rows = {row['id']: row for row in response.context['staffing_dashboard']['departments']}
        self.assertIn(asia.pk, rows)
        self.assertEqual((rows[self.sales.pk]['suggested'], rows[europe.pk]['suggested'], rows[asia.pk]['suggested']), (10, 10, 5))
        self.assertIsNone(rows[asia.pk]['actual'])
        self.assertEqual(rows[asia.pk]['people'], [])
        self.assertIsNone(rows[asia.pk]['approved'])
        goal.value = 12
        goal.save()
        rows = {row['id']: row for row in self.dashboard(division='业务客户事业部').context['staffing_dashboard']['departments']}
        self.assertEqual(rows[asia.pk]['suggested'], 6)
        self.assertEqual(list(StaffingRoster.objects.order_by('pk').values()), before)

    def test_top_level_uses_real_divisions_and_scopes_groups(self):
        response = self.dashboard(division='业务客户事业部')
        self.assertIn('staffing_divisions', response.context)
        self.assertEqual(response.context['staffing_division'], '业务客户事业部')
        names = [row['name'] for row in response.context['staffing_dashboard']['departments']]
        self.assertEqual(names, ['美洲业务组', '欧洲业务组', '欧亚组', '国际站包材项目部', '国际站现货轻定制组', '中东业务组'])
        choices = [row['name'] for row in response.context['staffing_divisions']]
        self.assertIn('订单统筹事业部', choices)
        self.assertNotIn('义乌 toB', choices)
        self.assertNotIn('共享支持', choices)
        self.assertContains(response, 'name="division"')
        self.assertNotContains(response, 'aria-label="选择团队"')

    def test_one_division_combines_its_groups_across_previous_modules(self):
        response = self.dashboard(division='订单统筹事业部')
        rows = response.context['staffing_dashboard']['departments']
        self.assertEqual({row['id'] for row in rows}, {self.factory.pk, self.shared.pk})
        self.assertEqual(sum(row['actual'] for row in rows), 2)
        self.assertEqual({person['name'] for row in rows for person in row['people']}, {'工厂人员', '共享人员'})

    def test_division_select_groups_by_team_with_legacy_editor_parameters(self):
        c_team = RevenueUnit.objects.get(is_team=True, name='义乌 toC')
        hangzhou = RevenueUnit.objects.get(is_team=True, name='杭州')
        for name, team in [('渠道运营事业部', c_team), ('AI数智化事业部', hangzhou), ('公司管理层', None)]:
            department = StaffingDepartment.objects.create(name='分组测试' + name, group=name, team=team)
            self.roster(department, name, name + '人员', '专员')
        for extra in ({}, {'edit': '1', 'department': self.factory.pk}):
            with self.subTest(extra=extra):
                response = self.dashboard(division='订单统筹事业部', **extra)
                parser = DivisionSelectParser()
                parser.feed(response.content.decode())
                self.assertEqual(parser.options, {
                    '业务客户事业部': ('B端', False),
                    '产品项目事业部': ('B端', False),
                    '渠道运营部': ('B端', False),
                    '订单统筹事业部': ('B端', True),
                    '渠道运营事业部': ('C端', False),
                    'AI数智化事业部': ('杭州', False),
                    '既有营收部门': ('杭州', False),
                    '公司管理层': ('公司/共享', False),
                    '__unassigned__': ('待确认目录', False),
                })

    def test_combining_divisions_does_not_expand_personnel_permissions(self):
        user = get_user_model().objects.create_user('division-b-manager')
        RevenueTeamAccess.objects.create(user=user, team=self.factory.team)
        self.client.force_login(user)
        rows = self.dashboard(division='订单统筹事业部').context['staffing_dashboard']['departments']
        own = next(row for row in rows if row['id'] == self.factory.pk)
        shared = next(row for row in rows if row['id'] == self.shared.pk)
        self.assertEqual(own['people'][0]['name'], '工厂人员')
        self.assertEqual(shared['people'], [])
        self.assertIsNone(shared['actual'])
        self.assertFalse(shared['can_edit'])

    def test_unmatched_legacy_catalogue_is_kept_separate_without_reusing_demo_actuals(self):
        response = self.dashboard(division='__unassigned__')
        rows = response.context['staffing_dashboard']['departments']
        self.assertNotIn(self.sales.pk, [row['id'] for row in rows])
        self.assertNotIn(StaffingDepartment.objects.get(name='欧洲业务组').pk, [row['id'] for row in rows])
        hr = next(row for row in rows if row['name'] == '人事部')
        self.assertIsNone(hr['actual'])
        self.assertEqual(hr['jobs'], [])

    def test_old_department_links_select_the_correct_division(self):
        response = self.dashboard(team=self.shared.team_id or 'shared', department=self.shared.pk)
        self.assertEqual(response.context['staffing_division'], '订单统筹事业部')
        self.assertEqual(response.context['staffing_dashboard']['selected'], self.shared.pk)
        mismatch = self.client.get('/headcount/planning/', dict(month='2026-11',
            division='业务客户事业部', department=self.factory.pk))
        self.assertEqual(mismatch.status_code, 404)

    def test_creation_response_returns_division_for_correct_navigation(self):
        response = self.client.post('/headcount/people/', dict(action='department', period=self.period.pk,
            team=self.sales.team_id, group='业务客户事业部', name='新增小组'))
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json().get('division'), '业务客户事业部')

    def test_month_switch_recovers_when_the_current_division_is_absent_in_that_month(self):
        Period.objects.create(month=date(2026, 10, 1))
        response = self.client.get('/headcount/planning/', dict(month='2026-10', division='__unassigned__'))
        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(response.context['staffing_division'], '__unassigned__')
        invalid = self.client.get('/headcount/planning/', dict(month='2026-10', division='不存在的组织分类'))
        self.assertEqual(invalid.status_code, 404)
