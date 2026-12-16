(() => {
  const dialog = document.querySelector('[data-revenue-setup]');
  if (!dialog?.showModal) return;

  const key = `heci-revenue-setup:${dialog.dataset.revenueSetup}`;
  let storage;
  try {
    storage = window.localStorage;
    if (storage.getItem(key)) return;
  } catch {
    storage = null;
  }

  function acknowledge() {
    try {
      storage?.setItem(key, '1');
    } catch {
      // The guide can still be dismissed when browser storage is unavailable.
    }
  }

  dialog.addEventListener('close', acknowledge, {once: true});
  dialog.querySelector('[data-revenue-setup-create]')?.addEventListener('click', acknowledge);
  dialog.showModal();
})();
