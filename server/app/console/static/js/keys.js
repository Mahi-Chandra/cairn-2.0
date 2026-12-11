(function () {
  var createModal = document.getElementById('create-key-modal');
  var openBtn = document.getElementById('open-create-key');
  var cancelBtn = document.getElementById('cancel-create-key');
  var closeBtn = document.getElementById('close-create-key');
  var doneBtn = document.getElementById('done-create-key');
  var copyBtn = document.getElementById('copy-raw-key');
  var step1 = document.getElementById('create-step-1');
  var step2 = document.getElementById('create-step-2');

  function clearAndCloseCreateModal() {
    var revealed = document.getElementById('revealed-raw-key');
    if (revealed) {
      revealed.textContent = '';
    }
    if (step2) {
      step2.remove();
      step2 = null;
    }
    if (step1) {
      step1.classList.remove('hidden');
    }
    if (createModal && window.CairnUI && window.CairnUI.closeDialog) {
      window.CairnUI.closeDialog(createModal);
    } else if (createModal) {
      createModal.classList.add('hidden');
    }
  }

  if (openBtn && createModal) {
    openBtn.addEventListener('click', function () {
      if (step2) {
        step2.remove();
        step2 = null;
      }
      if (step1) step1.classList.remove('hidden');
      if (window.CairnUI && window.CairnUI.openDialog) {
        window.CairnUI.openDialog(createModal, openBtn);
      } else {
        createModal.classList.remove('hidden');
      }
      var nameInput = document.getElementById('create-key-name');
      if (nameInput) nameInput.focus();
    });
  }

  if (cancelBtn) cancelBtn.addEventListener('click', clearAndCloseCreateModal);
  if (closeBtn) closeBtn.addEventListener('click', clearAndCloseCreateModal);
  if (doneBtn) doneBtn.addEventListener('click', clearAndCloseCreateModal);

  if (createModal && createModal.getAttribute('data-open-on-load') === 'true') {
    if (window.CairnUI && window.CairnUI.openDialog) {
      window.CairnUI.openDialog(createModal, openBtn || doneBtn);
    }
  }

  if (copyBtn) {
    copyBtn.addEventListener('click', function () {
      var revealed = document.getElementById('revealed-raw-key');
      if (!revealed || !revealed.textContent) return;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(revealed.textContent).then(function () {
          copyBtn.textContent = 'Copied';
          window.setTimeout(function () {
            copyBtn.textContent = 'Copy';
          }, 2000);
        });
      }
    });
  }

  function markRowRevoked(row) {
    if (!row) return;
    row.classList.add('opacity-60');
    var statusCell = row.querySelector('[data-key-status-cell]');
    if (statusCell) {
      while (statusCell.firstChild) {
        statusCell.removeChild(statusCell.firstChild);
      }
      var badge = document.createElement('span');
      badge.className = 'inline-flex items-center gap-xs px-sm py-xs rounded-md bg-light-status-replaced dark:bg-dark-status-replaced text-light-on-status-replaced dark:text-dark-on-status-replaced font-label text-label-sm';
      badge.textContent = 'Revoked';
      statusCell.appendChild(badge);
    }
    var revokeForm = row.querySelector('form[data-async-revoke]');
    if (revokeForm) {
      revokeForm.remove();
    }
  }

  document.querySelectorAll('form[data-async-revoke]').forEach(function (form) {
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      var row = form.closest('tr[data-key-row]');
      var errorEl = row ? row.querySelector('[data-key-error]') : null;
      var submitBtn = form.querySelector('button[type="submit"]');

      function runRevoke() {
        if (errorEl) errorEl.classList.add('hidden');
        if (submitBtn) submitBtn.disabled = true;
        window.fetch(form.action, {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Accept': 'application/json' },
          body: new FormData(form)
        })
          .then(function (resp) {
            if (!resp.ok) throw new Error('HTTP ' + resp.status);
            return resp.json();
          })
          .then(function () {
            markRowRevoked(row);
          })
          .catch(function () {
            if (submitBtn) submitBtn.disabled = false;
            if (errorEl && window.CairnUI && window.CairnUI.showInlineError) {
              window.CairnUI.showInlineError(errorEl, 'Could not revoke key.', runRevoke);
            }
          });
      }

      if (window.CairnUI && window.CairnUI.confirmAction) {
        window.CairnUI.confirmAction({
          title: 'Revoke API key',
          message: 'Revoke this key? Apps using it will stop connecting.',
          actionLabel: 'Revoke',
          opener: submitBtn,
          onConfirm: runRevoke
        });
      } else {
        runRevoke();
      }
    });
  });
})();
