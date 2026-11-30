(() => {
  const palettes = [
    ['blue', '蓝紫 · 玫瑰粉', '蓝紫主色 / 玫瑰粉图表 / 浅雾白底'],
    ['clay', '暖橙 · 淡紫', '暖橙主色 / 淡紫图表 / 奶油白底'],
    ['violet', '柔紫 · 湖水青', '柔紫主色 / 湖水青图表 / 浅紫白底'],
  ];
  const valid = id => palettes.some(palette => palette[0] === id);
  let selected = 'blue';
  try {
    const saved = localStorage.getItem('heci-palette');
    if (valid(saved)) selected = saved;
  } catch {
    // The current page still supports previews when browser storage is unavailable.
  }
  document.documentElement.dataset.palette = selected;

  document.addEventListener('DOMContentLoaded', () => {
    const sidebar = document.querySelector('.sidebar');
    if (!sidebar) return;
    const trigger = document.createElement('button');
    trigger.type = 'button';
    trigger.className = 'palette-trigger';
    trigger.dataset.openPalettes = '';
    trigger.innerHTML = '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M12 3a9 9 0 1 0 0 18h1a2 2 0 0 0 1.5-3.3 1.3 1.3 0 0 1 1-2.2H17a4 4 0 0 0 4-4C21 6.8 17 3 12 3Z"/><circle cx="7.5" cy="10" r=".7"/><circle cx="10.5" cy="6.5" r=".7"/><circle cx="15" cy="7" r=".7"/><circle cx="17.5" cy="10.5" r=".7"/></svg>';
    trigger.setAttribute('aria-label', '配色方案');
    trigger.title = '配色方案';
    trigger.setAttribute('aria-haspopup', 'dialog');
    trigger.setAttribute('aria-controls', 'palette-picker');
    sidebar.classList.add('has-palette-picker');
    sidebar.insertBefore(trigger, sidebar.querySelector('.sidebar-bottom'));

    const dialog = document.createElement('dialog');
    dialog.id = 'palette-picker';
    dialog.className = 'palette-picker';
    dialog.setAttribute('aria-labelledby', 'palette-picker-title');
    dialog.setAttribute('aria-describedby', 'palette-picker-description');
    dialog.innerHTML = `
      <div class="palette-picker-heading"><div><h2 id="palette-picker-title">选择配色方案</h2>
      <p id="palette-picker-description">点击预览整页效果，当前浏览器会记住你的选择。</p></div>
      <button type="button" class="palette-close" data-close-palettes autofocus>完成</button></div>
      <div class="palette-options">${palettes.map(([id, name, note], index) => `
        <button type="button" class="palette-option" data-palette-option="${id}" data-palette-preview="${id}" aria-pressed="${id === selected}">
          <span class="palette-preview" aria-hidden="true">
            <span class="palette-preview-nav"><b>HECI Team</b><i></i><i></i><i></i></span>
            <span class="palette-preview-main"><span class="palette-preview-hero"><i></i><i></i></span><span class="palette-preview-chart"><i></i><i></i><i></i></span></span>
            <span class="palette-preview-bottom"><i></i><i></i><i></i></span>
          </span>
          <span class="palette-option-caption"><span>${String(index + 1).padStart(2, '0')}</span><strong>${name}</strong></span><small>${note}</small>
        </button>`).join('')}</div>
      <p class="palette-current" role="status" aria-live="polite"></p>`;
    const status = dialog.querySelector('.palette-current');
    const updateStatus = () => { status.textContent = `当前配色：${palettes.find(palette => palette[0] === selected)[1]}`; };
    updateStatus();
    document.body.append(dialog);
    trigger.addEventListener('click', () => dialog.showModal());
    dialog.querySelector('[data-close-palettes]').addEventListener('click', () => dialog.close());
    dialog.addEventListener('close', () => trigger.focus());
    dialog.addEventListener('click', event => {
      const option = event.target.closest('[data-palette-option]');
      if (!option) return;
      selected = option.dataset.paletteOption;
      document.documentElement.dataset.palette = selected;
      dialog.querySelectorAll('[data-palette-option]').forEach(button => {
        button.setAttribute('aria-pressed', String(button === option));
      });
      try {
        localStorage.setItem('heci-palette', selected);
      } catch {
        // Preview remains available without persistent browser storage.
      }
      updateStatus();
    });
  });
})();
