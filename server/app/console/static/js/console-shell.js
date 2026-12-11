(function () {
  var ACCENTS = {
    'sage-mist': 'Sage Mist',
    'soft-lavender': 'Soft Lavender',
    'dusty-rose': 'Dusty Rose',
    'periwinkle-sky': 'Periwinkle Sky',
    'warm-apricot': 'Warm Apricot',
    'moss-meadow': 'Moss Meadow'
  };

  function getFocusable(root) {
    if (!root) return [];
    var selector = 'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';
    return Array.prototype.slice.call(root.querySelectorAll(selector)).filter(function (el) {
      return !el.closest('.hidden') && el.offsetParent !== null;
    });
  }

  function applyThemeMode(mode) {
    var resolvedMode = (mode === 'dark' || mode === 'system') ? mode : 'light';
    try {
      window.localStorage.setItem('cairn_theme', resolvedMode);
    } catch (e) {
      /* ignore storage errors */
    }
    var useDark = resolvedMode === 'dark' || (
      resolvedMode === 'system' &&
      window.matchMedia &&
      window.matchMedia('(prefers-color-scheme: dark)').matches
    );
    document.documentElement.classList.toggle('dark', useDark);
    syncThemeIcon(useDark);
    window.dispatchEvent(new CustomEvent('cairn:themechange', {
      detail: { mode: resolvedMode, isDark: useDark }
    }));
  }

  function syncThemeIcon(isDark) {
    var toggle = document.getElementById('theme-toggle');
    if (!toggle) return;
    var lightIcon = toggle.querySelector('[data-theme-icon="light"]');
    var darkIcon = toggle.querySelector('[data-theme-icon="dark"]');
    if (lightIcon) lightIcon.classList.toggle('hidden', !isDark);
    if (darkIcon) darkIcon.classList.toggle('hidden', isDark);
    toggle.setAttribute('aria-label', isDark ? 'Switch to light theme' : 'Switch to dark theme');
  }

  function applyAccent(accent) {
    var key = ACCENTS[accent] ? accent : 'sage-mist';
    try {
      window.localStorage.setItem('cairn_accent', key);
    } catch (e) {
      /* ignore storage errors */
    }
    document.documentElement.setAttribute('data-accent', key);
    window.dispatchEvent(new CustomEvent('cairn:accentchange', {
      detail: { accent: key, label: ACCENTS[key] }
    }));
  }

  var activeDialog = null;
  var activeOpener = null;

  function closeDialog(modalEl) {
    var target = modalEl || activeDialog;
    if (!target) return;
    target.classList.add('hidden');
    if (activeOpener && typeof activeOpener.focus === 'function') {
      activeOpener.focus();
    }
    activeDialog = null;
    activeOpener = null;
  }

  function openDialog(modalEl, openerEl) {
    if (!modalEl) return;
    activeOpener = openerEl || document.activeElement;
    activeDialog = modalEl;
    modalEl.classList.remove('hidden');
    var focusable = getFocusable(modalEl);
    if (focusable.length > 0) {
      focusable[0].focus();
    } else {
      modalEl.setAttribute('tabindex', '-1');
      modalEl.focus();
    }
  }

  function bindDialogFocusTrap() {
    document.addEventListener('keydown', function (event) {
      if (!activeDialog || activeDialog.classList.contains('hidden')) return;
      if (event.key === 'Escape') {
        event.preventDefault();
        closeDialog(activeDialog);
        return;
      }
      if (event.key === 'Tab') {
        var focusable = getFocusable(activeDialog);
        if (focusable.length === 0) return;
        var first = focusable[0];
        var last = focusable[focusable.length - 1];
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      }
    });

    document.addEventListener('click', function (event) {
      if (!activeDialog || activeDialog.classList.contains('hidden')) return;
      if (event.target === activeDialog) {
        closeDialog(activeDialog);
      }
    });
  }

  function showInlineError(container, message, retryFn) {
    if (!container) return;
    while (container.firstChild) {
      container.removeChild(container.firstChild);
    }
    container.classList.remove('hidden');
    var msgSpan = document.createElement('span');
    msgSpan.textContent = message;
    container.appendChild(msgSpan);
    if (typeof retryFn === 'function') {
      var retryBtn = document.createElement('button');
      retryBtn.type = 'button';
      retryBtn.className = 'ml-sm underline font-label text-label-sm hover:opacity-80';
      retryBtn.textContent = 'Retry';
      retryBtn.addEventListener('click', function () {
        container.classList.add('hidden');
        retryFn();
      });
      container.appendChild(retryBtn);
    }
  }

  function initHeaderClock() {
    var el = document.getElementById('live-datetime-text');
    if (!el) return;
    function update() {
      var now = new Date();
      var datePart = now.toLocaleDateString('en-US', {
        weekday: 'short',
        month: 'short',
        day: 'numeric'
      });
      var timePart = now.toLocaleTimeString('en-US', {
        hour: 'numeric',
        minute: '2-digit'
      });
      el.textContent = datePart + ' \u00b7 ' + timePart;
    }
    update();
    window.setInterval(update, 15000);
  }

  function initThemeToggle() {
    var toggle = document.getElementById('theme-toggle');
    if (!toggle) return;
    syncThemeIcon(document.documentElement.classList.contains('dark'));
    toggle.addEventListener('click', function () {
      var nextMode = document.documentElement.classList.contains('dark') ? 'light' : 'dark';
      applyThemeMode(nextMode);
    });
    if (window.matchMedia) {
      var mq = window.matchMedia('(prefers-color-scheme: dark)');
      mq.addEventListener('change', function () {
        try {
          if (window.localStorage.getItem('cairn_theme') === 'system') {
            applyThemeMode('system');
          }
        } catch (e) {
          /* ignore */
        }
      });
    }
  }

  function initAvatarMenu() {
    var btn = document.getElementById('avatar-btn');
    var menu = document.getElementById('avatar-menu');
    if (!btn || !menu) return;

    function closeMenu(returnFocus) {
      if (menu.classList.contains('hidden')) return;
      menu.classList.add('hidden');
      btn.setAttribute('aria-expanded', 'false');
      if (returnFocus) btn.focus();
    }

    btn.addEventListener('click', function (event) {
      event.stopPropagation();
      var isHidden = menu.classList.toggle('hidden');
      btn.setAttribute('aria-expanded', String(!isHidden));
      if (!isHidden) {
        var firstItem = getFocusable(menu)[0];
        if (firstItem) firstItem.focus();
      }
    });

    document.addEventListener('click', function (event) {
      if (!menu.contains(event.target) && event.target !== btn) {
        closeMenu(false);
      }
    });

    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && !menu.classList.contains('hidden')) {
        event.preventDefault();
        closeMenu(true);
      }
    });
  }

  function initSidebarResponsive() {
    var sidebar = document.getElementById('console-sidebar');
    if (!sidebar) return;
    function syncSidebar() {
      if (window.innerWidth < 1024) {
        sidebar.setAttribute('data-collapsed', 'true');
      } else {
        sidebar.removeAttribute('data-collapsed');
      }
    }
    syncSidebar();
    window.addEventListener('resize', syncSidebar);
  }

  function initConfirmForms() {
    var modal = document.getElementById('confirm-dialog');
    var titleEl = document.getElementById('confirm-title');
    var messageEl = document.getElementById('confirm-message');
    var cancelBtn = document.getElementById('confirm-cancel');
    var submitBtn = document.getElementById('confirm-submit');
    if (!modal || !titleEl || !messageEl || !cancelBtn || !submitBtn) return;

    var pendingForm = null;
    var pendingCallback = null;

    document.addEventListener('submit', function (event) {
      var form = event.target;
      if (!(form instanceof HTMLFormElement)) return;
      var message = form.getAttribute('data-confirm');
      if (!message) return;
      if (form.dataset.confirmed === 'true') {
        delete form.dataset.confirmed;
        return;
      }
      event.preventDefault();
      pendingForm = form;
      pendingCallback = null;
      titleEl.textContent = form.getAttribute('data-confirm-title') || 'Confirm action';
      messageEl.textContent = message;
      submitBtn.textContent = form.getAttribute('data-confirm-action') || 'Confirm';
      openDialog(modal, event.submitter || document.activeElement);
    });

    cancelBtn.addEventListener('click', function () {
      pendingForm = null;
      pendingCallback = null;
      closeDialog(modal);
    });

    submitBtn.addEventListener('click', function () {
      var targetForm = pendingForm;
      var cb = pendingCallback;
      pendingForm = null;
      pendingCallback = null;
      closeDialog(modal);
      if (targetForm) {
        targetForm.dataset.confirmed = 'true';
        targetForm.requestSubmit();
      } else if (typeof cb === 'function') {
        cb();
      }
    });

    window.CairnUI.confirmAction = function (opts) {
      pendingForm = null;
      pendingCallback = opts && opts.onConfirm ? opts.onConfirm : null;
      titleEl.textContent = (opts && opts.title) || 'Confirm action';
      messageEl.textContent = (opts && opts.message) || 'Are you sure?';
      submitBtn.textContent = (opts && opts.actionLabel) || 'Confirm';
      openDialog(modal, (opts && opts.opener) || document.activeElement);
    };
  }

  window.CairnUI = {
    ACCENTS: ACCENTS,
    applyThemeMode: applyThemeMode,
    applyAccent: applyAccent,
    openDialog: openDialog,
    closeDialog: closeDialog,
    showInlineError: showInlineError,
    confirmAction: null
  };

  initHeaderClock();
  initThemeToggle();
  initAvatarMenu();
  initSidebarResponsive();
  bindDialogFocusTrap();
  initConfirmForms();
})();
