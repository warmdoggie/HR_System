document.addEventListener('DOMContentLoaded', () => {
  const form = document.querySelector('#expense-form');
  if (!form) return;
  const mode = form.querySelector('[name="allocation_mode"]');
  const editor = form.querySelector('.expense-share-editor');
  const total = form.querySelector('[name="shares-TOTAL_FORMS"]');
  const rows = document.querySelector('#expense-shares');
  const template = document.querySelector('#expense-share-template');
  const employeeIds = JSON.parse(document.querySelector('#expense-share-employees').textContent);
  const employeeOptions = Array.from(template.content.querySelector('[name$="-employee"]').options);
  function filterEmployees(row, keepInvalid = false) {
    const department = row.querySelector('[name$="-organization"]').value;
    const employee = row.querySelector('[name$="-employee"]');
    const value = employee.value;
    const eligible = new Set(employeeIds[department] || []);
    const options = employeeOptions.filter(option => !option.value || eligible.has(option.value))
      .map(option => option.cloneNode(true));
    if (!department) options[0].textContent = '先选择部门';
    else if (!eligible.size) options[0].textContent = '本月无可选员工';
    if (keepInvalid && value && !eligible.has(value)) {
      const selected = employee.selectedOptions[0].cloneNode(true);
      selected.textContent += '（归属不符）';
      options.push(selected);
    }
    employee.replaceChildren(...options);
    employee.value = eligible.has(value) || keepInvalid ? value : '';
  }
  for (const row of rows.children) filterEmployees(row, true);
  rows.addEventListener('change', event => {
    if (event.target.matches('select[name$="-organization"]')) {
      filterEmployees(event.target.closest('.expense-share-row'));
    }
  });
  const sync = () => {
    editor.hidden = mode.value === 'pending';
    for (const input of rows.querySelectorAll('input,select')) input.disabled = editor.hidden;
  };
  mode.addEventListener('change', sync);
  document.querySelector('#add-expense-share').addEventListener('click', () => {
    const index = Number(total.value);
    if (index >= 500) return;
    rows.insertAdjacentHTML('beforeend', template.innerHTML.replaceAll('__prefix__', String(index)));
    filterEmployees(rows.lastElementChild);
    total.value = String(index + 1);
  });
  form.addEventListener('submit', () => { if (mode.value === 'pending') total.value = '0'; });
  sync();
});
