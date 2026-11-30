(() => {
  const script = document.currentScript;
  const motion = matchMedia('(prefers-reduced-motion: reduce)');
  const mouse = matchMedia('(any-pointer: fine)');
  const preferenceKey = 'heci-money-cursor';
  let preference = localStorage.getItem(preferenceKey);
  const assets = [script.dataset.note, script.dataset.coin].map(src => {
    const image = new Image();
    image.src = src;
    image.alt = '';
    image.draggable = false;
    return image;
  });
  const active = new Map();
  let layer = null;
  let point = null;
  let anchor = null;
  let frame = 0;
  let sequence = 0;
  const toggle = document.createElement('button');
  toggle.type = 'button';
  toggle.className = 'money-cursor-toggle small secondary';
  toggle.dataset.moneyCursorToggle = '';
  document.body.append(toggle);

  function wantsMotion() {
    return preference === 'on' || (preference !== 'off' && !motion.matches);
  }

  function updateToggle() {
    const on = wantsMotion();
    toggle.textContent = `鼠标动效：${on ? '开' : '关'}`;
    toggle.setAttribute('aria-label', `${on ? '关闭' : '开启'}鼠标动效`);
    toggle.setAttribute('aria-pressed', String(on));
  }

  function enabled() {
    return mouse.matches && wantsMotion() && !document.hidden;
  }

  function clear() {
    cancelAnimationFrame(frame);
    frame = 0;
    point = null;
    anchor = null;
    active.forEach((image, animation) => {
      animation.cancel();
      image.remove();
    });
    active.clear();
  }

  function emit(x, y, pop = false) {
    if (!layer) {
      layer = document.createElement('div');
      layer.className = 'money-cursor-layer';
      layer.setAttribute('aria-hidden', 'true');
      document.body.append(layer);
    }
    if (active.size >= 12) {
      const [oldest, image] = active.entries().next().value;
      oldest.cancel();
      image.remove();
      active.delete(oldest);
    }
    const isCoin = pop || sequence++ % 3 === 2;
    const image = assets[isCoin ? 1 : 0].cloneNode();
    image.className = `money-cursor-sprite${isCoin ? ' is-coin' : ''}${pop ? ' money-cursor-pop' : ''}`;
    const size = pop ? 44 : isCoin ? 32 : 64;
    image.style.width = `${size}px`;
    image.style.left = `${x - size / 2}px`;
    image.style.top = `${y - (isCoin ? size : size * .56) / 2}px`;
    const tilt = (Math.random() - .5) * 26;
    const drift = (Math.random() - .5) * 32;
    const keyframes = pop ? [
      { transform: 'translate3d(0,-8px,0) scale(.35) rotate(-18deg)', opacity: 0 },
      { transform: 'translate3d(4px,-62px,0) scale(1.1) rotate(8deg)', opacity: 1, offset: .35 },
      { transform: 'translate3d(12px,-82px,0) scale(1) rotate(18deg)', opacity: 1, offset: .62 },
      { transform: 'translate3d(22px,-58px,0) scale(.7) rotate(30deg)', opacity: 0 },
    ] : [
      { transform: `translate3d(0,10px,0) scale(.45) rotate(${tilt - 8}deg)`, opacity: 0 },
      { transform: `translate3d(0,0,0) scale(1) rotate(${tilt}deg)`, opacity: .9, offset: .18 },
      { transform: `translate3d(${drift * .4}px,6px,0) scale(.96) rotate(${tilt + 5}deg)`, opacity: .8, offset: .55 },
      { transform: `translate3d(${drift}px,36px,0) scale(.65) rotate(${tilt + 16}deg)`, opacity: 0 },
    ];
    layer.append(image);
    const animation = image.animate(keyframes, { duration: pop ? 900 : 760, easing: 'linear' });
    active.set(animation, image);
    animation.onfinish = animation.oncancel = () => {
      image.remove();
      active.delete(animation);
    };
  }

  function drawTrail() {
    frame = 0;
    if (!enabled() || !point || !anchor) return;
    let distance = Math.hypot(point.x - anchor.x, point.y - anchor.y);
    let emitted = 0;
    while (distance >= 64 && emitted < 3) {
      const ratio = 64 / distance;
      anchor = {
        x: anchor.x + (point.x - anchor.x) * ratio,
        y: anchor.y + (point.y - anchor.y) * ratio,
      };
      emit(anchor.x, anchor.y + 20);
      distance -= 64;
      emitted++;
    }
    if (distance >= 64) anchor = { ...point };
  }

  document.addEventListener('pointermove', event => {
    if (!enabled() || event.pointerType !== 'mouse' || event.buttons) return;
    if (event.target.closest('input, textarea, select, [contenteditable]:not([contenteditable="false"])')) {
      anchor = null;
      return;
    }
    point = { x: event.clientX, y: event.clientY };
    if (!anchor) anchor = { ...point };
    if (!frame) frame = requestAnimationFrame(drawTrail);
  }, { passive: true });

  document.addEventListener('pointerdown', event => {
    if (!enabled() || event.pointerType !== 'mouse' || event.button !== 0) return;
    if (event.target.closest('input, textarea, select, label, [data-money-cursor-toggle], [contenteditable]:not([contenteditable="false"])')) return;
    emit(event.clientX, event.clientY, true);
  }, { passive: true });

  document.documentElement.addEventListener('pointerleave', clear);
  document.addEventListener('visibilitychange', clear);
  window.addEventListener('blur', clear);
  window.addEventListener('scroll', clear, { passive: true });
  toggle.addEventListener('click', () => {
    preference = wantsMotion() ? 'off' : 'on';
    localStorage.setItem(preferenceKey, preference);
    clear();
    updateToggle();
  });
  motion.addEventListener('change', () => {
    clear();
    updateToggle();
  });
  mouse.addEventListener('change', clear);
  updateToggle();
})();
