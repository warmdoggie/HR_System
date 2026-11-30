(() => {
  const root = document.querySelector('[data-staffing-dashboard]');
  if (!root) return;
  const data = JSON.parse(document.getElementById('staffing-dashboard-data').textContent);
  const panel = root.querySelector('[data-people-panel]');
  const editable = panel.dataset.editable === 'true';
  const profileAccess = panel.dataset.profiles === 'true';
  const escape = value => String(value).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  let selected = data.departments.find(row => row.id === Number(root.dataset.selectedDepartment));

  function renderPeople(row) {
    selected = row;
    const people = row.people || [];
    const canEdit = editable && row.can_edit !== false;
    root.querySelector('[data-detail-tab=people]').textContent = `人员情况${row.people_ready ? `（${people.length}）` : ''}`;
    panel.querySelector('.sd-people-table').innerHTML = people.length ? `<table><thead><tr><th scope="col">姓名</th><th scope="col">岗位</th><th scope="col">业务等级</th><th scope="col">员工档案</th>${canEdit ? '<th scope="col"><span class="sr-only">操作</span></th>' : ''}</tr></thead><tbody>${people.map(person => `<tr><td>${escape(person.name)}</td><td>${escape(person.position || '待补充')}</td><td><span class="${person.level ? 'sd-level' : 'sd-pending'}">${escape(person.level || '待补充')}</span></td><td>${profileAccess ? `<a href="/employees/member/${person.id}/">${person.employee_id ? '查看档案' : '完善档案'}</a>` : `<span class="${person.employee_id ? '' : 'sd-pending'}">${person.employee_id ? '已关联' : '待核对'}</span>`}</td>${canEdit ? `<td><button type="button" class="text-button" data-person-edit="${person.id}" aria-label="调整${escape(person.name)}的资料和归属">调整</button></td>` : ''}</tr>`).join('')}</tbody></table>` : `<p class="sd-empty">${row.date_available === false ? '所选日期暂无人员快照。' : row.people_ready ? '本组暂未登记人员，可补充人员或从其他小组移入。' : '暂未录入人员明细。'}</p>`;
    const changes = row.changes || [];
    root.querySelector('.sd-change-scope').textContent = `${row.name} · ${changes.length} 条`;
    root.querySelector('.sd-change-table').innerHTML = changes.length ? `<table><thead><tr><th scope="col">生效 / 提交日期</th><th scope="col">人员 / 岗位</th><th scope="col">操作人</th><th scope="col">变动内容</th></tr></thead><tbody>${changes.map(change => `<tr><td>${escape(change.date)}${change.date_known ? '' : '<small>原记录操作日</small>'}<small>${escape(change.recorded_at)}</small></td><td>${escape(change.name)}</td><td>${escape(change.actor)}</td><td>${escape(change.summary)}</td></tr>`).join('')}</tbody></table>` : '<p class="sd-empty">截至所选日期，暂无可查看的变动记录。</p>';
    const missing = people.filter(person => !person.level).length;
    const unlinked = people.filter(person => !person.employee_id).length;
    panel.querySelector('.sd-people-note').textContent = people.length ? `${people.length} 人 · ${row.jobs.length} 个岗位${missing ? ` · ${missing} 人业务等级待补充` : ''}${unlinked ? ` · ${unlinked} 人员工档案待核对` : ''}` : '';
  }
  root.addEventListener('staffing:select', event => renderPeople(event.detail));
  if (selected) renderPeople(selected);
  root.querySelectorAll('[data-detail-tab]').forEach(button => button.addEventListener('click', () => {
    for (const [tab, pane] of [['people', panel], ['jobs', root.querySelector('#sd-jobs-pane')]]) pane.hidden = button.dataset.detailTab !== tab;
    root.querySelectorAll('[data-detail-tab]').forEach(item => item.setAttribute('aria-pressed', item === button));
    root.dispatchEvent(new Event('staffing:detail'));
  }));

  const dialog = root.querySelector('[data-people-dialog]');
  if (!dialog) return;
  const form = dialog.querySelector('form');
  const status = form.querySelector('.sd-person-status');
  const submit = form.querySelector('[type=submit]');
  const personFields = form.querySelector('[data-person-fields]');
  const groupFields = form.querySelector('[data-group-fields]');
  const changeFields = [form.querySelector('[data-change-kind]'), form.querySelector('[data-change-reason]')];
  const departureSummary = form.querySelector('[data-departure-summary]');
  const departmentInput = form.elements.department;
  let editingPerson = null;
  let submitting = false;
  const groups = new Map();
  data.directory.forEach(row => {
    const label = `${row.division === '__unassigned__' ? '待确认目录 / ' : ''}${row.group || '其他部门'}`;
    if (!groups.has(label)) {
      const group = document.createElement('optgroup');
      group.label = label;
      departmentInput.append(group);
      groups.set(label, group);
    }
    groups.get(label).append(new Option(row.name, row.id));
  });
  const parents = [...new Set(data.departments.map(row => row.group).filter(Boolean))];
  form.querySelector('#sd-parent-options').replaceChildren(...parents.map(name => new Option(name, name)));

  function showDepartment() {
    const row = data.directory.find(item => item.id === Number(departmentInput.value));
    form.querySelector('.sd-person-path').textContent = row ? [row.group, row.name].filter(Boolean).join(' / ') : '';
    const department = data.departments.find(item => item.id === Number(departmentInput.value));
    form.querySelector('#sd-person-positions').replaceChildren(...(department?.jobs || []).filter(job => job.name !== '岗位待确认').map(job => new Option(job.name, job.name)));
  }
  departmentInput.addEventListener('change', showDepartment);

  function showChangeKind() {
    const action = form.elements.action.value;
    const updating = action === 'update';
    const isGroup = action === 'department';
    const kind = form.elements.change_kind.value;
    const departing = updating && kind === 'departure';
    for (const fields of changeFields) {
      fields.hidden = !updating;
      fields.disabled = !updating;
    }
    personFields.hidden = isGroup || departing;
    personFields.disabled = isGroup;
    departureSummary.hidden = !departing;
    departureSummary.textContent = departing ? `${editingPerson.name} · ${selected.name} · ${editingPerson.position || '岗位待补充'}` : '';
    for (const field of ['name', 'employee_number', 'identity_number']) {
      form.elements[field].readOnly = updating && (kind !== 'correction' || !!editingPerson?.employee_id);
      if (updating && kind !== 'correction') form.elements[field].value = field === 'identity_number' ? '' : editingPerson[field] || '';
    }
    if (departing) {
      departmentInput.value = selected.id;
      form.elements.position.value = editingPerson.position || '';
      form.elements.business_level.value = editingPerson.level || '';
      showDepartment();
    }
    const titles = {correction: '资料更正', transfer: '人员异动', departure: '离职登记'};
    form.querySelector('h2').textContent = isGroup ? '添加部门/小组' : updating ? titles[kind] : '补充人员';
    status.textContent = isGroup ? '填写部门或小组名称及所属组织。'
      : departing ? '自生效日起不再计入在岗人数；员工档案和历史名单保留。'
      : updating && kind === 'transfer' ? '调整部门、岗位或业务等级，保存后同步更新相关小组的在岗人数。身份资料请使用资料更正。'
      : editingPerson?.employee_id ? '个人资料在员工档案维护。此处调整岗位与业务等级。'
      : '按身份证号匹配员工档案，并核对姓名；信息缺失或有冲突时保留待核对。';
    submit.textContent = departing ? '登记离职' : '保存';
  }
  form.elements.change_kind.addEventListener('change', showChangeKind);

  function open(action, person) {
    form.reset();
    editingPerson = person || null;
    form.elements.effective_on.value = data.date;
    form.elements.action.value = action;
    form.elements.member.value = person?.id || '';
    form.elements.version.value = person?.version ?? '';
    form.elements.change_kind.value = 'correction';
    const isGroup = action === 'department';
    groupFields.hidden = !isGroup;
    groupFields.disabled = !isGroup;
    departmentInput.value = selected.id;
    form.elements.team.value = selected.team_id || form.elements.team.value;
    form.elements.group.value = selected.group || '';
    for (const [field, value] of Object.entries({name: person?.name || '', position: person?.position || '', business_level: person?.level || '', employee_number: person?.employee_number || ''})) form.elements[field].value = value;
    form.elements.identity_number.value = '';
    form.querySelector('[data-identity-hint]').textContent = person?.identity_masked ? `已登记 ${person.identity_masked}；留空保留，完整号码不会回显。` : '完整号码只用于匹配，保存后仅显示尾号。';
    const profileLink = form.querySelector('[data-profile-link]');
    profileLink.hidden = !person || !profileAccess;
    if (person) profileLink.href = `/employees/member/${person.id}/`;
    showDepartment();
    showChangeKind();
    status.dataset.error = 'false';
    submit.disabled = false;
    dialog.showModal();
    (isGroup ? form.elements.group_name : form.elements.name).focus();
  }
  root.querySelectorAll('[data-people-action]').forEach(button => button.addEventListener('click', () => open(button.dataset.peopleAction)));
  panel.addEventListener('click', event => {
    const button = event.target.closest('[data-person-edit]');
    if (button) open('update', selected.people.find(person => person.id === Number(button.dataset.personEdit)));
  });
  dialog.querySelectorAll('[data-close-people]').forEach(button => button.addEventListener('click', () => { if (!submitting) dialog.close(); }));
  dialog.addEventListener('cancel', event => { if (submitting) event.preventDefault(); });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (submitting) return;
    submitting = true;
    submit.disabled = true;
    status.textContent = '正在保存…';
    status.dataset.error = 'false';
    const body = new FormData(form);
    if (form.elements.action.value === 'department') body.set('name', form.elements.group_name.value);
    try {
      const response = await fetch(form.getAttribute('action'), {method: 'POST', body, headers: {Accept: 'application/json'}});
      if (response.redirected) throw new Error('登录已过期，请刷新后重新操作。');
      if (!response.headers.get('content-type')?.includes('application/json')) throw new Error(response.status === 403 ? '没有调整此部门的权限，请刷新页面。' : '保存失败，请稍后重试。');
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || Object.values(result.errors || {}).flat().join('；'));
      const url = new URL(location.href);
      url.searchParams.set('date', form.elements.effective_on.value);
      url.searchParams.delete('month');
      url.searchParams.set('department', result.department);
      url.searchParams.delete('team');
      url.searchParams.set('division', result.division);
      location.assign(url.href);
    } catch (error) {
      status.textContent = error.message;
      status.dataset.error = 'true';
      submitting = false;
      submit.disabled = false;
    }
  });
})();
