document.addEventListener('DOMContentLoaded', () => {
  const form = document.querySelector('#expense-form');
  if (!form) return;
  const mode = form.querySelector('[name="allocation_mode"]');
  const editor = form.querySelector('.expense-share-editor');
  const total = form.querySelector('[name="shares-TOTAL_FORMS"]');
  const rows = document.querySelector('#expense-shares');
  const sync = () => {
    editor.hidden = mode.value === 'pending';
    for (const input of rows.querySelectorAll('input,select')) input.disabled = editor.hidden;
  };
  mode.addEventListener('change', sync);
  document.querySelector('#add-expense-share').addEventListener('click', () => {
    const index = Number(total.value);
    if (index >= 500) return;
    rows.insertAdjacentHTML('beforeend', document.querySelector('#expense-share-template').innerHTML.replaceAll('__prefix__', String(index)));
    total.value = String(index + 1);
  });
  form.addEventListener('submit', () => { if (mode.value === 'pending') total.value = '0'; });
  sync();
});
