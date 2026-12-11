(function () {
  var modal = document.getElementById('edit-memory-modal');
  var closeBtn = document.getElementById('edit-close-btn');
  var cancelBtn = document.getElementById('edit-cancel-btn');
  var factInput = document.getElementById('edit-fact-input');
  var kindSelect = document.getElementById('edit-kind-select');
  var attrInput = document.getElementById('edit-attribute-input');
  var previewBox = document.getElementById('edit-preview-box');
  var previewText = document.getElementById('edit-preview-text');

  if (!modal) return;

  function openEditModal(detail, opener) {
    if (factInput) factInput.value = (detail && detail.fact) || '';
    if (kindSelect) {
      var k = (detail && detail.kind) || 'fact';
      if (k === 'stable' || k === 'recent') k = 'fact';
      kindSelect.value = k;
    }
    if (attrInput) attrInput.value = (detail && detail.attribute) || 'other';

    var preview = (detail && detail.preview) || '';
    if (previewBox && previewText) {
      if (preview) {
        previewText.textContent = preview;
        previewBox.classList.remove('hidden');
      } else {
        previewText.textContent = '';
        previewBox.classList.add('hidden');
      }
    }

    if (window.CairnUI && window.CairnUI.openDialog) {
      window.CairnUI.openDialog(modal, opener || document.activeElement);
    } else {
      modal.classList.remove('hidden');
    }
  }

  function closeEditModal() {
    if (window.CairnUI && window.CairnUI.closeDialog) {
      window.CairnUI.closeDialog(modal);
    } else {
      modal.classList.add('hidden');
    }
  }

  if (closeBtn) closeBtn.addEventListener('click', closeEditModal);
  if (cancelBtn) cancelBtn.addEventListener('click', closeEditModal);

  document.addEventListener('click', function (event) {
    var btn = event.target.closest('button[data-open-edit]');
    if (!btn) return;
    openEditModal(
      {
        fact: btn.getAttribute('data-edit-fact') || '',
        kind: btn.getAttribute('data-edit-kind') || 'fact',
        attribute: btn.getAttribute('data-edit-attribute') || 'other',
        preview: btn.getAttribute('data-edit-preview') || ''
      },
      btn
    );
  });

  if (window.CairnUI) {
    window.CairnUI.openEditModal = openEditModal;
  }
})();
