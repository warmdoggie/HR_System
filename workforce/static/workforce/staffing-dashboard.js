(() => {
  const root = document.querySelector('[data-staffing-dashboard]');
  if (!root) return;
  const data = JSON.parse(document.getElementById('staffing-dashboard-data').textContent);
  const rows = data.departments;
  const visible = rows.filter(row => row.approved !== null || row.suggested !== null || row.actual !== null);
  let selected = rows.some(row => row.id === data.selected) ? data.selected : rows[0]?.id;
  const escape = value => String(value).replace(/[&<>"']/g, char => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[char]));
  const text = (x, y, value, anchor = 'start', css = '') => `<text x="${x}" y="${y}" text-anchor="${anchor}" class="${css}">${escape(value)}</text>`;
  const line = (x1, y1, x2, y2) => `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" class="sd-grid"/>`;
  const rect = (x, y, width, height, css) => `<rect x="${x}" y="${y}" width="${Math.max(0, width)}" height="${height}" class="${css}"/>`;
  const svg = (width, height, content, label) => `<svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}" role="img" aria-label="${escape(label)}">${content}</svg>`;
  const known = row => row.approved !== null && row.actual !== null;
  const pairRows = rows.filter(known);
  const affected = pairRows.filter(row => row.approved !== row.actual);
  const max = Math.max(4, Math.ceil(Math.max(0, ...visible.flatMap(row => [row.approved || 0, row.suggested || 0, row.actual || 0])) / 4) * 4);

  function nameLabel(name, x, y) {
    const chunks = name.match(new RegExp(`.{1,${x < 100 ? 6 : 8}}`, 'gu')) || [''];
    return chunks.map((part, index) => text(x, y + index * 17 - (chunks.length - 1) * 8, part, 'end')).join('');
  }

  function pairedChart(width, items, height, ceiling, selectable) {
    const left = width < 400 ? 94 : 136;
    const right = Math.max(52, String(ceiling).length * 9 + 12), top = 28, bottom = height - 48;
    const span = width - left - right, step = (bottom - top) / items.length;
    const x = value => left + value / ceiling * span;
    let content = '';
    (width < 400 ? [0, ceiling / 2, ceiling] : [0, ceiling / 4, ceiling / 2, ceiling * 3 / 4, ceiling]).forEach(value => {
      content += line(x(value), top - 10, x(value), bottom) + text(x(value), height - 29, value, 'middle', 'sd-tick');
    });
    items.forEach((row, index) => {
      const y = top + step * (index + .5);
      content += nameLabel(row.name, left - 12, y);
      [['approved', -16, 'sd-approved-mark'], ['actual', 4, 'sd-actual-mark']].forEach(([key, offset, css]) => {
        const value = selectable && key === 'approved' ? (row.approved ?? 0) : row[key];
        if (value !== null) content += rect(left, y + offset, x(value) - left, 12, css) + text(x(value) + 6, y + offset + 11, value, 'start', 'sd-value');
        else content += text(width - 2, y + offset + 11, key === 'approved' ? '待核定' : '待补充', 'end', 'sd-tick');
      });
      if (selectable) {
        if (row.suggested !== null) {
          content += `<circle cx="${x(row.suggested)}" cy="${y - 10}" r="5" class="sd-suggested-mark"><title>测算编制：${row.suggested} 人</title></circle>`;
          content += text(x(row.suggested), y - 20, row.suggested, 'middle', 'sd-suggested-value');
        } else content += text(width - 2, y - 20, '待测算', 'end', 'sd-tick');
      }
    });
    content += text(width - right, height - 6, '人数 / 人', 'end');
    const controls = selectable ? `<div class="sd-row-controls">${items.map((row, index) => `<button type="button" data-department="${row.id}" aria-pressed="${row.id === selected}" aria-label="查看${escape(row.name)}岗位编制" style="top:${top + step * index}px;height:${step}px"><span class="sr-only">${escape(row.name)}</span></button>`).join('')}</div>` : '';
    return svg(width, height, content, selectable ? '各部门核定编制、实际在岗与测算编制' : '所选部门岗位编制对照') + controls;
  }

  function differenceChart(width) {
    if (!affected.length) return `<p class="sd-empty">${pairRows.length ? '已核对的部门均为满编' : '登记核定编制和在岗人数后显示差额'}</p>`;
    const left = width < 400 ? 94 : 136, right = 38;
    const height = Math.max(180, affected.length * 48 + 70), top = 28, bottom = height - 48;
    const domain = Math.max(2, Math.ceil(Math.max(...affected.map(row => Math.abs(row.actual - row.approved))) / 2) * 2);
    const x = value => left + (value + domain) / (domain * 2) * (width - left - right);
    let content = '';
    [-domain, 0, domain].forEach(value => {
      content += line(x(value), top - 10, x(value), bottom) + text(x(value), height - 29, value > 0 ? '+' + value : value, 'middle', 'sd-tick');
    });
    affected.forEach((row, index) => {
      const y = top + (bottom - top) / affected.length * (index + .5), delta = row.actual - row.approved;
      content += nameLabel(row.name, left - 12, y) + rect(Math.min(x(0), x(delta)), y - 7, Math.abs(x(delta) - x(0)), 14, delta > 0 ? 'sd-over-mark' : 'sd-vacant-mark');
      content += text(Math.max(left + 15, Math.min(width - right - 15, x(delta))), y - 14, delta > 0 ? '+' + delta : delta, 'middle', 'sd-value');
    });
    const controls = `<div class="sd-row-controls">${affected.map((row, index) => `<button type="button" data-department="${row.id}" aria-pressed="${row.id === selected}" aria-label="查看${escape(row.name)}岗位编制" style="top:${top + (bottom - top) / affected.length * index}px;height:${(bottom - top) / affected.length}px"><span class="sr-only">${escape(row.name)}</span></button>`).join('')}</div>`;
    return svg(width, height, content + text(width - right, height - 6, '差额 / 人', 'end'), '部门空编与超编人数') + controls;
  }

  function draw() {
    const row = rows.find(item => item.id === selected);
    const departmentChart = root.querySelector('[data-chart=departments]');
    departmentChart.innerHTML = visible.length ? pairedChart(departmentChart.clientWidth, visible, Math.max(420, visible.length * 64 + 76), max, true) : '<p class="sd-empty">暂无编制或在岗数据，请先补充测算依据。</p>';
    const difference = root.querySelector('[data-chart=difference]');
    difference.innerHTML = differenceChart(difference.clientWidth);
    const jobs = root.querySelector('[data-chart=jobs]');
    if (row && row.jobs.length) {
      const ceiling = Math.max(4, Math.ceil(Math.max(...row.jobs.flatMap(job => [job.approved || 0, job.actual || 0])) / 4) * 4);
      jobs.innerHTML = pairedChart(jobs.clientWidth, row.jobs, Math.max(180, row.jobs.length * 48 + 76), ceiling, false);
    } else jobs.innerHTML = '<p class="sd-empty">暂无岗位编制数据</p>';
  }

  function selectDepartment(id) {
    selected = Number(id);
    const row = rows.find(item => item.id === selected);
    if (!row) return;
    const approved = row.approved === null ? '待核定' : row.approved + ' 人';
    root.querySelector('[data-headcount-summary]').innerHTML = `测算编制：${row.suggested === null ? '待测算' : row.suggested + ' 人'} · 核定编制：${row.approval_editable ? `<button type="button" class="sd-approval-number" data-edit-approval="${row.id}" title="点击编辑核定编制" aria-label="编辑${escape(row.name)}核定编制">${approved}</button>` : approved}（实际开放名额）`;
    root.querySelectorAll('[data-hiring-kind]').forEach(link => {
      const url = new URL(link.href);
      url.searchParams.set('department', selected);
      link.href = url;
    });
    root.dataset.selectedDepartment = selected;
    root.querySelectorAll('[data-people-action]').forEach(button => { button.disabled = row.active === false || row.can_edit === false; });
    draw();
    root.dispatchEvent(new CustomEvent('staffing:select', {detail: row}));
  }

  const stats = [
    ['测算编制', rows.filter(row => row.suggested !== null), row => row.suggested, ''],
    ['核定编制', rows.filter(row => row.approved !== null), row => row.approved, ''],
    ['实际在岗', rows.filter(row => row.actual !== null), row => row.actual, ''],
    ['部门空编', pairRows, row => Math.max(0, row.approved - row.actual), 'sd-vacant-text'],
    ['部门超编', pairRows, row => Math.max(0, row.actual - row.approved), 'sd-over-text'],
  ];
  root.querySelector('.sd-stats').innerHTML = stats.map(([label, items, value, css]) => {
    const total = items.reduce((sum, row) => sum + value(row), 0);
    return `<div><dt>${label}</dt><dd class="${total ? css : ''}">${items.length ? total + '<small>人</small>' : '—'}</dd><p>${items.length === rows.length ? '全部部门' : '已知 ' + items.length + ' / ' + rows.length + ' 个部门'}</p></div>`;
  }).join('');
  function fillDepartments(select) {
    const groups = new Map();
    rows.forEach(row => {
      const label = row.group || '其他部门';
      if (!groups.has(label)) {
        const group = document.createElement('optgroup');
        group.label = label;
        select.append(group);
        groups.set(label, group);
      }
      groups.get(label).append(new Option(row.name, row.id));
    });
  }
  root.addEventListener('click', event => {
    const button = event.target.closest('button[data-department]');
    if (button) {
      selectDepartment(button.dataset.department);
      root.querySelector(`button[data-department="${selected}"]`)?.focus({preventScroll: true});
    }
  });
  root.addEventListener('staffing:choose', event => selectDepartment(event.detail));
  selectDepartment(selected);
  new ResizeObserver(draw).observe(root);
  root.addEventListener('staffing:detail', draw);

  const approvalDialog = root.querySelector('[data-approval-dialog]');
  if (approvalDialog) {
    const approvalForm = approvalDialog.querySelector('form');
    const approvalStatus = approvalForm.querySelector('[role=status]');
    const approvalSubmit = approvalForm.querySelector('[type=submit]');
    let savingApproval = false;
    root.addEventListener('click', event => {
      const button = event.target.closest('[data-edit-approval]');
      if (!button) return;
      const row = rows.find(item => item.id === Number(button.dataset.editApproval));
      if (!row?.approval_editable) return;
      approvalForm.reset();
      approvalForm.elements.department.value = row.id;
      approvalForm.elements.version.value = row.approval_version;
      approvalForm.elements.headcount.value = row.approved ?? '';
      approvalForm.elements.basis.value = row.approval_basis;
      approvalForm.querySelector('[data-approval-scope]').textContent = `${[row.group, row.name].filter(Boolean).join(' / ')} · ${data.month}`;
      approvalStatus.textContent = '保存后更新本月核定人数，并保留调整记录。';
      approvalStatus.dataset.error = 'false';
      approvalSubmit.disabled = false;
      approvalDialog.showModal();
      approvalForm.elements.headcount.focus();
      approvalForm.elements.headcount.select();
    });
    approvalDialog.querySelectorAll('[data-close-approval]').forEach(button => button.addEventListener('click', () => {
      if (!savingApproval) approvalDialog.close();
    }));
    approvalDialog.addEventListener('cancel', event => { if (savingApproval) event.preventDefault(); });
    approvalForm.addEventListener('submit', async event => {
      event.preventDefault();
      if (savingApproval) return;
      savingApproval = true;
      approvalSubmit.disabled = true;
      approvalStatus.textContent = '正在保存…';
      approvalStatus.dataset.error = 'false';
      try {
        const response = await fetch(approvalForm.action, {method: 'POST', body: new FormData(approvalForm), headers: {Accept: 'application/json'}});
        if (response.redirected) throw new Error('登录已过期，请刷新页面后重新编辑。');
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || Object.values(result.errors || {}).flat().join('；') || '保存失败，请稍后重试。');
        const url = new URL(window.location.href);
        url.searchParams.set('department', approvalForm.elements.department.value);
        window.history.replaceState(null, '', url);
        window.location.reload();
      } catch (error) {
        approvalStatus.textContent = error.message;
        approvalStatus.dataset.error = 'true';
        approvalSubmit.disabled = false;
        savingApproval = false;
      }
    });
  }

})();
