import assert from 'node:assert/strict';
import test from 'node:test';
import {amountCents, displayCents, targetChartData, groupTargetRows} from '../../static/workforce/revenue-targets.js';

test('empty goals stay pending and explicit zero remains zero', () => {
  assert.equal(amountCents(''), null);
  assert.equal(amountCents('0'), 0n);
  assert.equal(amountCents('.50'), 50n);
  assert.equal(amountCents('-1'), null);
  assert.equal(amountCents('1.001'), null);
  assert.equal(amountCents('1e3'), 100000n);
  assert.equal(amountCents('1.2e-1'), 12n);
  assert.equal(amountCents('1e-3'), null);
  assert.equal(amountCents('1e1000000'), null);
});

test('large department totals and gaps keep exact cents', () => {
  const total = amountCents('99999999999999.99') + amountCents('0.01');
  assert.equal(displayCents(total), '100,000,000,000,000.00');
  assert.equal(displayCents(amountCents('100.00') - amountCents('100.01')), '-0.01');
  assert.equal(displayCents(0n), '0.00');
});

test('charts scale revenue and per-capita targets independently and expose over-allocation', () => {
  const result = targetChartData('100', [
    {name: '美洲业务组', value: '10', perCapita: '1', sameDates: true},
    {name: '欧洲业务组', value: '50', perCapita: '4', sameDates: true},
    {name: '国际站渠道部', value: '50', perCapita: '2', sameDates: true},
  ]);
  assert.equal(result.whole, 10000n);
  assert.equal(result.total, 11000n);
  assert.equal(result.gap, -1000n);
  assert.equal(result.rows[0].valueWidth, 20);
  assert.equal(result.rows[0].perCapitaWidth, 25);
  assert.equal(result.rows[1].valueWidth, 100);
  assert.equal(result.rows[1].perCapitaWidth, 100);
});

test('chart values distinguish missing, zero and exact cents without inventing totals', () => {
  const empty = targetChartData('', []);
  assert.equal(empty.whole, null);
  assert.equal(empty.total, null);
  assert.equal(empty.gap, null);
  const result = targetChartData('0.30', [
    {name: '零目标', value: '0', perCapita: '', sameDates: true},
    {name: '未填写', value: '', perCapita: '0', sameDates: true},
    {name: '一组', value: '0.10', perCapita: '0.01', sameDates: true},
    {name: '二组', value: '0.20', perCapita: '0.02', sameDates: true},
  ]);
  assert.equal(result.total, 30n);
  assert.equal(result.gap, 0n);
  assert.equal(result.missing, 2);
  assert.equal(result.rows[0].value, 0n);
  assert.equal(result.rows[0].valueWidth, 0);
  assert.equal(result.rows[1].value, null);
  assert.equal(result.rows[2].valueWidth, 50);
  const zero = targetChartData('0', [{name: '零目标', value: '0', perCapita: '0', sameDates: true}]);
  assert.equal(zero.rows[0].valueWidth, 0);
  assert.equal(zero.rows[0].perCapitaWidth, 0);
});

test('charts retain individual values but withhold sums across different target periods', () => {
  const result = targetChartData('100', [
    {name: '同期', value: '10', perCapita: '1', sameDates: true},
    {name: '不同期限', value: '50', perCapita: '2', sameDates: false},
  ]);
  assert.equal(result.total, null);
  assert.equal(result.gap, null);
  assert.equal(result.differentDates, true);
  assert.equal(result.rows[1].value, 5000n);
});

test('department shares use the filled department total rather than the overall target', () => {
  const result = targetChartData('100000000', [
    {name: '一组', value: '10', perCapita: '', sameDates: true},
    {name: '二组', value: '30', perCapita: '1', sameDates: true},
    {name: '待填', value: '', perCapita: '1', sameDates: true},
    {name: '零目标', value: '0', perCapita: '0', sameDates: true},
  ]);
  assert.equal(result.total, 4000n);
  assert.deepEqual(result.rows.map(row => row.valueShare), [25, 75, null, 0]);
  const large = targetChartData('0', [
    {value: '99999999999999.99', perCapita: '0', sameDates: true},
    {value: '99999999999999.99', perCapita: '0', sameDates: true},
  ]);
  assert.deepEqual(large.rows.map(row => row.valueShare), [50, 50]);
});

test('department shares stay unavailable for zero totals or different periods', () => {
  for (const rows of [
    [{value: '0', perCapita: '0', sameDates: true}],
    [{value: '', perCapita: '', sameDates: true}],
    [{value: '10', perCapita: '1', sameDates: true}, {value: '30', perCapita: '1', sameDates: false}],
  ]) {
    assert.ok(targetChartData('100', rows).rows.every(row => row.valueShare === null));
  }
});


test('division subtotals count leaves once and keep unknown separate from zero', () => {
  const data = targetChartData('100', [
    {name:'美洲', group:'业务客户事业部', value:'10.01', perCapita:'1', sameDates:true},
    {name:'欧洲', group:'业务客户事业部', value:'20.02', perCapita:'2', sameDates:true},
    {name:'国际站', group:'渠道运营部', value:'0', perCapita:'0', sameDates:true},
    {name:'研发', group:'产品项目事业部', value:'', perCapita:'', sameDates:true},
  ]);
  const groups = groupTargetRows(data.rows);
  assert.deepEqual(groups.map(group => [group.name, group.total, group.missing]), [
    ['业务客户事业部',3003n,0], ['渠道运营部',0n,0], ['产品项目事业部',null,1],
  ]);
  assert.equal(data.total,3003n);
  assert.equal(groups[0].rows.length,2);
});

test('division totals stay unavailable for conflicting dates and unknown affiliation stays explicit', () => {
  const rows = targetChartData('100', [
    {name:'甲', group:'产品项目事业部', value:'10', perCapita:'1', sameDates:true},
    {name:'乙', group:'产品项目事业部', value:'20', perCapita:'1', sameDates:false},
    {name:'新增部门', value:'5', perCapita:'1', sameDates:true},
  ]).rows;
  const groups = groupTargetRows(rows);
  assert.equal(groups[0].total,null);
  assert.equal(groups[1].name,'未分类部门');
  assert.equal(groups[1].total,500n);
});
