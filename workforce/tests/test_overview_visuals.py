from datetime import date
from django.contrib.auth import get_user_model
from django.test import TestCase

from workforce import models as m
from workforce import operating


class OrganizationVisualTests(TestCase):
    def test_hierarchy_and_members_share_scope_and_exclude_departed_people(self):
        period = m.Period.objects.create(month=date(2027, 1, 1))
        team = m.RevenueUnit.objects.create(name='团队', is_team=True)
        department = m.StaffingDepartment.objects.create(name='甲组', group='部门', team=team)
        other = m.StaffingDepartment.objects.create(name='乙组', group='部门', team=team)
        roster = m.StaffingRoster.objects.create(period=period, department=department,
            as_of=period.month, people_initialized=True)
        outsider = m.StaffingRoster.objects.create(period=period, department=other,
            as_of=period.month, people_initialized=True)
        member = m.StaffingMember.objects.create(roster=roster, name='在岗', position='设计')
        m.StaffingMember.objects.create(roster=roster, name='已离职', left_on=period.month)
        m.StaffingMember.objects.create(roster=outsider, name='不可见')
        builder = getattr(operating, 'organization_visuals', None)
        self.assertIsNotNone(builder)
        result = builder([dict(department=department, group='快照部门', people=1)], period)
        self.assertEqual([p['name'] for p in result['members']], ['在岗'])
        self.assertEqual(result['members'][0]['id'], str(member.pk))
        self.assertEqual(result['members'][0]['department'], str(department.pk))
        self.assertEqual(result['hierarchy'][0]['value'], 1)
        self.assertEqual(result['hierarchy'][0]['children'][0]['name'], '快照部门')
        self.assertEqual(result['hierarchy'][0]['children'][0]['children'][0]['name'], '甲组')
        self.assertNotIn('identity_hash', result['members'][0])

    def test_summary_only_roster_is_not_fabricated_as_named_members(self):
        period = m.Period.objects.create(month=date(2027, 1, 1))
        department = m.StaffingDepartment.objects.create(name='汇总组')
        builder = getattr(operating, 'organization_visuals', None)
        self.assertIsNotNone(builder)
        result = builder([dict(department=department, group='', people=5)], period)
        self.assertEqual(result['total'], 5)
        self.assertEqual(result['members'], [])
        self.assertEqual(result['unnamed'], 5)


class WaterfallTests(TestCase):
    def setUp(self):
        self.before = m.Period.objects.create(month=date(2026, 12, 1))
        self.after = m.Period.objects.create(month=date(2027, 1, 1))
        self.org = m.Organization.objects.create(code='WF', name='成本组')
        self.batch = m.ImportBatch.objects.create(committed=True, owner=get_user_model().objects.create_user('waterfall'))

    def line(self, period, item, amount):
        return m.CostLine.objects.create(period=period, organization=self.org, item=item,
            amount=amount, kind='direct', source_system='WATERFALL',
            source_id=f'{period.pk}-{item}', batch=self.batch, source_row=2)

    def build(self):
        builder = getattr(operating, 'cost_waterfall', None)
        self.assertIsNotNone(builder)
        return builder([self.org], self.after)

    def test_item_deltas_reconcile_to_current_total_across_year_boundary(self):
        self.line(self.before, '工资', 200)
        self.line(self.before, '福利', 100)
        self.line(self.after, '工资', 300)
        self.line(self.after, '福利', 50)
        rows = self.build()['rows']
        self.assertEqual([(r['label'], r['start'], r['end']) for r in rows],
                         [('2026-12', 0, 300), ('工资', 300, 400), ('福利', 400, 350), ('2027-01', 0, 350)])

    def test_missing_month_is_not_zero_but_recorded_zero_is_comparable(self):
        self.line(self.after, '工资', 0)
        self.assertEqual(self.build()['rows'], [])
        self.line(self.before, '工资', 0)
        self.assertEqual([r['end'] for r in self.build()['rows']], [0, 0])

    def test_incomplete_scope_does_not_invent_a_cost_increase(self):
        self.line(self.before, '工资', 200)
        self.line(self.after, '工资', 300)
        other = m.Organization.objects.create(code='WF-OTHER', name='未填组')
        builder = getattr(operating, 'cost_waterfall', None)
        self.assertIsNotNone(builder)
        self.assertEqual(builder([self.org, other], self.after)['rows'], [])
