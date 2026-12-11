(function () {
  var modeButtons = document.querySelectorAll('button[data-theme-mode]');
  var accentCards = document.querySelectorAll('[data-accent-card]');
  var saveButtons = document.querySelectorAll('button[data-save-accent]');
  var selectedLabel = document.getElementById('selected-accent-text') || document.getElementById('selected-accent-label');

  var activeModeClasses = [
    'bg-light-surface',
    'dark:bg-dark-surface',
    'text-light-on-surface',
    'dark:text-dark-on-surface',
    'border-light-border',
    'dark:border-dark-border'
  ];
  var idleModeClasses = [
    'border-transparent',
    'text-light-secondary',
    'dark:text-dark-secondary'
  ];

  var activeSaveClasses = [
    'bg-light-primary',
    'dark:bg-dark-primary',
    'text-light-on-primary',
    'dark:text-dark-on-primary',
    'border-transparent'
  ];
  var idleSaveClasses = [
    'bg-light-surface-subtle',
    'dark:bg-dark-surface-subtle',
    'text-light-on-surface',
    'dark:text-dark-on-surface',
    'border-light-border',
    'dark:border-dark-border'
  ];

  function getStoredMode() {
    try {
      var v = window.localStorage.getItem('cairn_theme');
      if (v === 'light' || v === 'dark' || v === 'system') return v;
    } catch (e) {
      /* ignore */
    }
    return document.documentElement.classList.contains('dark') ? 'dark' : 'light';
  }

  function getStoredAccent() {
    var current = document.documentElement.getAttribute('data-accent');
    if (current && window.CairnUI && window.CairnUI.ACCENTS[current]) {
      return current;
    }
    return 'sage-mist';
  }

  function syncModeButtons(mode) {
    modeButtons.forEach(function (btn) {
      var isSelected = btn.getAttribute('data-theme-mode') === mode;
      btn.setAttribute('aria-checked', String(isSelected));
      activeModeClasses.forEach(function (cls) { btn.classList.toggle(cls, isSelected); });
      idleModeClasses.forEach(function (cls) { btn.classList.toggle(cls, !isSelected); });
    });
  }

  function syncAccentCards(accent) {
    var labels = (window.CairnUI && window.CairnUI.ACCENTS) || {};
    if (selectedLabel) {
      selectedLabel.textContent = 'Selected: ' + (labels[accent] || 'Sage Mist');
    }
    accentCards.forEach(function (card) {
      var isSelected = card.getAttribute('data-accent-card') === accent;
      card.setAttribute('data-selected', String(isSelected));
      var btn = card.querySelector('button[data-save-accent]');
      if (btn) {
        btn.textContent = isSelected ? 'Saved' : 'Save';
        btn.setAttribute('aria-pressed', String(isSelected));
        activeSaveClasses.forEach(function (cls) { btn.classList.toggle(cls, isSelected); });
        idleSaveClasses.forEach(function (cls) { btn.classList.toggle(cls, !isSelected); });
      }
    });
  }

  modeButtons.forEach(function (btn) {
    btn.addEventListener('click', function () {
      var mode = btn.getAttribute('data-theme-mode');
      if (window.CairnUI && window.CairnUI.applyThemeMode) {
        window.CairnUI.applyThemeMode(mode);
      }
    });
  });

  accentCards.forEach(function (card) {
    card.addEventListener('click', function () {
      var accent = card.getAttribute('data-accent-card');
      if (window.CairnUI && window.CairnUI.applyAccent) {
        window.CairnUI.applyAccent(accent);
      }
    });
  });

  saveButtons.forEach(function (btn) {
    btn.addEventListener('click', function (event) {
      event.stopPropagation();
      var accent = btn.getAttribute('data-save-accent');
      if (window.CairnUI && window.CairnUI.applyAccent) {
        window.CairnUI.applyAccent(accent);
      }
    });
  });

  window.addEventListener('cairn:themechange', function (event) {
    var mode = event && event.detail ? event.detail.mode : getStoredMode();
    syncModeButtons(mode);
  });

  window.addEventListener('cairn:accentchange', function (event) {
    var accent = event && event.detail ? event.detail.accent : getStoredAccent();
    syncAccentCards(accent);
  });

  syncModeButtons(getStoredMode());
  syncAccentCards(getStoredAccent());
})();
