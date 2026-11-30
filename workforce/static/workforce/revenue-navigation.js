(() => {
  const workspace = document.querySelector('.revenue-workspace');
  if (!workspace) return;
  const selector = workspace.querySelector('[data-revenue-selector]');
  const content = workspace.querySelector('[data-revenue-content]');
  const status = workspace.querySelector('[data-revenue-status]');
  let pending;
  let generation = 0;
  let drag;
  let suppressClick = false;
  const links = () => [...selector.querySelectorAll('[data-revenue-team]')];

  function saveOrder() {
    const order = links().map(link => link.dataset.revenueTeam).join(',');
    document.cookie = `${selector.dataset.orderCookie}=${order}; Path=/targets/; Max-Age=31536000; SameSite=Lax${location.protocol === 'https:' ? '; Secure' : ''}`;
    status.textContent = '展示顺序已保存，首位团队将在下次进入时优先展示。';
  }

  selector.addEventListener('dragstart', event => event.preventDefault());
  selector.addEventListener('pointerdown', event => {
    if (event.button !== 0 || !event.isPrimary || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest('[data-revenue-team]');
    if (!link) return;
    suppressClick = false;
    drag = {link, id: event.pointerId, x: event.clientX, y: event.clientY, moved: false, original: links()};
  });
  selector.addEventListener('pointermove', event => {
    if (!drag || event.pointerId !== drag.id) return;
    if (!drag.moved) {
      if (Math.abs(event.clientX - drag.x) < 8 || Math.abs(event.clientX - drag.x) < Math.abs(event.clientY - drag.y)) return;
      drag.moved = true;
      selector.setPointerCapture(event.pointerId);
      drag.link.classList.add('is-dragging');
    }
    event.preventDefault();
    const ordered = links();
    const target = ordered.find(link => {
      const rect = link.getBoundingClientRect();
      return event.clientX >= rect.left && event.clientX <= rect.right;
    });
    if (target && target !== drag.link) {
      selector.insertBefore(drag.link, ordered.indexOf(drag.link) < ordered.indexOf(target) ? target.nextSibling : target);
    }
  });

  function finishDrag(event) {
    if (!drag || event.pointerId !== drag.id) return;
    const current = drag;
    drag = null;
    current.link.classList.remove('is-dragging');
    if (selector.hasPointerCapture(event.pointerId)) selector.releasePointerCapture(event.pointerId);
    if (!current.moved) return;
    suppressClick = true;
    setTimeout(() => { suppressClick = false; }, 0);
    if (event.type === 'pointercancel') current.original.forEach(link => selector.append(link));
    else saveOrder();
  }
  selector.addEventListener('pointerup', finishDrag);
  selector.addEventListener('pointercancel', finishDrag);
  selector.addEventListener('keydown', event => {
    if (!event.altKey || !['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
    const link = event.target.closest('[data-revenue-team]');
    if (!link) return;
    event.preventDefault();
    const neighbor = event.key === 'ArrowLeft' ? link.previousElementSibling : link.nextElementSibling;
    if (!neighbor) return;
    selector.insertBefore(link, event.key === 'ArrowLeft' ? neighbor : neighbor.nextSibling);
    link.focus();
    saveOrder();
  });

  async function navigate(url, push = true) {
    pending?.abort();
    const request = new AbortController();
    const current = ++generation;
    pending = request;
    selector.setAttribute('aria-busy', 'true');
    status.textContent = '';
    try {
      const response = await fetch(url, {
        credentials: 'same-origin', cache: 'no-store', signal: request.signal,
        headers: {'X-Requested-With': 'XMLHttpRequest'},
      });
      if (!response.ok) throw new Error('Unable to load team');
      const page = new DOMParser().parseFromString(await response.text(), 'text/html');
      const nextSelector = page.querySelector('[data-revenue-selector]');
      const nextContent = page.querySelector('[data-revenue-content]');
      if (!nextSelector || !nextContent) {
        window.location.assign(response.url);
        return;
      }
      if (pending !== request) return;
      const selected = nextSelector.dataset.selectedTeam;
      content.hidden = true;
      content.classList.add('is-entering');
      content.replaceChildren(...nextContent.childNodes);
      selector.dataset.selectedTeam = selected;
      selector.classList.toggle('is-compact', Boolean(selected));
      selector.querySelectorAll('[data-revenue-team]').forEach(link => {
        const nextLink = nextSelector.querySelector(`[data-revenue-team="${link.dataset.revenueTeam}"]`);
        link.href = nextLink.href;
        link.querySelector('h2').textContent = nextLink.querySelector('h2').textContent;
        link.querySelector('.tag')?.remove();
        const nextTag = nextLink.querySelector('.tag');
        if (nextTag) link.prepend(nextTag.cloneNode(true));
        const description = link.querySelector('p');
        const nextDescription = nextLink.querySelector('p');
        if (nextDescription) {
          if (description) description.textContent = nextDescription.textContent;
          else link.querySelector('h2').after(nextDescription.cloneNode(true));
        } else description?.remove();
        if (link.dataset.revenueTeam === selected) link.setAttribute('aria-current', 'page');
        else link.removeAttribute('aria-current');
      });
      workspace.querySelector('[data-revenue-heading]').replaceChildren(
        ...page.querySelector('[data-revenue-heading]').childNodes);
      document.querySelectorAll('main > .notice[role="status"]').forEach(message => message.remove());
      if (push) history.pushState(null, '', url);
      content.hidden = !selected;
      document.dispatchEvent(new CustomEvent('revenue:loaded'));
      if (selected) {
        // Commit the invisible position before starting the upward transition.
        void content.offsetHeight;
        requestAnimationFrame(() => requestAnimationFrame(() => {
          if (current === generation) content.classList.remove('is-entering');
        }));
      } else content.classList.remove('is-entering');
    } catch (error) {
      if (error.name !== 'AbortError' && current === generation) {
        content.classList.remove('is-entering');
        status.textContent = '切换未完成，请重试；也可以刷新页面后进入。';
      }
    } finally {
      if (pending === request) {
        selector.removeAttribute('aria-busy');
        pending = null;
      }
    }
  }

  workspace.addEventListener('click', event => {
    if (suppressClick) {
      event.preventDefault();
      return;
    }
    const link = event.target.closest('[data-revenue-team]');
    if (!link || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const url = new URL(link.href);
    if (url.origin !== location.origin) return;
    event.preventDefault();
    if (url.href !== location.href || pending) navigate(url.href);
  });
  window.addEventListener('popstate', () => navigate(location.href, false));
})();
