(() => {
  const root = document.querySelector('.org-workspace');
  if (!root) return;

  root.querySelectorAll('[data-open]').forEach(button => {
    button.addEventListener('click', () => {
      const dialog = document.getElementById(button.dataset.open);
      const form = dialog.querySelector('form');
      form.reset();
      dialog.querySelector('[role=alert]').textContent = '';
      if (button.dataset.group) {
        dialog.querySelector('[data-group-name]').textContent = button.dataset.name;
        form.elements.department.value = button.dataset.group;
        form.elements.headcount.value = button.dataset.value;
        form.elements.version.value = button.dataset.version;
      }
      dialog.showModal();
    });
  });
  root.querySelectorAll('[data-close]').forEach(button => {
    button.addEventListener('click', () => button.closest('dialog').close());
  });

  root.querySelectorAll('[data-workspace-form]').forEach(form => {
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const button = event.submitter;
      const alert = form.querySelector('[role=alert]');
      button.disabled = true;
      try {
        const response = await fetch(form.getAttribute('action'), {
          method: 'POST', body: new FormData(form), headers: { Accept: 'application/json' }
        });
        if (response.redirected || response.status === 403) {
          alert.textContent = '请刷新页面并确认账号权限。';
          return;
        }
        const result = await response.json();
        if (!response.ok) {
          alert.textContent = result.error || Object.values(result.errors).flat().join('，');
          return;
        }
        location.reload();
      } catch {
        alert.textContent = '未能确认保存结果，请刷新后核对。';
      } finally {
        button.disabled = false;
      }
    });
  });

  const dialog = document.getElementById('change-member');
  if (!dialog) return;
  const editor = dialog.querySelector('[data-editor]');
  const alert = dialog.querySelector('[role=alert]');
  let controller;
  const editorHeaders = {'X-Roster-Editor': '1'};
  function renderEditor(html, url, original) {
    editor.innerHTML = html;
    const form = editor.querySelector('.movement-form');
    if (!form) {
      editor.textContent = '无法读取异动表单，请刷新后重试。';
      return;
    }
    form.action = url;
    setupMovementForm(form);
    const kind = form.elements.kind;
    const baseline = original || new FormData(form);
    const secondary = ['previous_status', 'previous_grade', 'old_salary', 'job_grade', 'new_salary'];
    const more = document.createElement('button');
    more.type = 'button';
    more.className = 'text-button';
    let expanded = Boolean(form.querySelector('.errorlist'));
    form.elements.reason.parentElement.before(more);
    function simplify() {
      const departure = kind.value === 'departure';
      const transfer = kind.value === 'transfer';
      more.hidden = !transfer;
      more.textContent = expanded ? '收起职级与薪酬' : '调整职级与薪酬';
      more.setAttribute('aria-expanded', String(expanded));
      for (const key of [...secondary, 'department', 'position']) {
        const field = form.elements[key];
        if (!field || field.type === 'hidden') continue;
        const hide = departure || (transfer && !expanded && secondary.includes(key));
        field.parentElement.classList.toggle('org-collapsed', hide);
        if (hide) field.value = baseline.get(key) ?? '';
      }
      form.elements.department.dispatchEvent(new Event('change'));
      form.querySelector('button:not([type=button])').textContent = departure ? '确认离职' : '保存异动';
    }
    more.addEventListener('click', () => {
      expanded = !expanded;
      simplify();
    });
    kind.addEventListener('change', simplify);
    simplify();
    form.elements.effective_on.focus();
    form.addEventListener('submit', event => saveMovement(event, baseline));
  }
  async function saveMovement(event, baseline) {
    event.preventDefault();
    const form = event.target;
    const submit = event.submitter;
    submit.disabled = true;
    dialog.querySelector('[data-close]').disabled = true;
    alert.textContent = '';
    try {
      const response = await fetch(form.action, {
        method:'POST', body:new FormData(form), headers:editorHeaders
      });
      if (response.ok && !response.redirected && (await response.json()).saved) {
        location.reload();
      } else if ([400,409].includes(response.status) && response.headers.get('content-type')?.includes('text/html')) {
        renderEditor(await response.text(), form.action, baseline);
      } else {
        alert.textContent = '请刷新花名册并核对当前公司、权限或人员状态。';
      }
    } catch {
      alert.textContent = '请刷新花名册核对处理结果。';
    } finally {
      submit.disabled = false;
      dialog.querySelector('[data-close]').disabled = false;
    }
  }
  dialog.addEventListener('cancel', event => {
    if (dialog.querySelector('[data-close]').disabled) event.preventDefault();
  });
  dialog.addEventListener('close', () => {
    controller.abort();
    editor.replaceChildren();
  });
  root.querySelectorAll('[data-move]').forEach(link => {
    link.addEventListener('click', async event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey) return;
      event.preventDefault();
      controller = new AbortController();
      alert.textContent = '';
      editor.textContent = '正在读取任职信息…';
      dialog.showModal();
      try {
        const response = await fetch(link.href, {signal:controller.signal, headers:editorHeaders});
        if (!response.ok || response.redirected) {
          editor.textContent = '该人员当前无法办理异动，请刷新花名册后核对。';
          return;
        }
        renderEditor(await response.text(), link.href);
      } catch (error) {
        if (error.name !== 'AbortError') location.assign(link.href);
      }
    });
  });
})();
