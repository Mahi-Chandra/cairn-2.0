(function () {
  var container = document.getElementById('review-sections-container');
  var emptyState = document.getElementById('review-empty-state');
  var selectionBar = document.getElementById('bulk-selection-bar');
  var selectedCountEl = document.getElementById('bulk-selected-count');
  var progressEl = document.getElementById('bulk-progress-text');
  var bulkErrorEl = document.getElementById('bulk-error-box');
  var bulkApproveBtn = document.getElementById('bulk-approve-btn');
  var bulkRejectBtn = document.getElementById('bulk-reject-btn');
  var headerBadge = document.getElementById('review-pending-badge');
  var sidebarBadge = document.getElementById('sidebar-pending-count');

  if (!container) return;
  var csrfToken = container.getAttribute('data-csrf-token') || '';

  function updatePendingCounts(nextCount) {
    if (typeof nextCount !== 'number') return;
    var val = String(nextCount);
    if (headerBadge) headerBadge.textContent = val;
    if (sidebarBadge) sidebarBadge.textContent = val;
  }

  function removeCard(card) {
    var section = card.closest('[data-review-section]');
    card.remove();
    if (section && section.querySelectorAll('[data-review-card]').length === 0) {
      section.remove();
    }
    if (container.querySelectorAll('[data-review-card]').length === 0 && emptyState) {
      emptyState.classList.remove('hidden');
    }
    syncSelectionBar();
  }

  function getSelectedCards() {
    var checked = container.querySelectorAll('input[data-review-checkbox]:checked');
    var cards = [];
    checked.forEach(function (box) {
      var card = box.closest('[data-review-card]');
      if (card) cards.push(card);
    });
    return cards;
  }

  function syncSelectionBar() {
    var selected = getSelectedCards();
    if (selectedCountEl) {
      selectedCountEl.textContent = selected.length + ' selected';
    }
    if (selectionBar) {
      selectionBar.classList.toggle('hidden', selected.length === 0);
    }
  }

  function postAction(memoryId, action) {
    var formData = new FormData();
    formData.append('csrf_token', csrfToken);
    return window.fetch('/review/' + encodeURIComponent(memoryId) + '/' + action, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Accept': 'application/json' },
      body: formData
    }).then(function (resp) {
      if (!resp.ok) {
        return resp.json().catch(function () {
          return {};
        }).then(function (body) {
          throw new Error((body && (body.detail || body.error)) || ('HTTP ' + resp.status));
        });
      }
      return resp.json();
    });
  }

  container.addEventListener('change', function (event) {
    if (event.target && event.target.matches('input[data-review-checkbox]')) {
      syncSelectionBar();
    }
  });

  container.addEventListener('submit', function (event) {
    var form = event.target;
    if (!(form instanceof HTMLFormElement)) return;
    var action = form.getAttribute('data-review-action');
    if (action !== 'approve' && action !== 'reject') return;

    event.preventDefault();
    var card = form.closest('[data-review-card]');
    if (!card) return;
    var memoryId = card.getAttribute('data-memory-id');
    var errorEl = card.querySelector('[data-card-error]');
    var buttons = card.querySelectorAll('button[type="submit"]');

    function runOne() {
      if (errorEl) errorEl.classList.add('hidden');
      buttons.forEach(function (b) { b.disabled = true; });
      postAction(memoryId, action)
        .then(function (data) {
          if (data && typeof data.pending_count === 'number') {
            updatePendingCounts(data.pending_count);
          }
          removeCard(card);
        })
        .catch(function (err) {
          buttons.forEach(function (b) { b.disabled = false; });
          if (errorEl && window.CairnUI && window.CairnUI.showInlineError) {
            window.CairnUI.showInlineError(errorEl, 'Action failed: ' + err.message, runOne);
          }
        });
    }

    runOne();
  });

  function runBulk(action) {
    var selected = getSelectedCards();
    if (!selected.length) return;

    if (bulkErrorEl) bulkErrorEl.classList.add('hidden');
    if (bulkApproveBtn) bulkApproveBtn.disabled = true;
    if (bulkRejectBtn) bulkRejectBtn.disabled = true;

    var skippedSensitive = [];
    var queue = [];
    selected.forEach(function (card) {
      var isSensitive = card.getAttribute('data-sensitive') === 'true';
      if (action === 'approve' && isSensitive) {
        skippedSensitive.push(card.getAttribute('data-fact') || card.getAttribute('data-memory-id'));
      } else {
        queue.push(card);
      }
    });

    var done = 0;
    var failed = [];

    function next() {
      if (progressEl) {
        progressEl.textContent = queue.length > 0
          ? ('Processing ' + done + ' of ' + queue.length + '...')
          : '';
      }
      if (done >= queue.length) {
        if (bulkApproveBtn) bulkApproveBtn.disabled = false;
        if (bulkRejectBtn) bulkRejectBtn.disabled = false;

        var notes = [];
        if (skippedSensitive.length > 0) {
          notes.push(
            'Skipped ' + skippedSensitive.length + ' sensitive item(s) (sensitive memories cannot be approved in bulk).'
          );
        }
        if (failed.length > 0) {
          notes.push('Failed (' + failed.length + '): ' + failed.join('; '));
          if (bulkErrorEl) {
            bulkErrorEl.textContent = notes.join(' ');
            bulkErrorEl.classList.remove('hidden');
          }
        } else if (progressEl) {
          progressEl.textContent = notes.join(' ');
        }
        syncSelectionBar();
        return;
      }

      var card = queue[done];
      done += 1;
      var memoryId = card.getAttribute('data-memory-id');
      postAction(memoryId, action)
        .then(function (data) {
          if (data && typeof data.pending_count === 'number') {
            updatePendingCounts(data.pending_count);
          }
          removeCard(card);
        })
        .catch(function (err) {
          var label = card.getAttribute('data-fact') || memoryId;
          failed.push(label + ' (' + err.message + ')');
        })
        .then(next);
    }

    next();
  }

  if (bulkApproveBtn) {
    bulkApproveBtn.addEventListener('click', function () { runBulk('approve'); });
  }
  if (bulkRejectBtn) {
    bulkRejectBtn.addEventListener('click', function () { runBulk('reject'); });
  }

  syncSelectionBar();
})();
