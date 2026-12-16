const dropZone = document.querySelector('.directory-drop');
if (dropZone) {
  const input = dropZone.querySelector('input[type=file]');
  const error = dropZone.querySelector('[role=alert]');
  dropZone.addEventListener('dragover', event => {
    if (!event.dataTransfer.types.includes('Files')) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = 'copy';
    dropZone.classList.add('is-dragging');
  });
  dropZone.addEventListener('dragleave', event => {
    if (!dropZone.contains(event.relatedTarget)) dropZone.classList.remove('is-dragging');
  });
  dropZone.addEventListener('drop', event => {
    event.preventDefault();
    dropZone.classList.remove('is-dragging');
    const files = event.dataTransfer.files;
    if (files.length !== 1 || !/\.(xlsx|csv)$/i.test(files[0].name)) {
      input.value = '';
      error.textContent = '请一次拖入一个 XLSX 或 CSV 名单文件。';
      error.hidden = false;
      return;
    }
    input.files = files;
    input.dispatchEvent(new Event('change', {bubbles: true}));
  });
  input.addEventListener('change', () => { error.hidden = true; });
}

document.querySelectorAll('[data-group-choice]').forEach(select => {
  const label = select.parentElement.querySelector('[data-move-date]');
  const date = label.querySelector('input');
  function toggleDate() {
    const moving = select.value.startsWith('move-');
    label.hidden = !moving;
    date.disabled = !moving;
    date.required = moving;
  }
  select.addEventListener('change', toggleDate);
  toggleDate();
});
