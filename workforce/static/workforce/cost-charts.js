(() => {
  const source = document.getElementById('cost-chart-data');
  if (!source) return;
  if (typeof echarts === 'undefined') {
    document.querySelectorAll('.cost-chart').forEach(node => {node.textContent = '图表暂不可用，请展开明细查看金额。';});
    return;
  }
  const data = JSON.parse(source.textContent);
  const amount = value => value === null ? null : Number(value);
  const money = new Intl.NumberFormat('zh-CN', {minimumFractionDigits:2, maximumFractionDigits:2});
  const format = value => value === null ? '待录入' : `${money.format(value)} 元`;
  const redraws = [];
  const colors = () => {
    const css = getComputedStyle(document.querySelector('.cost-budget'));
    const token = name => css.getPropertyValue(name).trim();
    return {ink:token('--ink'), muted:token('--muted'), surface:token('--surface'), line:token('--line'),
      actual:token('--teal'), budget:token('--chart-actual'), negative:token('--error')};
  };
  const tooltip = c => ({renderMode:'richText', confine:true, backgroundColor:c.surface,
    borderColor:c.line, textStyle:{color:c.ink, fontSize:12}});
  const scale = values => Math.max(...values.map(value => Math.abs(value || 0))) >= 10000 ? 10000 : 1;
  const axis = (values, c) => {
    const unit = scale(values);
    return {type:'value', name:unit === 10000 ? '万元' : '元', nameTextStyle:{color:c.muted},
      axisLabel:{color:c.muted, formatter:value => Number((value / unit).toFixed(2)).toLocaleString('zh-CN')},
      splitLine:{lineStyle:{color:c.line}}, splitNumber:4};
  };
  function chart(id, option) {
    const node = document.getElementById(id);
    if (!node) return null;
    const instance = echarts.init(node, null, {renderer:'svg'});
    const redraw = () => {instance.resize(); instance.setOption({animation:false, ...option(colors())}, true);};
    new ResizeObserver(redraw).observe(node);
    redraws.push(redraw);
    redraw();
    return redraw;
  }
  function horizontal(names, values, c, itemColors) {
    const unit = scale(values);
    return {
      grid:{left:8, right:70, top:22, bottom:24, containLabel:true},
      tooltip:{...tooltip(c), trigger:'axis', formatter:rows => `${rows[0].name}\n${format(values[rows[0].dataIndex])}`},
      xAxis:axis(values, c),
      yAxis:{type:'category', inverse:true, data:names, axisTick:{show:false}, axisLine:{show:false},
        axisLabel:{color:c.ink, width:100, overflow:'truncate', fontSize:12}},
      series:[{type:'bar', barMaxWidth:22, data:values.map((value, index) => ({value,
        itemStyle:{color:value < 0 ? c.negative : itemColors[index % itemColors.length]}})),
        label:{show:true, position:'right', color:c.ink, backgroundColor:c.surface, padding:[2, 3], fontSize:11,
          formatter:params => params.value === null ? '' : money.format(params.value / unit)},
        labelLayout:{hideOverlap:true}},
      {type:'scatter', symbolSize:7, tooltip:{show:false}, itemStyle:{color:c.actual},
        data:values.map((value, index) => value === 0 ? [0, index] : [null, index])}],
    };
  }
  chart('cost-annual-chart', c => horizontal(['年度预算', '累计实支'],
    [amount(data.annual_budget), amount(data.actual)], c, [c.budget, c.actual]));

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
  chart('cost-items-chart', c => horizontal(data.items.map(row => row.item), data.items.map(row => amount(row.amount)), c, [c.actual]));
  new MutationObserver(() => redraws.forEach(redraw => redraw())).observe(document.documentElement,
    {attributes:true, attributeFilter:['data-palette', 'data-theme', 'class']});
})();
