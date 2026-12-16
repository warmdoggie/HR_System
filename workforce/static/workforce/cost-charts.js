(() => {
  const chartData = id => JSON.parse(document.getElementById(id)?.textContent || 'null');
  const data = chartData('cost-chart-data');
  const departments = chartData('cost-period-chart-data');
  const yoy = chartData('cost-period-yoy-data');
  if (!data && !departments) return;
  if (typeof echarts === 'undefined') {
    document.querySelectorAll('.cost-chart').forEach(node => {node.textContent = '图表暂不可用，请展开明细查看金额。';});
    return;
  }
  const amount = value => value === null ? null : Number(value);
  const money = new Intl.NumberFormat('zh-CN', {minimumFractionDigits:2, maximumFractionDigits:2});
  const format = (value, suffix = '') => value === null ? '待录入' : `${money.format(value)} 元${suffix}`;
  const redraws = [];
  const colors = () => {
    const css = getComputedStyle(document.querySelector('.cost-budget') || document.documentElement);
    const token = name => css.getPropertyValue(name).trim();
    return {ink:token('--ink'), muted:token('--muted'), surface:token('--surface'), line:token('--line'),
      actual:token('--teal'), revenue:token('--chart-actual'), negative:token('--error')};
  };
  const tooltip = c => ({renderMode:'richText', confine:true, backgroundColor:c.surface,
    borderColor:c.line, textStyle:{color:c.ink, fontSize:12}});
  const scale = values => Math.max(...values.map(value => Math.abs(value || 0))) >= 10000 ? 10000 : 1;
  const axis = (values, c, suffix = '', percentage = false) => {
    const unit = percentage ? 1 : scale(values);
    return {type:'value', name:percentage ? '%' : (unit === 10000 ? '万元' : '元') + suffix, nameTextStyle:{color:c.muted},
      axisLabel:{color:c.muted, formatter:value => Number((value / unit).toFixed(2)).toLocaleString('zh-CN')},
      splitLine:{lineStyle:{color:c.line}}, splitNumber:4};
  };
  function chart(id, option) {
    const node = document.getElementById(id);
    if (!node) return null;
    let instance;
    const redraw = () => {
      if (!node.clientWidth || !node.clientHeight) return;
      if (instance) instance.resize();
      else instance = echarts.init(node, null, {renderer:'svg'});
      instance.setOption({animation:false, ...option(colors())}, true);
    };
    new ResizeObserver(redraw).observe(node);
    redraws.push(redraw);
    redraw();
    return redraw;
  }
  const categoryAxis = (names, c) => ({type:'category', inverse:true, data:names, axisTick:{show:false}, axisLine:{show:false},
    axisLabel:{color:c.ink, width:106, overflow:'truncate', fontSize:12}});
  function horizontal(names, values, c) {
    const unit = scale(values);
    return {
      grid:{left:8, right:70, top:22, bottom:24, containLabel:true},
      tooltip:{...tooltip(c), trigger:'axis', formatter:rows => `${rows[0].name}\n${format(values[rows[0].dataIndex])}`},
      xAxis:axis(values, c),
      yAxis:categoryAxis(names, c),
      series:[{type:'bar', barMaxWidth:22, data:values.map(value => ({value,
        itemStyle:{color:value < 0 ? c.negative : c.actual}})),
        label:{show:true, position:'right', color:c.ink, backgroundColor:c.surface, padding:[2, 3], fontSize:11,
          formatter:params => params.value === null ? '' : money.format(params.value / unit)},
        labelLayout:{hideOverlap:true}},
      {type:'scatter', symbolSize:7, tooltip:{show:false}, itemStyle:{color:c.actual},
        data:values.map((value, index) => value === 0 ? [0, index] : [null, index])}],
    };
  }
  if (departments) {
    const node = document.getElementById('cost-period-chart');
    node.style.height = `${Math.max(160, departments.length * 34 + 76)}px`;
    let perPerson = false;
    let compare = false;
    const redrawPeriod = chart('cost-period-chart', c => {
      const suffix = perPerson ? '/人' : '';
      const rows = compare ? yoy : departments;
      const revenue = rows.map(row => amount(perPerson ? row.per_capita : row.revenue));
      const cost = rows.map(row => amount(perPerson ? row.per_cost : row.cost));
      const values = [...revenue, ...cost];
      if (values.every(value => value === null)) {
        const text = compare ? '暂无可计算的同比' : '暂无人均数据';
        return {graphic:{type:'text', left:'center', top:'middle', style:{text, fill:c.muted, fontSize:13}}};
      }
      const unit = compare ? 1 : scale(values);
      const display = value => value === null ? '—' : compare ? `${money.format(value)}%` : format(value, suffix);
      return {
        grid:{left:8, right:70, top:38, bottom:24, containLabel:true},
        legend:{top:0, selectedMode:false, textStyle:{color:c.ink}},
        tooltip:{...tooltip(c), trigger:'axis', formatter:rows => {
          const index = rows[0].dataIndex;
          return `${departments[index].label}\n营收 ${display(revenue[index])}\n费用 ${display(cost[index])}`;
        }},
        xAxis:axis(values, c, suffix, compare),
        yAxis:categoryAxis(departments.map(row => row.label), c),
        series:[['营收', revenue, c.revenue], ['费用', cost, c.actual]].map(([name, data, color]) => ({
          type:'bar', name, data, itemStyle:{color}, barMaxWidth:11, barMinHeight:1,
          label:{show:true, position:'right', color:c.ink, fontSize:11,
            formatter:params => params.value === null ? '' : money.format(params.value / unit) + (compare ? '%' : '')},
          labelLayout:{hideOverlap:true},
        })),
      };
    });
    const updateChart = () => {
      const label = perPerson ? '各部门人均营收和人均费用' : '各部门营收和费用总额';
      node.setAttribute('aria-label', label + (compare ? '同比' : ''));
      redrawPeriod();
    };
    const controls = document.querySelectorAll('[data-cost-period]');
    controls.forEach(button => button.addEventListener('click', () => {
      perPerson = button.dataset.costPeriod === 'person';
      controls.forEach(control => control.setAttribute('aria-pressed', String(control === button)));
      updateChart();
    }));
    const yoyButton = document.querySelector('[data-cost-yoy]');
    yoyButton?.addEventListener('click', () => {
      compare = !compare;
      yoyButton.setAttribute('aria-pressed', String(compare));
      updateChart();
    });
  }
  let mode = 'actual';
  const redrawTrend = chart('cost-trend-chart', c => {
    const values = data.months.map(row => amount(row[mode]));
    const cumulative = mode === 'cumulative';
    const narrow = document.getElementById('cost-trend-chart').clientWidth < 400;
    return {
      grid:{left:8, right:narrow ? 26 : 12, top:35, bottom:12, containLabel:true},
      tooltip:{...tooltip(c), trigger:'axis', formatter:rows => {
        const row = data.months[rows[0].dataIndex];
        return `${row.month}\n${cumulative ? '年内已录累计' : '当月已录实际'}：${format(amount(row[mode]))}\n已有记录：${row.organizations}/${data.organization_count} 个组织${row.missing_organizations ? '（未录齐）' : ''}`;
      }},
      xAxis:{type:'category', data:data.months.map(row => row.month), name:narrow ? '月' : '',
        nameGap:6, nameTextStyle:{color:c.muted}, axisTick:{show:false},
        axisLine:{lineStyle:{color:c.line}}, axisLabel:{color:c.muted, interval:0, fontSize:11,
          formatter:(value, index) => `${Number(value.slice(5))}${narrow ? '' : '月'}${data.months[index].actual === null ? narrow ? '' : '\n未录' : data.months[index].missing_organizations ? '*' : ''}`}},
      yAxis:axis(values, c),
      series:[{type:cumulative ? 'line' : 'bar', data:values.map(value => ({value,
        itemStyle:{color:value < 0 ? c.negative : c.actual}})),
        barMaxWidth:30, symbolSize:7, connectNulls:false, smooth:false, lineStyle:{color:c.actual, width:2}},
      ...(cumulative ? [] : [{type:'scatter', symbolSize:7, itemStyle:{color:c.actual}, tooltip:{show:false},
        data:values.map((value, index) => [index, value === 0 ? 0 : null])}])],
    };
  });
  document.querySelectorAll('[data-cost-trend]').forEach(button => button.addEventListener('click', () => {
    mode = button.dataset.costTrend;
    document.querySelectorAll('[data-cost-trend]').forEach(control => control.setAttribute('aria-pressed', String(control === button)));
    const cumulative = mode === 'cumulative';
    document.getElementById('cost-trend-caption').textContent = cumulative
      ? '折线展示截至各月的已录累计；未录月份断开，累计仅含已录金额。'
      : '柱形展示当月已录费用；未录月份留空，零费用以圆点表示。';
    document.getElementById('cost-trend-chart').setAttribute('aria-label', cumulative ? '年内已录累计费用折线图' : '逐月已录实际费用柱形图');
    redrawTrend();
  }));
  const itemsNode = document.getElementById('cost-items-chart');
  if (itemsNode) itemsNode.style.height = `${Math.max(180, data.items.length * 38 + 60)}px`;
  chart('cost-items-chart', c => horizontal(data.items.map(row => row.item), data.items.map(row => amount(row.amount)), c));
  new MutationObserver(() => redraws.forEach(redraw => redraw())).observe(document.documentElement,
    {attributes:true, attributeFilter:['data-palette', 'data-theme', 'class']});
})();
