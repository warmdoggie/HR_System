(() => {
  document.querySelectorAll('[data-hiring-dialog]').forEach(dialog => {
    dialog.showModal();
    dialog.querySelectorAll('[data-close-hiring]').forEach(button => button.addEventListener('click', () => dialog.close()));
  });
  const form = document.querySelector('[data-hiring-new]');
  if (!form) return;
  const department = form.elements.department;
  const recipient = form.elements.approver;
  if (!recipient) {
    form.elements.job_description.required = true;
    return;
  }
  const role = form.querySelector('[data-approver-role]');
  const message = form.querySelector('[data-approver-message]');
  let candidates = [], version = 0;

  function showRequestFields() {
    const reducing = form.elements.kind.value === 'decrease';
    recipient.required = true;
    form.querySelector('[data-reduction-note]').hidden = !reducing;
  }

  function showPeople() {
    const selected = recipient.value;
    const visible = candidates.filter(person => !role.value || person.role === role.value);
    recipient.replaceChildren(new Option('请选择审批人', ''), ...visible.map(person =>
      new Option(`${person.name} · ${person.role_label}`, person.id)));
    if (visible.some(person => String(person.id) === selected)) recipient.value = selected;
  }

  async function loadPeople() {
    const current = ++version, selected = recipient.value;
    candidates = [];
    role.replaceChildren(new Option('全部可选角色', ''));
    recipient.replaceChildren(new Option('请选择审批人', ''));
    recipient.disabled = false;
    if (!department.value) { message.textContent = '请先选择业务组。'; return; }
    recipient.disabled = true;
    message.textContent = '正在获取可选审批人…';
    try {
      const response = await fetch(`${form.dataset.approversUrl}?department=${encodeURIComponent(department.value)}`, {headers: {Accept: 'application/json'}});
      if (response.redirected) throw new Error('登录已过期，请刷新后重试。');
      if (!response.ok) throw new Error('无法获取审批人，请核对团队权限后重试。');
      const result = await response.json();
      if (current !== version) return;
      candidates = result.approvers;
      const roles = new Map(candidates.map(person => [person.role, person.role_label]));
      role.replaceChildren(new Option('全部可选角色', ''), ...[...roles].map(([value, label]) => new Option(label, value)));
      showPeople();
      if (candidates.some(person => String(person.id) === selected)) recipient.value = selected;
      message.textContent = candidates.length ? '申请将发送给选中的具体账号。' : '暂无其他可选审批人，请联系管理员配置账号及团队权限。';
    } catch (error) {
      if (current === version) message.textContent = error.message;
    } finally {
      if (current === version) recipient.disabled = false;
    }
  }
  department.addEventListener('change', loadPeople);
  role.addEventListener('change', showPeople);
  form.elements.kind.addEventListener('change', showRequestFields);
  showRequestFields();
  loadPeople();
})();
