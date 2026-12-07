(() => {
  const menuBtn = document.getElementById('menu-toggle');
  const menuPanel = document.getElementById('menu-panel');

  if (menuBtn && menuPanel) {
    const closeMenu = () => {
      menuPanel.hidden = true;
      menuBtn.setAttribute('aria-expanded', 'false');
    };

    menuBtn.addEventListener('click', (event) => {
      event.stopPropagation();
      const willOpen = menuPanel.hidden;
      menuPanel.hidden = !willOpen;
      menuBtn.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
    });

    menuPanel.querySelectorAll('a').forEach((link) => {
      link.addEventListener('click', closeMenu);
    });

    document.addEventListener('click', (event) => {
      if (!menuPanel.hidden && !menuPanel.contains(event.target) && event.target !== menuBtn) {
        closeMenu();
      }
    });

    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && !menuPanel.hidden) {
        closeMenu();
      }
    });
  }

  const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const EXIT = 0.35;

  // Split scatter words into letters. Screen readers still get the whole word.
  document.querySelectorAll('.word').forEach((el) => {
    const text = el.textContent.trim();
    el.textContent = '';
    const sr = document.createElement('span');
    sr.className = 'sr';
    sr.textContent = text;
    el.append(sr);
    [...text].forEach((ch, k) => {
      const span = document.createElement('span');
      span.className = 'ch';
      span.style.setProperty('--k', k);
      span.setAttribute('aria-hidden', 'true');
      span.textContent = ch;
      el.append(span);
    });
  });

  const bgLayers = [...document.querySelectorAll('.bg-layer')];
  const bgOpacity = bgLayers.map((_, i) => (i === 0 ? '1' : '0'));
  const bgZ = bgLayers.map((_, i) => (i === 0 ? '1' : '0'));
  let maxScroll = Math.max(document.documentElement.scrollHeight - window.innerHeight, 1);
  let bgTransitions = [];

  function measureBg() {
    maxScroll = Math.max(document.documentElement.scrollHeight - window.innerHeight, 1);
  }

  function applyBgPair(idx, nextIdx, blend) {
    const n = bgLayers.length;
    const smooth = blend * blend * (3 - 2 * blend);
    for (let i = 0; i < n; i += 1) {
      const nextOp = i === idx ? '1' : i === nextIdx ? smooth.toFixed(3) : '0';
      const nextZ = i === nextIdx ? '2' : i === idx ? '1' : '0';
      if (bgZ[i] !== nextZ) {
        bgZ[i] = nextZ;
        bgLayers[i].style.zIndex = nextZ;
      }
      if (bgOpacity[i] !== nextOp) {
        bgOpacity[i] = nextOp;
        bgLayers[i].style.opacity = nextOp;
      }
    }
  }

  function updateBackground(scrollTop) {
    const n = bgLayers.length;
    if (n < 2) return;

    if (bgTransitions.length === n - 1) {
      for (let k = 0; k < bgTransitions.length; k += 1) {
        const [startY, endY] = bgTransitions[k];
        if (scrollTop <= startY) {
          applyBgPair(k, k + 1, 0);
          return;
        }
        if (scrollTop < endY) {
          applyBgPair(k, k + 1, (scrollTop - startY) / Math.max(endY - startY, 1));
          return;
        }
      }
      applyBgPair(n - 2, n - 1, 1);
      return;
    }

    // Fallback (reduced motion): divide page into equal quarters, no loop.
    const step = Math.min(Math.floor((Math.max(scrollTop, 0) / maxScroll) * n), n - 1);
    applyBgPair(step, step, 0);
  }

  if (reduce) {
    document.documentElement.classList.add('rm');
    document.querySelectorAll('.item').forEach((el) => el.classList.add('on'));
    let bgTicking = false;
    const requestBgUpdate = () => {
      if (bgTicking) return;
      bgTicking = true;
      requestAnimationFrame(() => {
        bgTicking = false;
        updateBackground(window.scrollY ?? document.documentElement.scrollTop ?? 0);
      });
    };
    addEventListener('scroll', requestBgUpdate, { passive: true });
    addEventListener('resize', () => {
      measureBg();
      requestBgUpdate();
    }, { passive: true });
    measureBg();
    updateBackground(window.scrollY ?? document.documentElement.scrollTop ?? 0);
    return;
  }

  const scenes = [...document.querySelectorAll('.scene')].map((el) => {
    const items = [...el.querySelectorAll('.item')];
    return {
      el,
      stage: el.querySelector('.stage'),
      layer: el.querySelector('.layer'),
      items,
      thresholds: items.map(() => 0),
      onState: items.map(() => false),
      lastOut: '',
      top: 0,
      per: el.dataset.per !== undefined ? parseFloat(el.dataset.per) : 0.32,
      auto: el.hasAttribute('data-auto'),
      noExit: el.hasAttribute('data-no-exit'),
    };
  });

  function isSameGroup(a, b) {
    if (!a || !b) return false;
    const ga = a.closest('.headline, .btns');
    return Boolean(ga && ga === b.closest('.headline, .btns'));
  }

  function layout() {
    const vh = innerHeight;
    const scrollTop = window.scrollY ?? document.documentElement.scrollTop ?? 0;
    for (const s of scenes) {
      s.perPx = s.per * vh;
      if (s.auto) {
        s.itemsEnd = 0;
      } else {
        let offset = 0.25 * s.perPx;
        for (let i = 0; i < s.items.length; i += 1) {
          s.thresholds[i] = offset;
          if (i + 1 < s.items.length) {
            offset += isSameGroup(s.items[i], s.items[i + 1]) ? 0.22 * s.perPx : s.perPx;
          }
        }
        s.itemsEnd = offset + 0.45 * s.perPx;
      }
      s.exitPx = s.noExit ? 0 : EXIT * vh;
      s.travel = s.itemsEnd + s.exitPx;
      s.el.style.height = `${s.stage.offsetHeight + s.travel}px`;
    }
    for (const s of scenes) {
      s.top = s.el.getBoundingClientRect().top + scrollTop;
    }
    if (scenes.length >= 5) {
      bgTransitions = [
        [scenes[1].top + scenes[1].itemsEnd, scenes[2].top + (scenes[2].thresholds[0] ?? 0)],
        [scenes[2].top + scenes[2].itemsEnd, scenes[3].top + (scenes[3].thresholds[0] ?? 0)],
        [scenes[3].top + scenes[3].itemsEnd, scenes[4].top + (scenes[4].thresholds[0] ?? 0)],
      ];
    } else {
      bgTransitions = [];
    }
    measureBg();
  }

  function update() {
    const scrollTop = window.scrollY ?? document.documentElement.scrollTop ?? 0;
    for (const s of scenes) {
      const scrolled = Math.min(Math.max(scrollTop - s.top, 0), s.travel);
      if (!s.auto) {
        for (let i = 0; i < s.items.length; i += 1) {
          const on = scrolled >= s.thresholds[i];
          if (s.onState[i] !== on) {
            s.onState[i] = on;
            s.items[i].classList.toggle('on', on);
          }
        }
      }
      const out = s.exitPx > 0 ? Math.min(Math.max((scrolled - s.itemsEnd) / s.exitPx, 0), 1) : 0;
      const outStr = out.toFixed(3);
      if (s.lastOut !== outStr) {
        s.lastOut = outStr;
        s.layer.style.setProperty('--out', outStr);
      }
    }
    updateBackground(scrollTop);
  }

  scenes.filter((s) => s.auto).forEach((s) => {
    s.items.forEach((item, i) => setTimeout(() => item.classList.add('on'), 200 + i * 500));
  });

  let ticking = false;
  const requestUpdate = () => {
    if (ticking) return;
    ticking = true;
    requestAnimationFrame(() => {
      ticking = false;
      update();
    });
  };

  addEventListener('scroll', requestUpdate, { passive: true });
  addEventListener('resize', () => {
    layout();
    requestUpdate();
  });

  layout();
  update();

  // Gently auto-scroll after hero entrance; stop permanently on any user input.
  let autoActive = true;
  let autoTimer = 0;
  let lastFrame = 0;
  let autoPos = window.scrollY ?? document.documentElement.scrollTop ?? 0;

  const stopAuto = () => {
    autoActive = false;
    if (autoTimer) {
      clearTimeout(autoTimer);
      autoTimer = 0;
    }
  };

  const scrollKeys = new Set([
    'ArrowDown',
    'ArrowUp',
    'PageDown',
    'PageUp',
    'Home',
    'End',
    ' ',
    'Spacebar',
  ]);

  addEventListener('wheel', stopAuto, { passive: true });
  addEventListener('touchstart', stopAuto, { passive: true });
  addEventListener('pointerdown', stopAuto, { passive: true });
  addEventListener('keydown', (event) => {
    if (scrollKeys.has(event.key)) stopAuto();
  });

  function getAutoSpeed(y) {
    for (let i = 0; i < scenes.length; i += 1) {
      const s = scenes[i];
      const next = scenes[i + 1];
      const itemsStart = s.auto ? 0 : s.top + (s.thresholds[0] ?? 0);
      const itemsEnd = s.top + s.itemsEnd;
      if (!s.auto && y < itemsEnd) {
        return Math.max(s.perPx / 0.5, 120);
      }
      if (next) {
        const nextStart = next.top + (next.thresholds[0] ?? 0);
        if (y < nextStart) {
          const swapDist = Math.max(nextStart - Math.max(itemsEnd, itemsStart), 120);
          return swapDist / 1.0;
        }
      }
    }
    const last = scenes[scenes.length - 1];
    const tailDist = last ? Math.max(maxScroll - (last.top + last.itemsEnd), 120) : 120;
    return tailDist / 1.0;
  }

  let nextCheckpointIdx = 0;

  function getAutoCheckpoints() {
    const cps = [];
    for (const idx of [2, 3, 4]) {
      if (scenes[idx]) {
        cps.push({ y: Math.min(scenes[idx].top + scenes[idx].itemsEnd, maxScroll), ms: 1500 });
      }
    }
    return cps;
  }

  function stepAuto(now) {
    if (!autoActive) return;
    if (!lastFrame) lastFrame = now;
    const dt = Math.min((now - lastFrame) / 1000, 0.05);
    lastFrame = now;
    const speed = getAutoSpeed(autoPos);
    const nextPos = Math.min(autoPos + speed * dt, maxScroll);
    const checkpoints = getAutoCheckpoints();
    if (nextCheckpointIdx < checkpoints.length) {
      const cp = checkpoints[nextCheckpointIdx];
      if (nextPos >= cp.y) {
        autoPos = cp.y;
        window.scrollTo({ top: autoPos, behavior: 'instant' });
        update();
        nextCheckpointIdx += 1;
        autoTimer = setTimeout(() => {
          if (!autoActive) return;
          lastFrame = 0;
          requestAnimationFrame(stepAuto);
        }, cp.ms);
        return;
      }
    }
    autoPos = nextPos;
    window.scrollTo({ top: autoPos, behavior: 'instant' });
    update();
    if (autoPos >= maxScroll) {
      stopAuto();
      return;
    }
    requestAnimationFrame(stepAuto);
  }

  autoTimer = setTimeout(() => {
    if (!autoActive) return;
    const current = window.scrollY ?? document.documentElement.scrollTop ?? 0;
    if (current > 8 || current >= maxScroll) {
      stopAuto();
      return;
    }
    autoPos = current;
    lastFrame = 0;
    requestAnimationFrame(stepAuto);
  }, 1550);
})();
