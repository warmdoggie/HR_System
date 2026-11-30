from types import SimpleNamespace

from django.test import SimpleTestCase

from workforce import operating


class OverviewChartTests(SimpleTestCase):
    def row(self, name, people=None, cost=None, revenue=None, team_id=1):
        return dict(department=SimpleNamespace(name=name, team_id=team_id,
                    team=SimpleNamespace(name='团队') if team_id else None),
                    people=people, approved=None, annual_budget=None,
                    cost=cost, revenue=revenue, staffing_url='/', cost_url='/costs/')

    def charts(self, rows):
        return operating.overview_charts(dict(rows=rows, targets=[]))

    def test_each_metric_ranks_its_own_records_and_preserves_zero(self):
        result = self.charts([self.row('甲', 9, 20, None), self.row('乙', 3, 80, 0),
                              self.row('丙', None, None, 100)])
        self.assertIsNotNone(result.get('rankings'))
        people, costs, revenue = result['rankings']
        self.assertEqual([r['department'].name for r in people['rows']], ['甲', '乙'])
        self.assertEqual([r['value'] for r in costs['rows']], [80, 20])
        self.assertEqual([r['value'] for r in revenue['rows']], [100, 0])
        self.assertEqual([r['width'] for r in revenue['rows']], [100, 0])
        self.assertEqual([p['missing'] for p in result['rankings']], [1, 1, 1])

    def test_negative_costs_extend_left_of_zero_on_the_same_scale(self):
        result = self.charts([self.row('甲', cost=80), self.row('乙', cost=-20)])
        costs = result['rankings'][1]
        self.assertEqual(costs['zero'], 20)
        self.assertEqual([(r['left'], r['width']) for r in costs['rows']], [(20, 80), (0, 20)])

    def test_top_six_does_not_change_coverage_or_include_unknown_values(self):
        rows = [self.row(str(i), people=i) for i in range(8)] + [self.row('未知')]
        result = self.charts(rows)
        self.assertEqual([r['value'] for r in result['rankings'][0]['rows']], [7, 6, 5, 4, 3, 2])
        self.assertEqual(result['rankings'][0]['total'], 8)
        self.assertEqual(result['coverage'][0]['count'], 8)

    def test_heatmap_keeps_separate_teams_and_counts_zero_as_recorded(self):
        result = self.charts([self.row('甲', people=0, cost=0, revenue=0),
                              self.row('乙'), self.row('丙', team_id=2)])
        self.assertEqual([(r['name'], r['total']) for r in result['matrix']], [('团队', 2), ('团队', 1)])
        self.assertEqual([(c['count'], c['percent']) for c in result['matrix'][0]['cells']],
                         [(1, 50), (0, 0), (0, 0), (1, 50), (1, 50)])
        self.assertTrue(all(c['count'] == 0 for c in result['matrix'][1]['cells']))

    def test_empty_scope_has_no_ranked_records(self):
        result = self.charts([])
        self.assertTrue(all(not p['rows'] and p['missing'] == 0 for p in result['rankings']))
        self.assertEqual(result['matrix'], [])
        self.assertTrue(all(c['percent'] == 0 for c in result['coverage']))
