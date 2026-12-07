(() => {
  const dialog = document.getElementById('confirm-dialog');
  const titleEl = document.getElementById('confirm-title');
  const messageEl = document.getElementById('confirm-message');
  const cancelBtn = document.getElementById('confirm-no');
  const acceptBtn = document.getElementById('confirm-yes');

  if (!dialog || !titleEl || !messageEl || !cancelBtn || !acceptBtn) {
    return;
  }

  let pendingForm = null;

  document.addEventListener('submit', (event) => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement)) {
      return;
    }
    const promptText = form.dataset.confirm;
    if (!promptText) {
      return;
    }
    if (form.dataset.confirmed === 'true') {
      delete form.dataset.confirmed;
      return;
    }
    event.preventDefault();
    pendingForm = form;
    titleEl.textContent = form.dataset.confirmTitle || 'Confirm action';
    messageEl.textContent = promptText;
    if (typeof dialog.showModal === 'function') {
      dialog.showModal();
    } else if (window.confirm(promptText)) {
      form.dataset.confirmed = 'true';
      form.submit();
    }
  });

  cancelBtn.addEventListener('click', () => {
    pendingForm = null;
    dialog.close();
  });

  acceptBtn.addEventListener('click', () => {
    const form = pendingForm;
    pendingForm = null;
    dialog.close();
    if (form) {
      form.dataset.confirmed = 'true';
      form.requestSubmit ? form.requestSubmit() : form.submit();
    }
  });

  dialog.addEventListener('cancel', () => {
    pendingForm = null;
  });

  dialog.addEventListener('click', (event) => {
    if (event.target === dialog) {
      pendingForm = null;
      dialog.close();
    }
  });
})();
