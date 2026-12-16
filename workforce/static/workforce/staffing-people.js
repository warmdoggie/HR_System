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
    const guide = panel.querySelector('[data-first-person-guide]');
    const showGuide = canEdit && row.active && row.date_available && !people.length &&
      (row.people_ready || row.actual == null || row.actual === 0);
    guide.hidden = !showGuide;
    guide.querySelector('[data-example-group]').textContent = row.name;
    panel.querySelector('.sd-people-table').hidden = showGuide;
    root.querySelector('[data-detail-tab=people]').textContent = `人员情况${row.people_ready ? `（${people.length}）` : ''}`;
    panel.querySelector('.sd-people-table').innerHTML = people.length ? `<table><thead><tr><th scope="col">姓名</th><th scope="col">岗位</th><th scope="col">业务等级</th><th scope="col">薪酬职级</th><th scope="col">员工档案</th>${canEdit ? '<th scope="col"><span class="sr-only">操作</span></th>' : ''}</tr></thead><tbody>${people.map(person => `<tr><td>${escape(person.name)}</td><td>${escape(person.position || '待补充')}</td><td><span class="${person.level ? 'sd-level' : 'sd-pending'}">${escape(person.level || '待补充')}</span></td><td>${escape(person.salary_grade || '待补充')}</td><td>${profileAccess ? `<a href="/employees/member/${person.id}/">${person.employee_id ? '查看档案' : '完善档案'}</a>` : `<span class="${person.employee_id ? '' : 'sd-pending'}">${person.employee_id ? '已关联' : '待核对'}</span>`}</td>${canEdit ? `<td><button type="button" class="text-button" data-person-edit="${person.id}" aria-label="更正${escape(person.name)}的资料">更正</button>${person.movement_url ? ` <a href="${escape(person.movement_url)}" aria-label="登记${escape(person.name)}的人事异动">登记异动</a>` : ''}</td>` : ''}</tr>`).join('')}</tbody></table>` : `<p class="sd-empty">${row.date_available === false ? '所选日期暂无人员快照。' : row.people_ready ? '本组暂未登记人员，可补充人员或从其他小组移入。' : '暂未录入人员明细。'}</p>`;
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
  const changeReason = form.querySelector('[data-change-reason]');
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

  function showPersonFields() {
    const action = form.elements.action.value;
    const updating = action === 'update';
    const isGroup = action === 'department';
    changeReason.hidden = !updating;
    changeReason.disabled = !updating;
    personFields.hidden = isGroup;
    personFields.disabled = isGroup;
    departmentInput.disabled = updating;
    for (const field of ['name', 'employee_number', 'identity_number']) {
      form.elements[field].readOnly = updating && !!editingPerson?.employee_id;
    }
    form.querySelector('h2').textContent = isGroup ? '添加部门/小组' : updating ? '资料更正' : '补充人员';
    status.textContent = isGroup ? '填写部门或小组名称及所属组织。'
      : editingPerson?.employee_id ? '侧重更正名单资料。调岗或离职请使用登记异动。'
      : '按身份证号匹配员工档案，并核对姓名；信息缺失或有冲突时保留待核对。';
  }

  function open(action, person) {
    form.reset();
    editingPerson = person || null;
    form.elements.effective_on.value = data.date;
    form.elements.action.value = action;
    form.elements.member.value = person?.id || '';
    form.elements.version.value = person?.version ?? '';
    const isGroup = action === 'department';
    groupFields.hidden = !isGroup;
    groupFields.disabled = !isGroup;
    departmentInput.value = selected.id;
    form.elements.team.value = selected.team_id || form.elements.team.value;
    form.elements.group.value = selected.group || '';
    for (const [field, value] of Object.entries({name: person?.name || '', position: person?.position || '', business_level: person?.level || '', salary_grade: person?.salary_grade || '', employee_number: person?.employee_number || ''})) form.elements[field].value = value;
    form.elements.identity_number.value = '';
    form.querySelector('[data-identity-hint]').textContent = person?.identity_masked ? `已登记 ${person.identity_masked}；留空保留，完整号码不会回显。` : '完整号码只用于匹配，保存后仅显示尾号。';
    const profileLink = form.querySelector('[data-profile-link]');
    profileLink.hidden = !person || !profileAccess;
    if (person) profileLink.href = `/employees/member/${person.id}/`;
    showDepartment();
    showPersonFields();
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
    if (form.elements.action.value === 'update') body.set('department', departmentInput.value);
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
