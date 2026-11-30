(() => {
  const root = document.querySelector('[data-staffing-dashboard]');
  const form = root?.querySelector('[data-measurement-form]');
  if (!form) return;
  const toggle = root.querySelector('[data-measurement-toggle]');
  const panel = root.querySelector('#staffing-measurement');
  toggle.addEventListener('click', () => {
    panel.hidden = !panel.hidden;
    toggle.setAttribute('aria-expanded', String(!panel.hidden));
  });
  const data = JSON.parse(document.getElementById('staffing-dashboard-data').textContent);
  const department = form.elements.department;
  const method = form.elements.method;
  const status = form.querySelector('[data-measurement-status]');
  const buttons = [...form.querySelectorAll('[type=submit]')];
  const target = form.querySelector('[data-measurement-target]');
  const formulas = {
    ratio: '测算编制＝业务人数 × 支撑比例',
    hours: '测算编制＝总标准工时 ÷ 单人可用工时 ÷ 出勤率',
    revenue: '测算编制＝月度营收目标 ÷ 月度人均营收目标',
  };
  const help = {
    ratio: '适用于职能、后台、财务、人事等支撑岗位。请填写同一服务范围的业务人数与支撑比例。',
    hours: '适用于生产、仓储、质检等岗位。三个参数均使用所选月份的口径。',
    revenue: '实时读取第一模块「目标与标准」的同月目标，修改目标后测算人数同步更新。',
  };
  let row, submitting = false;
  department.replaceChildren(...data.departments.map(item => new Option(item.name, item.id)));

  function showResult(result) {
    form.querySelector('[data-measurement-source]').textContent = result.source || '尚未保存本月测算';
    form.querySelector('[data-measurement-number]').textContent = result.suggested === null ? '待测算' : `${result.suggested} 人`;
    form.querySelector('[data-measurement-equation]').textContent = result.equation || '补齐参数后点击「计算」查看结果。';
    form.querySelector('[data-measurement-raw]').textContent = result.raw === null ? '' :
      `取整前约 ${Number(result.raw).toLocaleString('zh-CN', {maximumFractionDigits: 4})} 人，向上取整为 ${result.suggested} 人。`;
  }

  function changeMethod() {
    const linked = method.value === 'revenue';
    form.querySelectorAll('[data-measurement-inputs]').forEach(fields => {
      const active = fields.dataset.measurementInputs === method.value;
      fields.hidden = !active;
      fields.disabled = !active || !row.measurement_editable;
    });
    form.querySelector('[data-measurement-help]').textContent = help[method.value];
    form.querySelector('[data-measurement-formula]').textContent = formulas[method.value];
    form.querySelector('[data-measurement-basis]').hidden = linked;
    form.elements.basis.disabled = !row.measurement_editable;
    buttons.forEach(button => { button.hidden = !row.measurement_editable; });
    target.hidden = !linked;
    const targetUrl = new URL(target.href);
    targetUrl.searchParams.set('team', row.team_id);
    targetUrl.searchParams.set('department', row.target_unit_id || '');
    target.href = targetUrl;
  }

  function selectRow(next) {
    row = next;
    department.value = row.id;
    method.value = row.measurement.method;
    method.disabled = !row.measurement_editable;
    method.querySelector('option[value=revenue]').hidden = !row.target_unit_id;
    form.querySelectorAll('[data-measurement-inputs] input').forEach(input => {
      input.value = row.measurement.inputs[input.name] ?? '';
    });
    form.elements.basis.value = row.measurement.basis;
    form.elements.version.value = row.measurement.version;
    changeMethod();
    showResult(row.measurement);
    status.dataset.error = 'false';
    status.textContent = row.measurement_editable || row.target_unit_id ? '' : '当前仅可查看；编辑需有团队权限、部门启用且月份未关账。';
  }

  function invalidate() {
    showResult({source: '参数已修改，尚未保存', raw: null, suggested: null, equation: '点击「计算」查看新结果，或「保存测算」更新看板。'});
    status.textContent = '';
    status.dataset.error = 'false';
  }

  department.addEventListener('change', () => root.dispatchEvent(new CustomEvent('staffing:choose', {detail: Number(department.value)})));
  method.addEventListener('change', () => { changeMethod(); invalidate(); });
  form.addEventListener('input', event => {
    if (event.target.matches('[data-measurement-inputs] input, textarea')) invalidate();
  });
  root.addEventListener('staffing:select', event => { if (!submitting) selectRow(event.detail); });
  selectRow(data.departments.find(item => item.id === Number(root.dataset.selectedDepartment)));

  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (submitting || !row.measurement_editable) return;
    const action = event.submitter?.value || 'calculate';
    const body = new FormData(form);
    body.set('action', action);
    submitting = true;
    department.disabled = true;
    method.disabled = true;
    buttons.forEach(button => { button.disabled = true; });
    form.querySelectorAll('fieldset:not([hidden]), textarea').forEach(field => { field.disabled = true; });
    status.dataset.error = 'false';
    status.textContent = action === 'save' ? '正在保存…' : '正在计算…';
    try {
      const response = await fetch(form.getAttribute('action'), {method: 'POST', body, headers: {Accept: 'application/json'}});
      if (response.redirected) throw new Error('登录已过期，请刷新页面后重试。');
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || Object.values(result.errors || {}).flat().join('；') || '操作失败，请稍后重试。');
      if (action === 'save') {
        const url = new URL(window.location.href);
        url.searchParams.set('department', row.id);
        url.hash = 'staffing-measurement';
        window.history.replaceState(null, '', url);
        window.location.reload();
      } else {
        showResult({...result, source: '试算结果 · 尚未保存'});
        status.textContent = '已计算；点击「保存测算」后更新本月看板。';
      }
    } catch (error) {
      status.textContent = error.message;
      status.dataset.error = 'true';
    } finally {
      submitting = false;
      department.disabled = false;
      method.disabled = !row.measurement_editable;
      buttons.forEach(button => { button.disabled = false; });
      changeMethod();
      const selected = data.departments.find(item => item.id === Number(root.dataset.selectedDepartment));
      if (selected.id !== row.id) selectRow(selected);
    }
  });
})();
