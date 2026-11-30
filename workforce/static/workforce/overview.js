(() => {
  const dashboard = document.querySelector('.ov-dashboard');
  if (!dashboard) return;
  const selector = dashboard.querySelector('#ranking-metric');
  if (selector) selector.addEventListener('change', () => {
    dashboard.querySelectorAll('.ov-ranking-view').forEach(panel => {
      panel.hidden = panel.dataset.metric !== selector.value;
    });
  });
  dashboard.querySelectorAll('[data-open-details]').forEach(link => link.addEventListener('click', () => {
    dashboard.querySelector('#operating-details').open = true;
  }));

  const container = dashboard.querySelector('#overview-financial-chart');
  if (!container) return;
  const records = JSON.parse(document.getElementById('overview-financial-data').textContent);
  const rows = records.map(row => ({...row,
    cost: row.cost === null ? null : Number(row.cost),
    budget: row.budget === null ? null : Number(row.budget)}));
  const money = new Intl.NumberFormat('zh-CN', {minimumFractionDigits:2, maximumFractionDigits:2});
  const ns = 'http://www.w3.org/2000/svg';
  function add(parent, tag, attrs, text) {
    const element = document.createElementNS(ns, tag);
    Object.entries(attrs).forEach(([key, value]) => element.setAttribute(key, value));
    if (text !== undefined) element.textContent = text;
    parent.appendChild(element);
    return element;
  }
  function draw() {
    const width = container.clientWidth;
    if (!width) return;
    const values = rows.flatMap(row => [row.cost, row.budget]).filter(value => value !== null);
    const min = Math.min(0, ...values), max = Math.max(0, ...values);
    const extent = max - min || 1;
    const low = min < 0 ? min - extent * .12 : 0;
    const high = max > 0 ? max + extent * .15 : (min < 0 ? 0 : 1);
    const unit = Math.max(Math.abs(low), high) >= 10000 ? 10000 : 1;
    const axis = value => new Intl.NumberFormat('zh-CN', {maximumFractionDigits:2}).format(value / unit);
    const ticks = [low, (low + high) / 2, high];
    const left = Math.max(48, ...ticks.map(value => axis(value).length * 7 + 12));
    const right = width - 12, top = 30, bottom = 220, height = 268;
    const step = (right - left) / rows.length;
    const x = index => left + step * (index + .5);
    const y = value => bottom - (value - low) / (high - low) * (bottom - top);
    container.replaceChildren();
    const svg = add(container, 'svg', {viewBox:`0 0 ${width} ${height}`, height, class:'ov-financial-svg', role:'img', 'aria-label':'各月实际成本柱形与批准月度预算折线；缺失月份留空，具体金额见下方数值表'});
    add(svg, 'text', {x:left, y:15}, unit === 10000 ? '万元' : '元');
    ticks.forEach(value => {
      add(svg, 'line', {x1:left, x2:right, y1:y(value), y2:y(value), class:'ov-financial-grid'});
      add(svg, 'text', {x:left-8, y:y(value)+4, 'text-anchor':'end'}, axis(value));
    });
    if (low < 0 && high > 0) add(svg, 'line', {x1:left, x2:right, y1:y(0), y2:y(0), class:'ov-financial-grid'});
    let previous = null;
    rows.forEach((row, index) => {
      if (row.cost !== null) {
        const barWidth = Math.min(38, step*.45);
        const mark = row.cost === 0
          ? add(svg, 'circle', {cx:x(index), cy:y(0), r:3, class:'ov-cost-bar'})
          : add(svg, 'rect', {x:x(index)-barWidth/2, y:Math.min(y(0),y(row.cost)), width:barWidth, height:Math.abs(y(0)-y(row.cost)), rx:2, class:'ov-cost-bar'});
        add(mark, 'title', {}, `${row.month} 实际成本 ${money.format(row.cost)} 元`);
      }
      if (row.budget !== null) {
        if (previous !== null) add(svg, 'line', {x1:x(index-1), y1:y(previous), x2:x(index), y2:y(row.budget), class:'ov-budget-line'});
        const point = add(svg, 'circle', {cx:x(index), cy:y(row.budget), r:4, class:'ov-budget-point'});
        add(point, 'title', {}, `${row.month} 月度预算 ${money.format(row.budget)} 元`);
      }
      previous = row.budget;
      if (step >= 55 || index % 2 === 0 || index === rows.length-1) {
        add(svg, 'text', {x:x(index), y:bottom+22, 'text-anchor':'middle'}, step >= 55 ? row.month : row.month.slice(5)+'月');
      }
    });
  }
  new ResizeObserver(draw).observe(container);
  draw();
})();
