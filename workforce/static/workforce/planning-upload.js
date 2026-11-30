const fileInput = document.querySelector('#planning-file');
if (fileInput) {
  const field = fileInput.closest('[data-file-field]');
  const name = field.querySelector('[data-file-name]');
  const action = field.querySelector('[data-file-action]');
  const initialName = name.textContent;
  fileInput.addEventListener('change', () => {
    const file = fileInput.files[0];
    name.textContent = file ? file.name : initialName;
    action.textContent = file ? '重新选择文件' : '点击选择文件';
    field.classList.toggle('has-file', Boolean(file));
  });
}
