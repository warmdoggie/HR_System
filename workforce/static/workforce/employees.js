document.querySelector('.employee-form')?.addEventListener('invalid', event => {
  const section = event.target.closest('details');
  if (section) section.open = true;
}, true);

document.querySelectorAll('.employee-filters').forEach(form => {
  let timer;
  const submit = () => {
    clearTimeout(timer);
    form.requestSubmit();
  };
  form.querySelectorAll('select').forEach(select => select.addEventListener('change', submit));
  const search = form.querySelector('[type="search"]');
  const scheduleSearch = event => {
    clearTimeout(timer);
    if (!event.isComposing) timer = setTimeout(submit, 350);
  };
  search.addEventListener('input', scheduleSearch);
  search.addEventListener('compositionstart', () => clearTimeout(timer));
  search.addEventListener('compositionend', scheduleSearch);
  form.addEventListener('submit', () => clearTimeout(timer));
});

const exportForm = document.querySelector('#employee-export');
if (exportForm) {
  const boxes = [...document.querySelectorAll('input[name="selected"]')];
  const selectAll = document.querySelector('#employee-select-all');
  const count = document.querySelector('#employee-selection');
  const initialText = count.textContent;
  const updateSelection = () => {
    const selected = boxes.filter(box => box.checked).length;
    count.textContent = selected ? `已勾选 ${selected} 人` : initialText;
    exportForm.querySelector('button').textContent = selected ? '下载勾选人员' : '下载筛选结果';
    selectAll.checked = boxes.length > 0 && selected === boxes.length;
    selectAll.indeterminate = selected > 0 && selected < boxes.length;
  };
  boxes.forEach(box => box.addEventListener('change', updateSelection));
  selectAll.addEventListener('change', () => {
    boxes.forEach(box => { box.checked = selectAll.checked; });
    updateSelection();
  });
  updateSelection();
}

document.querySelector('.employee-confirm')?.addEventListener('formdata', event => {
  const choices = {};
  for (const [name, value] of [...event.formData.entries()]) {
    if (name.startsWith('choice_')) {
      choices[name] = value;
      event.formData.delete(name);
    }
  }
  event.formData.set('choices', JSON.stringify(choices));
});
