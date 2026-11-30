export function amountCents(value) {
  const match = value.trim().match(/^(\d*)(?:\.(\d*))?(?:e([+-]?\d+))?$/i);
  if (!match || !(match[1] + (match[2] || ''))) return null;
  const scale = 2 + Number(match[3] || 0) - (match[2] || '').length;
  if (scale < 0 || scale > 16) return null;
  const cents = BigInt(match[1] + (match[2] || '')) * 10n ** BigInt(scale);
  return cents <= 9999999999999999n ? cents : null;
}

export function displayCents(value) {
  const absolute = value < 0n ? -value : value;
  return `${value < 0n ? '-' : ''}${(absolute / 100n).toLocaleString('en-US')}.${String(absolute % 100n).padStart(2, '0')}`;
}

export function targetChartData(wholeValue, departments) {
  const whole = amountCents(wholeValue);
  const rows = departments.map(row => ({...row,
    value: amountCents(row.value), perCapita: amountCents(row.perCapita),
  }));
  const differentDates = rows.some(row => !row.sameDates);
  const filled = rows.filter(row => row.value !== null);
  const total = filled.length && !differentDates
    ? filled.reduce((sum, row) => sum + row.value, 0n) : null;
  for (const metric of ['value', 'perCapita']) {
    const max = rows.reduce((largest, row) => row[metric] > largest ? row[metric] : largest, 0n);
    rows.forEach(row => {
      row[`${metric}Width`] = max && row[metric] !== null ? Number(row[metric] * 10000n / max) / 100 : 0;
    });
  }
  rows.forEach(row => {
    row.valueShare = total > 0n && row.value !== null ? Number(row.value * 100000000n / total) / 1000000 : null;
  });
  return {whole, total, gap: whole !== null && total !== null ? whole - total : null,
    rows, differentDates,
    missing: rows.reduce((count, row) => count + Number(row.value === null) + Number(row.perCapita === null), 0),
  };
}

export function groupTargetRows(rows) {
  const groups = new Map();
  rows.forEach(row => {
    const name = row.group || '未分类部门';
    if (!groups.has(name)) groups.set(name, {name, rows: []});
    groups.get(name).rows.push(row);
  });
  return [...groups.values()].map(group => {
    const filled = group.rows.filter(row => row.value !== null);
    return {...group, missing: group.rows.length - filled.length,
      total: filled.length && group.rows.every(row => row.sameDates)
        ? filled.reduce((sum, row) => sum + row.value, 0n) : null};
  });
}

function updateCharts(workspace) {
  const panel = workspace.querySelector('[data-revenue-charts]');
  if (!panel) return;
  const data = targetChartData(workspace.querySelector('.revenue-overall')?.value ?? workspace.dataset.overallGoal,
    [...workspace.querySelectorAll('[data-department-name]')].map(row => ({
      name: row.dataset.departmentName,
      group: row.dataset.departmentGroup,
      value: row.querySelector('[data-department-value]')?.value ?? row.dataset.goalValue,
      perCapita: row.querySelector('[data-per-capita-value]')?.value ?? row.dataset.perCapitaGoal,
      valueField: row.querySelector('[data-department-value]')?.name,
      perCapitaField: row.querySelector('[data-per-capita-value]')?.name,
      sameDates: row.dataset.sameDates === 'true',
    })));
  const amount = value => value === null ? '—' : displayCents(value);
  panel.querySelector('[data-chart-whole]').textContent = amount(data.whole);
  markEditable(panel.querySelector('[data-chart-whole]'), workspace.querySelector('.revenue-overall')?.name, '整体营收目标');
  panel.querySelector('[data-chart-total]').textContent = amount(data.total);
  const exceeded = data.gap !== null && data.gap < 0n;
  panel.querySelector('[data-chart-gap-label]').textContent = exceeded ? '超出整体目标 / 元' : '待分配目标 / 元';
  const gap = panel.querySelector('[data-chart-gap]');
  gap.textContent = amount(exceeded ? -data.gap : data.gap);
  gap.classList.toggle('danger-text', exceeded);
  panel.querySelector('[data-chart-note]').textContent = data.differentDates
    ? '部门目标期限不同，暂不计算合计与差额；各柱展示对应部门的目标。'
    : data.missing ? `${data.missing} 项待填写，部门合计仅包含已填总目标。`
    : data.rows.length ? '各部门目标按当前目标期限比较。' : '部门清单待补充，添加部门后即可查看图表。';
  for (const metric of ['value', 'perCapita']) {
    const list = panel.querySelector(`[data-chart-bars="${metric}"]`);
    const fragment = document.createDocumentFragment();
    const collapsed = new Set([...list.querySelectorAll('details:not([open])')].map(item => item.dataset.chartGroup));
    groupTargetRows(data.rows).forEach(group => {
      const section = document.createElement('li');
      section.className = 'revenue-chart-group';
      const details = document.createElement('details');
      details.dataset.chartGroup = group.name;
      details.open = !collapsed.has(group.name);
      const summary = document.createElement('summary');
      const heading = document.createElement('span');
      heading.className = 'revenue-group-name';
      heading.textContent = group.name;
      const meta = document.createElement('span');
      meta.className = 'revenue-group-meta';
      meta.textContent = metric === 'value'
        ? group.total === null ? '合计待补充' : `已填合计 ${displayCents(group.total)} 元`
        : `${group.rows.length} 个部门 / 小组`;
      summary.append(heading, meta);
      summary.title = `${group.rows.length} 个部门 / 小组，点击展开或收起`;
      const children = document.createElement('ul');
      children.className = 'revenue-chart-bars revenue-group-rows';
      group.rows.forEach(row => {
        const item = document.createElement('li');
        const label = document.createElement('span');
        label.className = 'revenue-chart-name';
        label.textContent = row.name;
        if (!row.sameDates) label.textContent += '（期限不同）';
        const track = document.createElement('span');
        track.className = 'revenue-chart-track';
        track.setAttribute('aria-hidden', 'true');
        const bar = document.createElement('i');
        bar.style.width = `${row[`${metric}Width`]}%`;
        track.append(bar);
        const value = document.createElement('strong');
        value.textContent = row[metric] === null ? '待填写' : displayCents(row[metric]);
        value.classList.toggle('is-missing', row[metric] === null);
        markEditable(value, row[`${metric}Field`], `${row.name}${metric === 'value' ? '总营收目标' : '人均营收目标'}`);
        item.append(label, track, value);
        children.append(item);
      });
      details.append(summary, children);
      section.append(details);
      fragment.append(section);
    });
    list.replaceChildren(fragment);
  }
  updateShares(workspace, data);
  panel.hidden = false;
}

function updateShares(workspace, data) {
  const panel = workspace.querySelector('[data-revenue-shares]');
  const segments = panel.querySelector('[data-share-segments]');
  const legend = panel.querySelector('[data-share-legend]');
  segments.replaceChildren();
  legend.replaceChildren();
  panel.querySelector('[data-share-total]').textContent = data.total === null ? '—' : displayCents(data.total);
  const missing = data.rows.filter(row => row.value === null).length;
  panel.querySelector('[data-share-note]').textContent = data.differentDates
    ? '部门目标期限不同，暂不计算占比。'
    : data.total === null ? '填写部门总目标后显示占比。'
    : data.total === 0n ? '部门总目标均为 0，暂无可展示占比。'
    : missing ? `${missing} 个部门总目标待填写，暂未计入占比。` : '占比以已填部门合计为基准。';
  const rows = groupTargetRows(data.rows).map(group => ({name: group.name, value: group.total,
    valueShare: data.total > 0n && group.total !== null ? Number(group.total * 100000000n / data.total) / 1000000 : null,
  })).sort((a, b) => Number((b.value ?? -1n) - (a.value ?? -1n)));
  let offset = 0;
  rows.forEach((row, index) => {
    const tone = `${100 - index * 70 / Math.max(rows.length - 1, 1)}%`;
    const percent = row.valueShare === null ? '—' : row.valueShare > 0 && row.valueShare < 0.1 ? '<0.1%' : `${row.valueShare.toFixed(1)}%`;
    if (row.valueShare > 0) {
      const circle = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
      for (const [name, value] of Object.entries({cx: 100, cy: 100, r: 80, pathLength: 100,
        'stroke-dasharray': `${row.valueShare} ${100 - row.valueShare}`, 'stroke-dashoffset': -offset})) {
        circle.setAttribute(name, value);
      }
      circle.style.setProperty('--share-tone', tone);
      circle.classList.add('revenue-share-segment');
      const title = document.createElementNS('http://www.w3.org/2000/svg', 'title');
      title.textContent = `${row.name}：${displayCents(row.value)} 元，${percent}`;
      circle.append(title);
      segments.append(circle);
      offset += row.valueShare;
    }
    const item = document.createElement('li');
    item.style.setProperty('--share-tone', tone);
    const label = document.createElement('span');
    label.className = 'revenue-share-name';
    const swatch = document.createElement('i');
    swatch.setAttribute('aria-hidden', 'true');
    label.append(swatch, document.createTextNode(row.name));
    const amount = document.createElement('span');
    amount.textContent = row.value === null ? '待填写' : displayCents(row.value);
    const share = document.createElement('strong');
    share.textContent = percent;
    item.append(label, amount, share);
    legend.append(item);
  });
}

function markEditable(value, field, label) {
  if (!field) return;
  value.dataset.inlineField = field;
  value.tabIndex = 0;
  value.setAttribute('role', 'button');
  value.setAttribute('aria-label', `${label}：${value.textContent}，双击或按回车编辑`);
  value.title = '双击编辑，回车保存，Esc 取消';
}

function editValue(value) {
  const workspace = value.closest('.revenue-target-layout');
  if (workspace.dataset.saving || workspace.querySelector('.revenue-inline-form, [data-target-settings][open]')) return;
  const source = workspace.querySelector(`input[name="${value.dataset.inlineField}"]`);
  if (!source || source.disabled) return;
  const form = document.createElement('form');
  form.className = 'revenue-inline-form';
  form.method = 'post';
  const fields = {csrfmiddlewaretoken: source.form.elements.csrfmiddlewaretoken.value,
    team: source.form.elements.team.value};
  if (source.classList.contains('revenue-overall')) {
    Object.assign(fields, {action: 'save_revenue', scope: 'team'});
  } else {
    const unit = source.name.split('_').at(-1);
    Object.assign(fields, {action: 'save_revenue_department', unit,
      [`value_${unit}`]: source.closest('[data-department-name]').querySelector('[data-department-value]').value});
    delete fields[source.name];
  }
  Object.entries(fields).forEach(([name, content]) => {
    const hidden = document.createElement('input');
    hidden.type = 'hidden';
    hidden.name = name;
    hidden.value = content;
    form.append(hidden);
  });
  const input = document.createElement('input');
  input.className = 'revenue-inline-input';
  input.type = 'number';
  input.inputMode = 'decimal';
  input.min = '0';
  input.max = '99999999999999.99';
  input.step = '0.01';
  input.name = source.name;
  input.value = source.value;
  input.setAttribute('aria-label', value.getAttribute('aria-label'));
  const submit = document.createElement('button');
  submit.type = 'submit';
  submit.hidden = true;
  submit.textContent = '保存';
  form.append(input, submit);
  value.replaceChildren(form);
  input.addEventListener('blur', () => {
    if (form.isConnected && !workspace.dataset.saving) updateTotals(workspace);
  });
  input.focus();
  input.select();
}

function updateTotals(workspace) {
  updateCharts(workspace);
  const pending = workspace.querySelector('[data-department-pending]');
  if (!pending) return;
  const inputs = [...workspace.querySelectorAll('[data-department-value]')];
  const values = inputs.map(input => amountCents(input.value));
  const filled = values.filter(value => value !== null);
  const total = filled.reduce((sum, value) => sum + value, 0n);
  const whole = amountCents(workspace.querySelector('.revenue-overall').value);
  const missing = [...workspace.querySelectorAll('[data-department-value], [data-per-capita-value]')]
    .filter(input => amountCents(input.value) === null).length;
  pending.textContent = missing ? `${missing} 项待填写` : '已填齐';
  pending.classList.toggle('pending', missing > 0);
  pending.classList.toggle('success', missing === 0);
  workspace.querySelector('[data-department-total]').textContent = filled.length ? displayCents(total) : '—';
  workspace.querySelector('[data-target-gap]').textContent = filled.length && whole !== null ? displayCents(whole - total) : '—';
}

if (typeof document !== 'undefined') {
  function closeSettings(settings) {
    if (settings.closest('.revenue-target-layout').dataset.saving) return;
    settings.open = false;
  }

  document.addEventListener('toggle', event => {
    const settings = event.target;
    if (settings.matches('details[data-chart-group]')) {
      settings.closest('[data-revenue-charts]').querySelectorAll('details[data-chart-group]').forEach(other => {
        if (other.dataset.chartGroup === settings.dataset.chartGroup && other.open !== settings.open) other.open = settings.open;
      });
      return;
    }
    if (!settings.matches('[data-target-settings]')) return;
    if (settings.open) {
      const panel = settings.querySelector('.revenue-settings-panel');
      panel.style.maxHeight = `${Math.max(160, innerHeight - panel.getBoundingClientRect().top - 16)}px`;
    } else {
      settings.querySelectorAll('form').forEach(form => form.reset());
      updateTotals(settings.closest('.revenue-target-layout'));
    }
  }, true);

  document.addEventListener('keydown', event => {
    const inline = event.target.closest('.revenue-inline-form');
    if (inline) {
      if (event.isComposing) return;
      if (event.key === 'Enter') {
        event.preventDefault();
        inline.requestSubmit();
      } else if (event.key === 'Escape') {
        event.preventDefault();
        const field = event.target.name;
        const workspace = inline.closest('.revenue-target-layout');
        if (!workspace.dataset.saving) {
          updateTotals(workspace);
          workspace.querySelector(`[data-inline-field="${field}"]`).focus();
        }
      }
      return;
    }
    const value = event.target.closest('[data-inline-field]');
    if (value && ['Enter', 'F2'].includes(event.key)) {
      event.preventDefault();
      editValue(value);
      return;
    }
    if (event.key !== 'Escape' || event.defaultPrevented) return;
    const settings = document.querySelector('[data-target-settings][open]');
    if (settings) {
      closeSettings(settings);
      settings.querySelector('summary').focus();
    }
  });
  document.addEventListener('dblclick', event => {
    const value = event.target.closest('[data-inline-field]');
    if (value) editValue(value);
  });
  document.addEventListener('click', event => {
    const settingsTarget = event.target.closest('[data-target-settings]');
    if (settingsTarget?.closest('.revenue-target-layout').dataset.saving) {
      event.preventDefault();
      return;
    }
    const settings = document.querySelector('[data-target-settings][open]');
    if (settings && (event.target.closest('[data-close-target-settings]') ||
        (!settings.contains(event.target) && !event.target.closest('.revenue-calendar')))) closeSettings(settings);
    const toggle = event.target.closest('[data-add-department]');
    if (toggle) {
      const panel = document.getElementById(toggle.getAttribute('aria-controls'));
      panel.hidden = !panel.hidden;
      toggle.setAttribute('aria-expanded', String(!panel.hidden));
      if (!panel.hidden) panel.querySelector('input[name=name]').focus();
    }
    const cancel = event.target.closest('[data-cancel-department]');
    if (cancel) {
      const panel = cancel.closest('.revenue-department-create');
      if (panel.closest('.revenue-target-layout').dataset.saving) return;
      panel.hidden = true;
      panel.querySelector('form').reset();
      const button = panel.closest('.revenue-department-panel').querySelector('[data-add-department]');
      button.setAttribute('aria-expanded', 'false');
      button.focus();
    }
  });
  document.addEventListener('submit', async event => {
    const form = event.target;
    if (!form.matches('.revenue-inline-form, .revenue-overall-form, .revenue-departments-form, .revenue-add-department-form')) return;
    event.preventDefault();
    const workspace = form.closest('.revenue-target-layout');
    if (workspace.dataset.saving) return;
    const body = new URLSearchParams(new FormData(form));
    const button = event.submitter || form.querySelector('button[type=submit]');
    const buttonText = button.textContent;
    const controlSelector = form.classList.contains('revenue-inline-form')
      ? 'input, select, textarea, button[type=submit]' : 'button[type=submit]';
    const controls = [...new Set([...form.elements, ...workspace.querySelectorAll(controlSelector)])];
    const disabled = controls.map(control => control.disabled);
    workspace.dataset.saving = 'true';
    controls.forEach(control => { control.disabled = true; });
    button.textContent = '保存中…';

    function showNotices(notices) {
      document.querySelectorAll('main > .notice[role=status]').forEach(notice => notice.remove());
      document.querySelector('.revenue-workspace').before(...notices);
    }

    try {
      const response = await fetch(form.getAttribute('action') || window.location.href, {
        method: 'POST', body, credentials: 'same-origin',
        headers: {'X-Requested-With': 'XMLHttpRequest'},
      });
      if (!response.ok) throw new Error(`Unable to save target (${response.status})`);
      const page = new DOMParser().parseFromString(await response.text(), 'text/html');
      if (!workspace.isConnected) return;
      const nextWorkspace = page.querySelector('.revenue-target-layout');
      if (!nextWorkspace) throw new Error('Target form unavailable');
      const notices = [...page.querySelectorAll('main > .notice[role=status]')];
      const saved = notices.some(notice => notice.classList.contains('success')) &&
        !notices.some(notice => notice.classList.contains('error'));
      if (saved) {
        const inline = form.classList.contains('revenue-inline-form');
        const editedField = inline ? form.querySelector('.revenue-inline-input').name : null;
        const adding = form.classList.contains('revenue-add-department-form');
        const selector = adding ? '.revenue-department-panel' : form.classList.contains('revenue-overall-form') || (inline && form.elements.scope?.value === 'team')
          ? '.revenue-overall-form' : '.revenue-departments-form';
        const nextForm = nextWorkspace.querySelector(selector);
        const nextHistory = nextWorkspace.querySelector('.revenue-history');
        if (!nextForm || !nextHistory) throw new Error('Saved form unavailable');
        if (adding) {
          workspace.querySelectorAll('[data-department-value], [data-per-capita-value]').forEach(input => {
            const nextInput = nextForm.querySelector(`input[name="${input.name}"]`);
            if (nextInput) nextInput.value = input.value;
          });
          form.closest('.revenue-department-panel').replaceWith(nextForm);
        } else if (inline) {
          workspace.querySelector(selector).replaceWith(nextForm);
        } else {
          form.replaceWith(nextForm);
        }
        workspace.querySelector('.revenue-history').replaceWith(nextHistory);
        workspace.dataset.overallGoal = nextWorkspace.dataset.overallGoal;
        workspace.querySelector('[data-target-dates]').replaceChildren(
          ...nextWorkspace.querySelector('[data-target-dates]').childNodes);
        if (selector === '.revenue-overall-form') {
          workspace.querySelectorAll('.revenue-departments-form label[for]').forEach(label => {
            const nextLabel = nextWorkspace.querySelector(`label[for="${label.htmlFor}"]`);
            if (nextLabel) label.replaceChildren(...nextLabel.cloneNode(true).childNodes);
          });
        }
        updateTotals(workspace);
        if (editedField) workspace.querySelector(`[data-inline-field="${editedField}"]`).focus();
      }
      showNotices(notices);
    } catch (error) {
      console.error('Target save failed', error);
      if (workspace.isConnected) {
        const notice = document.createElement('div');
        notice.className = 'notice error';
        notice.setAttribute('role', 'status');
        notice.textContent = '保存未完成，请重试；若登录已过期，请重新登录。';
        showNotices([notice]);
      }
    } finally {
      delete workspace.dataset.saving;
      controls.forEach((control, index) => { control.disabled = disabled[index]; });
      button.textContent = buttonText;
    }
  });
  document.addEventListener('input', event => {
    if (event.target.closest('.revenue-inline-form')) return;
    const workspace = event.target.closest('.revenue-target-layout');
    if (workspace) updateTotals(workspace);
  });
  document.querySelectorAll('.revenue-target-layout').forEach(updateTotals);
  document.addEventListener('revenue:loaded', () => {
    document.querySelectorAll('.revenue-target-layout').forEach(updateTotals);
  });
}
