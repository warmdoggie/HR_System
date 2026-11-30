document.querySelectorAll('[data-movement-dialog]').forEach(button => {
  button.addEventListener('click', () => {
    document.getElementById(button.dataset.movementDialog).showModal();
  });
});

document.querySelectorAll('.movement-filters').forEach(form => {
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

const picker = document.querySelector('.movement-picker');
if (picker) {
  const department = picker.querySelector('#movement-department');
  const search = picker.querySelector('#movement-person-search');
  const people = [...picker.querySelectorAll('.movement-person')];
  const status = picker.querySelector('.movement-picker-status');
  const editorContent = document.querySelector('.movement-editor-content');
  const editorEmpty = document.querySelector('.movement-editor-empty');
  function filterPeople() {
    const query = search.value.trim().toLocaleLowerCase();
    const searching = Boolean(department.value || query);
    let count = 0;
    people.forEach(person => {
      const matches = searching && (!department.value || person.dataset.department === department.value)
        && (!query || person.dataset.search.toLocaleLowerCase().includes(query));
      person.hidden = !matches;
      if (matches) count++;
    });
    status.textContent = !searching ? '选择部门，或搜索姓名 / 工号' : count ? `${count} 人 · 点击选择` : '没有匹配人员';
  }
  function changeFilter() {
    editorContent.hidden = true;
    editorEmpty.hidden = false;
    people.forEach(person => person.classList.remove('is-selected'));
    filterPeople();
  }
  department.addEventListener('change', changeFilter);
  search.addEventListener('input', changeFilter);
  search.addEventListener('keydown', event => {
    if (event.key === 'Enter') event.preventDefault();
  });
  filterPeople();
}
