(function () {
  var groupsRoot = document.getElementById('timeline-groups');
  var filterForm = document.getElementById('timeline-filter-form');
  var statusSelect = document.getElementById('timeline-status-select');
  var sourceSelect = document.getElementById('timeline-source-select');
  var presetSelect = document.getElementById('timeline-preset-select');
  var customDatesBox = document.getElementById('timeline-custom-dates');
  var copyLinkBtn = document.getElementById('copy-timeline-link');

  var drawer = document.getElementById('detail-drawer');
  var closeDrawerBtn = document.getElementById('close-drawer');
  var drawerFactEl = document.getElementById('drawer-fact');
  var drawerKindEl = document.getElementById('drawer-kind');
  var drawerStatusEl = document.getElementById('drawer-status');
  var drawerCapturedEl = document.getElementById('drawer-captured');
  var drawerTimingRow = document.getElementById('drawer-timing-row');
  var drawerTimingEl = document.getElementById('drawer-timing');
  var drawerAttrEl = document.getElementById('drawer-attribute');
  var drawerSourceEl = document.getElementById('drawer-source');
  var drawerConvRow = document.getElementById('drawer-conversation-row');
  var drawerOpenConv = document.getElementById('drawer-open-conv');
  var drawerEvidenceSec = document.getElementById('drawer-evidence-section');
  var drawerEvidenceEl = document.getElementById('drawer-evidence');
  var drawerHistoryEl = document.getElementById('drawer-history');
  var drawerEditBtn = document.getElementById('drawer-edit-btn');
  var drawerForgetBtn = document.getElementById('drawer-forget-btn');
  var drawerErrorEl = document.getElementById('drawer-error');

  // Tree chevron expand/collapse
  document.querySelectorAll('[data-tree-toggle]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var group = btn.closest('[data-tree-group]');
      if (!group) return;
      var children = group.querySelector('[data-tree-children]');
      if (!children) return;
      var expanded = btn.getAttribute('aria-expanded') === 'true';
      var nextExpanded = !expanded;
      btn.setAttribute('aria-expanded', String(nextExpanded));
      children.classList.toggle('hidden', !nextExpanded);
      var openIcon = btn.querySelector('[data-chevron-open]');
      var closedIcon = btn.querySelector('[data-chevron-closed]');
      if (openIcon) openIcon.classList.toggle('hidden', !nextExpanded);
      if (closedIcon) closedIcon.classList.toggle('hidden', nextExpanded);
    });
  });

  // Auto-submit status/source selects; toggle Custom date inputs for preset
  if (filterForm && statusSelect) {
    statusSelect.addEventListener('change', function () {
      filterForm.submit();
    });
  }
  if (filterForm && sourceSelect) {
    sourceSelect.addEventListener('change', function () {
      filterForm.submit();
    });
  }
  if (filterForm && presetSelect) {
    presetSelect.addEventListener('change', function () {
      var isCustom = presetSelect.value === 'custom';
      if (customDatesBox) {
        customDatesBox.classList.toggle('hidden', !isCustom);
      }
      if (!isCustom) {
        filterForm.submit();
      }
    });
  }

  // Copy filtered URL
  if (copyLinkBtn) {
    copyLinkBtn.addEventListener('click', function () {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(window.location.href).then(function () {
          copyLinkBtn.textContent = 'Copied!';
          window.setTimeout(function () {
            copyLinkBtn.textContent = 'Copy link';
          }, 2000);
        });
      }
    });
  }

  if (!drawer) return;

  var activeRow = null;
  var activeDetail = null;
  var csrfToken = groupsRoot ? (groupsRoot.getAttribute('data-csrf-token') || '') : '';

  function setStatusPillStyle(el, status) {
    el.className = 'inline-flex items-center px-sm py-xs rounded-md font-label text-label-sm whitespace-nowrap ';
    if (status === 'active') {
      el.className += 'bg-light-status-active dark:bg-dark-status-active text-light-on-status-active dark:text-dark-on-status-active';
    } else if (status === 'quarantined') {
      el.className += 'bg-light-status-review dark:bg-dark-status-review text-light-on-status-review dark:text-dark-on-status-review';
    } else if (status === 'superseded') {
      el.className += 'bg-light-status-replaced dark:bg-dark-status-replaced text-light-on-status-replaced dark:text-dark-on-status-replaced';
    } else {
      el.className += 'bg-light-status-rejected dark:bg-dark-status-rejected text-light-on-status-rejected dark:text-dark-on-status-rejected';
    }
  }

  function closeDrawer(restoreFocus) {
    if (drawer.classList.contains('hidden')) return;
    drawer.classList.add('hidden');
    if (activeRow) {
      activeRow.classList.remove('bg-light-primary-tint', 'dark:bg-dark-primary-tint');
    }
    var returnTarget = activeRow;
    activeRow = null;
    activeDetail = null;
    if (restoreFocus && returnTarget && typeof returnTarget.focus === 'function') {
      returnTarget.focus();
    }
  }

  function openRowDetail(rowEl, moveFocus) {
    var rawJson = rowEl.getAttribute('data-detail');
    if (!rawJson) return;
    var detail;
    try {
      detail = JSON.parse(rawJson);
    } catch (e) {
      return;
    }

    if (activeRow) {
      activeRow.classList.remove('bg-light-primary-tint', 'dark:bg-dark-primary-tint');
    }
    activeRow = rowEl;
    activeDetail = detail;
    activeRow.classList.add('bg-light-primary-tint', 'dark:bg-dark-primary-tint');

    if (drawerErrorEl) drawerErrorEl.classList.add('hidden');
    if (drawerFactEl) drawerFactEl.textContent = detail.fact || '';
    if (drawerKindEl) drawerKindEl.textContent = detail.kind_label || '';
    if (drawerStatusEl) {
      drawerStatusEl.textContent = detail.status_label || '';
      setStatusPillStyle(drawerStatusEl, detail.status);
    }
    if (drawerCapturedEl) drawerCapturedEl.textContent = detail.captured || '';

    if (drawerTimingRow && drawerTimingEl) {
      if (detail.stated_timing) {
        drawerTimingEl.textContent = detail.stated_timing;
        drawerTimingRow.classList.remove('hidden');
      } else {
        drawerTimingEl.textContent = '';
        drawerTimingRow.classList.add('hidden');
      }
    }

    if (drawerAttrEl) drawerAttrEl.textContent = detail.attribute || '';
    if (drawerSourceEl) drawerSourceEl.textContent = detail.source_label || '';

    if (drawerConvRow && drawerOpenConv) {
      if (detail.conversation_id) {
        drawerOpenConv.href = '/timeline?conversation_id=' + encodeURIComponent(detail.conversation_id);
        drawerConvRow.classList.remove('hidden');
      } else {
        drawerConvRow.classList.add('hidden');
      }
    }

    if (drawerEvidenceSec && drawerEvidenceEl) {
      if (detail.evidence) {
        drawerEvidenceEl.textContent = detail.evidence;
        drawerEvidenceSec.classList.remove('hidden');
      } else {
        drawerEvidenceEl.textContent = '';
        drawerEvidenceSec.classList.add('hidden');
      }
    }

    if (drawerHistoryEl) {
      while (drawerHistoryEl.firstChild) {
        drawerHistoryEl.removeChild(drawerHistoryEl.firstChild);
      }
      var lines = Array.isArray(detail.history) ? detail.history : [];
      lines.forEach(function (line) {
        var li = document.createElement('li');
        li.className = 'flex items-start gap-sm';
        var dot = document.createElement('span');
        dot.className = 'w-1.5 h-1.5 rounded-full bg-light-border dark:bg-dark-border mt-2 shrink-0';
        dot.setAttribute('aria-hidden', 'true');
        var txt = document.createElement('span');
        txt.textContent = line;
        li.appendChild(dot);
        li.appendChild(txt);
        drawerHistoryEl.appendChild(li);
      });
    }

    drawer.classList.remove('hidden');
    if (moveFocus && closeDrawerBtn) {
      closeDrawerBtn.focus();
    }
  }

  if (groupsRoot) {
    groupsRoot.addEventListener('click', function (event) {
      var row = event.target.closest('button[data-timeline-row]');
      if (!row) return;
      openRowDetail(row, true);
    });

    var preselectedId = groupsRoot.getAttribute('data-selected-id');
    if (preselectedId) {
      var initialRow = groupsRoot.querySelector('button[data-timeline-row][data-memory-id="' + preselectedId + '"]');
      if (initialRow) {
        openRowDetail(initialRow, false);
      }
    }
  }

  if (closeDrawerBtn) {
    closeDrawerBtn.addEventListener('click', function () {
      closeDrawer(true);
    });
  }

  document.addEventListener('keydown', function (event) {
    if (event.key === 'Escape' && !drawer.classList.contains('hidden')) {
      var confirmModal = document.getElementById('confirm-dialog');
      if (confirmModal && !confirmModal.classList.contains('hidden')) return;
      event.preventDefault();
      closeDrawer(true);
    }
  });

  if (drawerEditBtn) {
    drawerEditBtn.addEventListener('click', function () {
      if (!activeDetail) return;
      if (window.CairnUI && window.CairnUI.openEditModal) {
        window.CairnUI.openEditModal(
          {
            fact: activeDetail.fact || '',
            kind: activeDetail.kind || 'fact',
            attribute: activeDetail.attribute || 'other',
            preview: ''
          },
          drawerEditBtn
        );
      }
    });
  }

  if (drawerForgetBtn) {
    drawerForgetBtn.addEventListener('click', function () {
      if (!activeDetail || !activeDetail.id) return;
      var targetId = activeDetail.id;
      var targetRow = activeRow;

      function doForget() {
        if (drawerErrorEl) drawerErrorEl.classList.add('hidden');
        var formData = new FormData();
        formData.append('csrf_token', csrfToken);
        formData.append('next_path', '/timeline');
        window.fetch('/memories/' + encodeURIComponent(targetId) + '/forget', {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Accept': 'application/json' },
          body: formData
        })
          .then(function (resp) {
            if (!resp.ok) throw new Error('HTTP ' + resp.status);
            return resp.json();
          })
          .then(function () {
            closeDrawer(false);
            if (targetRow) {
              var dayGroup = targetRow.closest('[data-day-group]');
              targetRow.remove();
              if (dayGroup && dayGroup.querySelectorAll('button[data-timeline-row]').length === 0) {
                dayGroup.remove();
              }
            }
          })
          .catch(function () {
            if (drawerErrorEl && window.CairnUI && window.CairnUI.showInlineError) {
              window.CairnUI.showInlineError(drawerErrorEl, 'Could not forget memory.', doForget);
            }
          });
      }

      if (window.CairnUI && window.CairnUI.confirmAction) {
        window.CairnUI.confirmAction({
          title: 'Forget memory',
          message: 'Forget this memory? It will be removed from search and future answers.',
          actionLabel: 'Forget',
          opener: drawerForgetBtn,
          onConfirm: doForget
        });
      } else {
        doForget();
      }
    });
  }
})();
