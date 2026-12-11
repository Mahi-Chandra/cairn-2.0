(function () {
  var canvas = document.getElementById('cosmic-ribbons');
  if (!canvas) return;
  var ctx = canvas.getContext('2d');
  if (!ctx) return;

  function drawRibbon(cfg) {
    var lines = cfg.lines;
    var steps = cfg.steps;
    for (var i = 0; i < lines; i++) {
      var tLine = i / (lines - 1);
      var alpha = cfg.baseAlpha * (0.22 + 0.78 * Math.sin(tLine * Math.PI));
      ctx.beginPath();
      ctx.strokeStyle = 'rgba(' + cfg.color + ', ' + alpha.toFixed(3) + ')';
      ctx.lineWidth = i % 7 === 0 ? 1.2 : 0.68;

      for (var s = 0; s <= steps; s++) {
        var u = s / steps;
        var fold =
          Math.sin(u * Math.PI * cfg.freq1 + cfg.phase + tLine * 1.9) * cfg.amp1 +
          Math.cos(u * Math.PI * cfg.freq2 - cfg.phase * 0.7 + tLine * 2.7) * cfg.amp2;
        var pinch = 0.28 + 0.72 * Math.sin(u * Math.PI * 1.45 + tLine * 1.25);
        var offset = (tLine - 0.5) * cfg.spread * pinch + fold;

        var x;
        var y;
        if (cfg.vertical) {
          y = cfg.baseY + u * cfg.spanY;
          x = cfg.baseX + u * cfg.spanX + offset;
        } else {
          x = cfg.baseX + u * cfg.spanX;
          y = cfg.baseY + u * cfg.spanY + offset;
        }
        if (s === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
      ctx.stroke();
    }
  }

  function draw() {
    var dpr = Math.min(window.devicePixelRatio || 1, 2);
    var w = window.innerWidth;
    var h = window.innerHeight;
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    drawRibbon({
      lines: 88, steps: 110, vertical: true,
      baseX: w * 0.08, baseY: -h * 0.1, spanX: w * 0.07, spanY: h * 1.2,
      spread: w * 0.28, freq1: 2.3, freq2: 3.6, phase: 0.4,
      amp1: w * 0.06, amp2: w * 0.028, color: '234, 236, 232', baseAlpha: 0.48
    });
    drawRibbon({
      lines: 64, steps: 100, vertical: true,
      baseX: w * 0.16, baseY: -h * 0.08, spanX: -w * 0.06, spanY: h * 1.16,
      spread: w * 0.20, freq1: 2.8, freq2: 4.2, phase: 1.9,
      amp1: w * 0.045, amp2: w * 0.022, color: '95, 184, 165', baseAlpha: 0.36
    });
    drawRibbon({
      lines: 72, steps: 100, vertical: false,
      baseX: -w * 0.08, baseY: h * 0.78, spanX: w * 0.65, spanY: h * 0.34,
      spread: h * 0.38, freq1: 2.5, freq2: 3.9, phase: 1.7,
      amp1: h * 0.07, amp2: h * 0.032, color: '95, 184, 165', baseAlpha: 0.38
    });
    drawRibbon({
      lines: 92, steps: 110, vertical: true,
      baseX: w * 0.85, baseY: -h * 0.1, spanX: -w * 0.09, spanY: h * 1.2,
      spread: w * 0.30, freq1: 2.6, freq2: 4.1, phase: 2.4,
      amp1: w * 0.068, amp2: w * 0.032, color: '234, 236, 232', baseAlpha: 0.48
    });
    drawRibbon({
      lines: 60, steps: 100, vertical: false,
      baseX: w * 0.52, baseY: -h * 0.08, spanX: w * 0.58, spanY: h * 0.42,
      spread: h * 0.30, freq1: 2.2, freq2: 3.4, phase: 3.9,
      amp1: h * 0.055, amp2: h * 0.026, color: '167, 153, 209', baseAlpha: 0.34
    });
    drawRibbon({
      lines: 56, steps: 95, vertical: false,
      baseX: w * 0.54, baseY: h * 0.76, spanX: w * 0.56, spanY: -h * 0.24,
      spread: h * 0.28, freq1: 2.4, freq2: 3.7, phase: 5.1,
      amp1: h * 0.055, amp2: h * 0.025, color: '95, 184, 165', baseAlpha: 0.32
    });
    drawRibbon({
      lines: 28, steps: 100, vertical: false,
      baseX: -w * 0.04, baseY: h * 0.43, spanX: w * 1.08, spanY: h * 0.15,
      spread: h * 0.22, freq1: 1.9, freq2: 3.1, phase: 0.9,
      amp1: h * 0.075, amp2: h * 0.035, color: '95, 184, 165', baseAlpha: 0.28
    });

    var stars = [
      [0.36, 0.22], [0.44, 0.16], [0.58, 0.19], [0.64, 0.31],
      [0.33, 0.68], [0.42, 0.81], [0.59, 0.78], [0.68, 0.64],
      [0.24, 0.46], [0.75, 0.43], [0.51, 0.12], [0.49, 0.88],
      [0.39, 0.36], [0.62, 0.54], [0.29, 0.28], [0.71, 0.74]
    ];
    stars.forEach(function (pair, idx) {
      ctx.beginPath();
      ctx.arc(w * pair[0], h * pair[1], idx % 3 === 0 ? 1.8 : 1.15, 0, Math.PI * 2);
      ctx.fillStyle = idx % 2 === 0 ? 'rgba(234, 236, 232, 0.60)' : 'rgba(95, 184, 165, 0.65)';
      ctx.fill();
    });
  }

  draw();
  window.addEventListener('resize', draw);
})();
