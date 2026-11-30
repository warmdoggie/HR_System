(() => {
  const root = document.querySelector('[data-budget-dashboard]');
  const source = document.getElementById('budget-dashboard-data');
  if (!root || !source) return;
  const data = JSON.parse(source.textContent);
  const divisions = data.divisions;
  const labels = ['工资薪酬', '企业社保公积金', '福利预算', '招聘预算'];
  const escape = value => String(value).replace(/[&<>"']/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[char]);
  const money = cents => (cents / 100).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const wan = cents => (cents / 1000000).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const share = (part, total) => total > 0 ? `${(part / total * 100).toFixed(1)}%` : '—';
  const sumComponents = groups => labels.map((_, index) => groups.reduce((sum, group) => sum + group.components[index], 0));
  let selectedDivision = divisions.length === 1 ? 0 : null;
  let selectedGroup = null;
  let selectedComponent = null;

  root.querySelector('[data-stat=base]').textContent = data.groups ? money(data.components[0]) : '—';
  root.querySelector('[data-stat=employer]').textContent = data.groups ? money(data.components[1]) : '—';

  function groupChart(items, total) {
    const element = root.querySelector('[data-group-chart]');
    const scaleElement = root.querySelector('[data-group-scale]');
    if (!items.length) {
      element.innerHTML = `<p class="bd-empty">当前范围暂无已保存预算，请导入预算表或切换版本。</p>`;
      scaleElement.innerHTML = '';
      return;
    }
    const highest = Math.max(...items.map(item => item.total), 1);
    const power = 10 ** Math.floor(Math.log10(highest));
    const limit = ([1, 2, 5, 10].find(step => step * power >= highest) || 10) * power;
    scaleElement.innerHTML = [0, limit / 2, limit].map(value => `<span>${wan(value)}</span>`).join('');
    element.innerHTML = items.map(item => {
      return `<button type="button" class="bd-bar-row" data-group="${escape(item.id)}" aria-pressed="${item.id === selectedGroup}" aria-label="查看${escape(item.name)}，预算${money(item.total)}元，${item.count}人"><span class="bd-bar-label" title="${escape(item.name)}">${escape(item.name)}<small>${item.count} 人</small></span><span class="bd-bar-track" aria-hidden="true"><span class="bd-bar-fill" style="--bar-width:${item.total / limit * 100}%"></span></span><span class="bd-bar-value" title="${money(item.total)} 元">${wan(item.total)}<small>${share(item.total, total)}</small></span></button>`;
    }).join('');
  }

  function partition(items, x, y, width, height) {
    if (items.length === 1) return [{ item: items[0], x, y, width, height }];
    const total = items.reduce((sum, item) => sum + item.total, 0);
    let cut = 1;
    let first = items[0].total;
    while (cut < items.length - 1 && Math.abs(first + items[cut].total - total / 2) < Math.abs(first - total / 2)) {
      first += items[cut].total;
      cut++;
    }
    const ratio = first / total;
    if (width >= height) {
      return [...partition(items.slice(0, cut), x, y, width * ratio, height),
        ...partition(items.slice(cut), x + width * ratio, y, width * (1 - ratio), height)];
    }
    return [...partition(items.slice(0, cut), x, y, width, height * ratio),
      ...partition(items.slice(cut), x, y + height * ratio, width, height * (1 - ratio))];
  }

  function renderTreemap() {
    const element = root.querySelector('[data-treemap]');
    const division = selectedDivision === null ? null : divisions[selectedDivision];
    const items = division ? division.groups : divisions;
    const total = division ? division.total : data.total;
    root.querySelector('[data-map-back]').hidden = selectedDivision === null;
    root.querySelector('[data-map-scope]').textContent = division ? `部门 / ${division.name} · 业务组分布` : '全部部门 · 年度预算占比';
    root.querySelector('[data-division-note]').textContent = division ? '矩形面积表示占本部门预算的比重；点击业务组联动费用与预算明细。' : '矩形面积表示占当前范围预算的比重；点击部门下钻到业务组。';
    if (!items.length) {
      element.innerHTML = `<p class="bd-empty">当前范围暂无已保存预算，请导入预算表或切换版本。</p>`;
      return;
    }
    const attribute = item => division ? `data-map-group="${escape(item.id)}"` : `data-division="${divisions.indexOf(item)}"`;
    const positive = items.filter(item => item.total > 0);
    const zero = items.filter(item => item.total === 0);
    const width = element.clientWidth;
    const height = element.clientHeight;
    const map = positive.length ? partition(positive, 0, 0, width, height) : [];
    element.innerHTML = map.map(({ item, x, y, width: w, height: h }, index) => {
      const compact = w < 150 || h < 110;
      const tiny = w < 92 || h < 64;
      const title = `${item.name}，${money(item.total)}元，占比${share(item.total, total)}，${item.count}人`;
      return `<button type="button" class="bd-map-tile${compact ? ' bd-map-compact' : ''}${tiny ? ' bd-map-tiny' : ''}" data-treemap-item ${attribute(item)} aria-pressed="${Boolean(division && item.id === selectedGroup)}" aria-label="${escape(title)}" title="${escape(title)}" style="left:${x / width * 100}%;top:${y / height * 100}%;width:${w / width * 100}%;height:${h / height * 100}%;--tile-tint:${16 + index % 5 * 6}%"><span class="bd-map-content"><span class="bd-map-name">${escape(item.name)}</span><strong>${wan(item.total)}<small>万元</small></strong><span class="bd-map-meta">${share(item.total, total)} · ${item.count} 人</span></span></button>`;
    }).join('') || '<p class="bd-empty">当前范围预算合计为0，暂无可按金额绘制的面积。</p>';
    root.querySelector('[data-map-zero]').innerHTML = zero.length ? `<span>零预算：</span>${zero.map(item => `<button type="button" class="text-button" ${attribute(item)}>${escape(item.name)} · 0.00元</button>`).join('')}` : '';
  }

  function renderDetails(division, group) {
    const groups = group ? [group] : division ? division.groups : divisions.flatMap(row => row.groups);
    const name = group ? group.name : division ? division.name : '全部部门';
    const components = sumComponents(groups);
    const total = components.reduce((sum, value) => sum + value, 0);
    root.querySelector('[data-component-scope]').textContent = `${name} · 金额单位：元`;
    const people = groups.flatMap(row => (row.entries).filter(person => selectedComponent === null || person.components[selectedComponent] > 0).map(person => ({ ...person, group: row.name })));
    root.querySelector('[data-member-scope]').textContent = `${name} · ${people.length} 条岗位职级记录${selectedComponent === null ? '' : ` · ${labels[selectedComponent]}`}`;
    root.querySelector('[data-show-division]').hidden = !group;
    const componentChart = root.querySelector('[data-component-chart]');
    if (!groups.length) {
      componentChart.innerHTML = '<p class="bd-empty">暂无费用构成。</p>';
    } else {
      let offset = 0;
      const segments = components.map((value, index) => {
        if (!value || !total) return '';
        const size = value / total * 100;
        const segment = `<circle cx="100" cy="100" r="80" pathLength="100" stroke="var(--bd-cost-${index})" stroke-dasharray="${size} ${100 - size}" stroke-dashoffset="${-offset}" data-ring-segment="${index}" role="button" tabindex="0" aria-label="${labels[index]}，${money(value)}元，占${share(value, total)}" aria-pressed="${selectedComponent === index}" style="opacity:${selectedComponent === null || selectedComponent === index ? 1 : .25}"><title>${labels[index]}：${money(value)}元，${share(value, total)}</title></circle>`;
        offset += size;
        return segment;
      }).join('');
      componentChart.innerHTML = `<div class="bd-ring"><svg viewBox="0 0 200 200" aria-label="费用构成环形图"><circle class="bd-ring-track" cx="100" cy="100" r="80"></circle><g transform="rotate(-90 100 100)">${segments}</g></svg><div class="bd-ring-center"><small>预算合计 / 元</small><strong data-ring-total>${money(total)}</strong></div></div><div class="bd-component-list">${components.map((value, index) => `<button type="button" class="bd-component-row" data-component="${index}" aria-pressed="${selectedComponent === index}" aria-label="查看${labels[index]}预算明细"><span><i style="background:var(--bd-cost-${index})" aria-hidden="true"></i>${labels[index]}</span><strong>${money(value)}</strong><small>${share(value, total)}</small></button>`).join('')}</div>`;
    }
    root.querySelector('.bd-member-table').dataset.component = selectedComponent === null ? '' : String(selectedComponent);
    root.querySelector('[data-member-rows]').innerHTML = people.map(person => `<tr><td>${escape(person.name)}</td><td>${escape(person.group)}</td><td>${escape(person.grade || '待补充')}</td><td class="num">${person.months}</td><td class="num">${person.existing}</td><td class="num">${person.additional ?? '—'}</td><td class="num">${person.actual === null ? '历史口径' : money(person.actual)}</td><td class="num">${person.median === null ? '—' : money(person.median)}</td>${person.components.map(value => `<td class="num">${money(value)}</td>`).join('')}<td class="num">${money(person.total)}</td><td>${escape(person.version)}</td></tr>`).join('') || `<tr><td colspan="14" class="empty">暂无岗位职级预算明细。</td></tr>`;
  }

  function render() {
    const division = selectedDivision === null ? null : divisions[selectedDivision];
    const groups = division ? division.groups : divisions.flatMap(row => row.groups).sort((a, b) => b.total - a.total);
    const group = groups.find(row => row.id === selectedGroup);
    renderTreemap();
    groupChart(groups, division ? division.total : data.total);
    root.querySelector('[data-group-scope]').textContent = `${division ? division.name : '全部部门'} · ${groups.length} 个业务组`;
    renderDetails(division, group);
  }

  root.addEventListener('click', event => {
    const division = event.target.closest('[data-division]');
    const group = event.target.closest('[data-group], [data-map-group]');
    const component = event.target.closest('.bd-component-row[data-component], [data-ring-segment]');
    if (division) {
      selectedDivision = Number(division.dataset.division);
      selectedGroup = null;
      selectedComponent = null;
      render();
      root.querySelector('[data-map-back]').focus({ preventScroll: true });
    } else if (group) {
      const id = group.dataset.group || group.dataset.mapGroup;
      selectedDivision = divisions.findIndex(row => row.groups.some(item => item.id === id));
      selectedGroup = id === selectedGroup ? null : id;
      selectedComponent = null;
      render();
      root.querySelector(`[data-map-group="${CSS.escape(id)}"]`)?.focus({ preventScroll: true });
    } else if (event.target.closest('[data-map-back]')) {
      const previous = selectedDivision;
      selectedDivision = null;
      selectedGroup = null;
      selectedComponent = null;
      render();
      root.querySelector(`[data-division="${previous}"]`)?.focus({ preventScroll: true });
    } else if (event.target.closest('[data-show-division]')) {
      const previous = selectedGroup;
      selectedGroup = null;
      selectedComponent = null;
      render();
      root.querySelector(`[data-map-group="${CSS.escape(previous)}"]`)?.focus({ preventScroll: true });
    } else if (component) {
      const index = Number(component.dataset.component ?? component.dataset.ringSegment);
      selectedComponent = index === selectedComponent ? null : index;
      renderDetails(selectedDivision === null ? null : divisions[selectedDivision], divisions[selectedDivision]?.groups.find(row => row.id === selectedGroup));
      root.querySelector('[data-member-details]').open = true;
      root.querySelector(`.bd-component-row[data-component="${index}"]`).focus({ preventScroll: true });
    }
  });
  root.addEventListener('keydown', event => {
    if (event.target.matches('[data-ring-segment]') && ['Enter', ' '].includes(event.key)) {
      event.preventDefault();
      event.target.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    }
  });
  render();
  new ResizeObserver(renderTreemap).observe(root.querySelector('[data-treemap]'));
})();
