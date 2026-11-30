function localDate(year, month, day) {
  const date = new Date(0);
  date.setFullYear(year, month, day);
  date.setHours(12, 0, 0, 0);
  return date;
}

export function formatDate(date) {
  return `${String(date.getFullYear()).padStart(4, '0')}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
}

export function monthCells(year, month) {
  const first = localDate(year, month, 1);
  const offset = (first.getDay() + 6) % 7;
  return Array.from({length: 42}, (_, index) => localDate(year, month, 1 - offset + index));
}

function initializeCalendar() {
  const popup = document.createElement('div');
  popup.className = 'revenue-calendar';
  popup.id = 'revenue-calendar';
  popup.hidden = true;
  popup.setAttribute('role', 'dialog');
  popup.setAttribute('aria-modal', 'false');
  popup.setAttribute('aria-labelledby', 'revenue-calendar-title');
  document.body.append(popup);
  document.documentElement.classList.add('calendar-enhanced');

  let input = null;
  let trigger = null;
  let viewing = null;
  let focused = '';
  let mode = 'days';
  let yearStart = 0;

  function close(restoreFocus = false) {
    if (popup.hidden) return;
    popup.hidden = true;
    trigger?.setAttribute('aria-expanded', 'false');
    if (restoreFocus && trigger?.isConnected) trigger.focus({preventScroll: true});
    input = null;
    trigger = null;
  }

  function place() {
    const anchor = input.closest('.revenue-date-control').getBoundingClientRect();
    const width = Math.min(320, window.innerWidth - 24);
    popup.style.width = `${width}px`;
    popup.style.maxHeight = `${window.innerHeight - 24}px`;
    const height = popup.offsetHeight;
    const top = anchor.bottom + 8 + height <= window.innerHeight - 12
      ? anchor.bottom + 8 : anchor.top - height - 8;
    popup.style.left = `${Math.max(12, Math.min(anchor.left, window.innerWidth - width - 12))}px`;
    popup.style.top = `${Math.max(12, top)}px`;
  }

  function focusDay() {
    popup.querySelector(`[data-date="${focused}"]`)?.focus({preventScroll: true});
  }

  function render() {
    const year = viewing.getFullYear();
    const month = viewing.getMonth();
    const today = formatDate(new Date());
    const form = input.form;
    const start = form?.elements.start_date?.value;
    const end = form?.elements.end_date?.value;
    const label = input.name === 'start_date' ? '开始日期' : '结束日期';
    const previousDisabled = mode === 'years' ? yearStart === 1 : year === 1 && (mode === 'months' || month === 0);
    const nextDisabled = mode === 'years' ? yearStart === 9988 : year === 9999 && (mode === 'months' || month === 11);
    const stepLabel = mode === 'years' ? '12年' : mode === 'months' ? '一年' : '个月';
    popup.innerHTML = `
      <div class="revenue-calendar-caption" id="revenue-calendar-title">选择${label}</div>
      <div class="revenue-calendar-header">
        <button type="button" data-month-step="-1" aria-label="上${stepLabel}" ${previousDisabled ? 'disabled' : ''}>‹</button>
        <div class="revenue-calendar-heading">
          ${mode === 'years' ? `<span>${yearStart} — ${yearStart + 11}</span>` : `
          <button type="button" data-calendar-mode="years" aria-label="选择年份">${year}年<span aria-hidden="true">⌄</span></button>
          <button type="button" data-calendar-mode="months" aria-label="选择月份" aria-expanded="${mode === 'months'}">${month + 1}月<span aria-hidden="true">⌄</span></button>`}
        </div>
        <button type="button" data-month-step="1" aria-label="下${stepLabel}" ${nextDisabled ? 'disabled' : ''}>›</button>
      </div>
      <div class="revenue-calendar-body">${mode !== 'days' ? `
      <div class="revenue-calendar-periods" role="group" aria-label="${mode === 'years' ? '年份' : '月份'}">${Array.from({length: 12}, (_, index) => {
        const value = mode === 'years' ? yearStart + index : index;
        const selected = mode === 'years' ? value === year : value === month;
        return `<button type="button" data-${mode === 'years' ? 'year' : 'month'}="${value}" class="${selected ? 'is-selected' : ''}" aria-pressed="${selected}">${mode === 'years' ? value + '年' : value + 1 + '月'}</button>`;
      }).join('')}</div>` : `
      <div class="revenue-calendar-week" aria-hidden="true">${['一', '二', '三', '四', '五', '六', '日'].map(day => `<span>${day}</span>`).join('')}</div>
      <div class="revenue-calendar-days" role="group" aria-label="日期">${monthCells(year, month).map(date => {
        const value = formatDate(date);
        const classes = [
          date.getMonth() !== month ? 'is-outside' : '',
          value === input.value ? 'is-selected' : '',
          value === today ? 'is-today' : '',
          start && end && start <= end && value > start && value < end ? 'is-in-range' : '',
        ].filter(Boolean).join(' ');
        return `<button type="button" class="${classes}" data-date="${value}" tabindex="${value === focused ? 0 : -1}" aria-label="${date.getFullYear()}年${date.getMonth() + 1}月${date.getDate()}日${value === today ? '，今天' : ''}" aria-pressed="${value === input.value}" ${date.getFullYear() < 1 || date.getFullYear() > 9999 ? 'disabled' : ''}>${date.getDate()}</button>`;
      }).join('')}</div>`}</div>
      <div class="revenue-calendar-footer">${mode === 'days' ? '<button type="button" data-calendar-clear>清空</button>' : '<button type="button" data-calendar-back>返回日期</button>'}<button type="button" data-calendar-today>今天</button></div>`;
    place();
  }

  function open(button) {
    const target = document.getElementById(button.dataset.calendarFor);
    if (!target || target.matches(':disabled')) return;
    if (trigger === button && !popup.hidden) return close(true);
    close();
    input = target;
    trigger = button;
    const parts = input.value.split('-').map(Number);
    viewing = input.value ? localDate(parts[0], parts[1] - 1, parts[2]) : new Date();
    focused = formatDate(viewing);
    mode = 'days';
    popup.hidden = false;
    button.setAttribute('aria-expanded', 'true');
    render();
    focusDay();
  }

  function choose(value) {
    input.value = value;
    input.dispatchEvent(new Event('input', {bubbles: true}));
    input.dispatchEvent(new Event('change', {bubbles: true}));
    close(true);
  }

  document.addEventListener('click', event => {
    const button = event.target.closest('[data-calendar-for]');
    if (button) return open(button);
    if (!popup.hidden && !event.composedPath().includes(popup) && !input.closest('.revenue-date-control').contains(event.target)) close();
  });

  popup.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button || button.disabled) return;
    if (button.hasAttribute('data-date')) return choose(button.dataset.date);
    if (button.hasAttribute('data-calendar-clear')) return choose('');
    if (button.hasAttribute('data-calendar-today')) return choose(formatDate(new Date()));
    if (button.hasAttribute('data-calendar-mode')) {
      mode = button.dataset.calendarMode;
      yearStart = Math.max(1, Math.min(9988, Math.floor(viewing.getFullYear() / 10) * 10));
      render();
      popup.querySelector('.revenue-calendar-periods .is-selected').focus({preventScroll: true});
      return;
    }
    if (button.hasAttribute('data-year')) {
      viewing = localDate(Number(button.dataset.year), viewing.getMonth(), 1);
      mode = 'months';
      render();
      popup.querySelector('.revenue-calendar-periods .is-selected').focus({preventScroll: true});
      return;
    }
    if (button.hasAttribute('data-month') || button.hasAttribute('data-calendar-back')) {
      if (button.hasAttribute('data-month')) viewing = localDate(viewing.getFullYear(), Number(button.dataset.month), 1);
      mode = 'days';
      focused = formatDate(viewing);
      render();
      focusDay();
      return;
    }
    if (button.hasAttribute('data-month-step')) {
      const step = button.dataset.monthStep;
      if (mode === 'years') yearStart = Math.max(1, Math.min(9988, yearStart + Number(step) * 12));
      else viewing = localDate(viewing.getFullYear() + (mode === 'months' ? Number(step) : 0), viewing.getMonth() + (mode === 'days' ? Number(step) : 0), 1);
      focused = formatDate(viewing);
      render();
      popup.querySelector(`[data-month-step="${step}"]`).focus({preventScroll: true});
    }
  });

  document.addEventListener('keydown', event => {
    if (event.target.matches('[data-calendar-input]') && ((event.altKey && event.key === 'ArrowDown') || event.key === 'F4')) {
      event.preventDefault();
      return open(event.target.closest('.revenue-date-control').querySelector('[data-calendar-for]'));
    }
    if (popup.hidden) return;
    if (event.key === 'Escape') {
      event.preventDefault();
      if (mode !== 'days') {
        const previousMode = mode;
        mode = 'days';
        focused = formatDate(viewing);
        render();
        popup.querySelector(`[data-calendar-mode="${previousMode}"]`).focus({preventScroll: true});
        return;
      }
      return close(true);
    }
    const period = event.target.closest('[data-year], [data-month]');
    if (period) {
      const buttons = [...popup.querySelectorAll('[data-year], [data-month]')];
      const index = buttons.indexOf(period);
      const offset = {ArrowLeft: -1, ArrowRight: 1, ArrowUp: -3, ArrowDown: 3}[event.key];
      if (offset !== undefined || event.key === 'Home' || event.key === 'End') {
        event.preventDefault();
        const next = event.key === 'Home' ? 0 : event.key === 'End' ? 11 : Math.max(0, Math.min(11, index + offset));
        buttons[next].focus({preventScroll: true});
      }
      return;
    }
    const day = event.target.closest('[data-date]');
    if (!day) return;
    const offsets = {ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7};
    const parts = day.dataset.date.split('-').map(Number);
    let date = localDate(parts[0], parts[1] - 1, parts[2]);
    if (event.key in offsets) date.setDate(date.getDate() + offsets[event.key]);
    else if (event.key === 'Home') date.setDate(date.getDate() - (date.getDay() + 6) % 7);
    else if (event.key === 'End') date.setDate(date.getDate() + 6 - (date.getDay() + 6) % 7);
    else if (event.key === 'PageUp' || event.key === 'PageDown') {
      const month = date.getMonth() + (event.key === 'PageUp' ? -1 : 1);
      date = localDate(parts[0], month, Math.min(parts[2], localDate(parts[0], month + 1, 0).getDate()));
    } else return;
    event.preventDefault();
    if (date.getFullYear() < 1 || date.getFullYear() > 9999) return;
    viewing = date;
    focused = formatDate(date);
    render();
    focusDay();
  });

  document.addEventListener('focusin', event => {
    if (!popup.hidden && !popup.contains(event.target) && !input.closest('.revenue-date-control').contains(event.target)) close();
  });
  window.addEventListener('resize', () => close());
  window.addEventListener('popstate', () => close());
  document.addEventListener('scroll', event => {
    if (!popup.contains(event.target)) close();
  }, true);
}

if (typeof document !== 'undefined') initializeCalendar();
