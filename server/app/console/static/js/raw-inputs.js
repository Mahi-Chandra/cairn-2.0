(function () {
  function bindRawInputs() {
    var tableButtons = document.querySelectorAll('button[data-action="toggle-raw-text"]');
    if (!tableButtons.length) return;

    function fetchAndShow(btn, cell) {
      var rawId = btn.getAttribute('data-raw-id');
      var maskEl = cell.querySelector('[data-raw-mask]');
      var textEl = cell.querySelector('[data-raw-text]');
      var errorEl = cell.querySelector('[data-raw-error]');
      if (!rawId || !textEl || !maskEl) return;

      if (errorEl) errorEl.classList.add('hidden');
      btn.disabled = true;
      btn.textContent = 'Loading...';

      window.fetch('/raw-inputs/' + encodeURIComponent(rawId) + '/text', {
        method: 'GET',
        credentials: 'same-origin',
        headers: { 'Accept': 'application/json' }
      })
        .then(function (resp) {
          if (!resp.ok) {
            throw new Error('HTTP ' + resp.status);
          }
          return resp.json();
        })
        .then(function (data) {
          btn.disabled = false;
          textEl.textContent = data && typeof data.text === 'string' ? data.text : '';
          textEl.classList.remove('hidden');
          maskEl.classList.add('hidden');
          btn.textContent = 'Hide';
          btn.setAttribute('aria-expanded', 'true');
        })
        .catch(function () {
          btn.disabled = false;
          btn.textContent = 'Show';
          btn.setAttribute('aria-expanded', 'false');
          if (errorEl && window.CairnUI && window.CairnUI.showInlineError) {
            window.CairnUI.showInlineError(errorEl, 'Failed to load message text.', function () {
              fetchAndShow(btn, cell);
            });
          }
        });
    }

    tableButtons.forEach(function (btn) {
      btn.addEventListener('click', function () {
        var cell = btn.closest('[data-raw-cell]');
        if (!cell) return;
        var maskEl = cell.querySelector('[data-raw-mask]');
        var textEl = cell.querySelector('[data-raw-text]');
        var errorEl = cell.querySelector('[data-raw-error]');
        var expanded = btn.getAttribute('aria-expanded') === 'true';

        if (expanded) {
          if (textEl) {
            textEl.textContent = '';
            textEl.classList.add('hidden');
          }
          if (maskEl) maskEl.classList.remove('hidden');
          if (errorEl) errorEl.classList.add('hidden');
          btn.textContent = 'Show';
          btn.setAttribute('aria-expanded', 'false');
          return;
        }

        fetchAndShow(btn, cell);
      });
    });
  }

  bindRawInputs();
})();
