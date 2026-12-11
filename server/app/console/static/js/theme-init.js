(function () {
  var ACCENTS = {
    'sage-mist': true,
    'soft-lavender': true,
    'dusty-rose': true,
    'periwinkle-sky': true,
    'warm-apricot': true,
    'moss-meadow': true
  };
  var mode = 'light';
  var accent = 'sage-mist';
  try {
    var savedMode = window.localStorage.getItem('cairn_theme');
    if (savedMode === 'light' || savedMode === 'dark' || savedMode === 'system') {
      mode = savedMode;
    }
    var savedAccent = window.localStorage.getItem('cairn_accent');
    if (savedAccent && ACCENTS[savedAccent]) {
      accent = savedAccent;
    }
  } catch (e) {
    /* ignore storage errors */
  }
  var useDark = mode === 'dark' || (
    mode === 'system' &&
    window.matchMedia &&
    window.matchMedia('(prefers-color-scheme: dark)').matches
  );
  if (useDark) {
    document.documentElement.classList.add('dark');
  } else {
    document.documentElement.classList.remove('dark');
  }
  document.documentElement.setAttribute('data-accent', accent);
})();
