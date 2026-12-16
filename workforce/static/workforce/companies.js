(() => {
  const script = document.querySelector('script[data-company]');
  if (!script) return;
  const company = script.dataset.company;
  function mark(form) {
    if (form.getAttribute('method')?.toLowerCase() !== 'post') return;
    let input = form.querySelector('input[name="_company"]');
    if (!input) {
      input = document.createElement('input');
      input.type = 'hidden';
      input.name = '_company';
      form.append(input);
    }
    input.value = company;
  }
  document.querySelectorAll('form').forEach(mark);
  document.addEventListener('submit', event => mark(event.target), true);
  const fetch = window.fetch.bind(window);
  window.fetch = (input, options = {}) => {
    const request = input instanceof Request ? input : null;
    const url = new URL(request ? request.url : input, location.href);
    const method = (options.method || request?.method || 'GET').toUpperCase();
    if (url.origin === location.origin && !['GET', 'HEAD', 'OPTIONS'].includes(method)) {
      const headers = new Headers(options.headers || request?.headers);
      headers.set('X-Company-ID', company);
      options = {...options, headers};
    }
    return fetch(input, options);
  };
})();
