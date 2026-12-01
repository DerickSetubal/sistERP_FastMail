document.addEventListener("DOMContentLoaded", () => {
  // 1. Persistent light/dark theme
  const themeToggle = document.getElementById("fmThemeToggle");
  if (themeToggle) {
    const root = document.documentElement;
    const icon = themeToggle.querySelector(".fm-theme-icon");
    const label = themeToggle.querySelector(".fm-theme-label");
    const updateThemeButton = () => {
      const isDark = root.dataset.theme === "dark";
      const actionLabel = isDark ? "Mudar para tema claro" : "Mudar para tema escuro";
      themeToggle.setAttribute("aria-label", actionLabel);
      themeToggle.setAttribute("aria-pressed", String(isDark));
      themeToggle.title = actionLabel;
      icon.textContent = isDark ? "☀" : "☾";
      label.textContent = isDark ? "Claro" : "Escuro";
    };
    updateThemeButton();
    themeToggle.addEventListener("click", () => {
      const nextTheme = root.dataset.theme === "dark" ? "light" : "dark";
      root.dataset.theme = nextTheme;
      localStorage.setItem("fm-theme", nextTheme);
      updateThemeButton();
    });
  }

  // 2. Mobile navbar toggle
  const navToggle = document.getElementById("fmNavToggle");
  const navMenu = document.getElementById("fmNavMenu");
  if (navToggle && navMenu) {
    navToggle.addEventListener("click", () => navMenu.classList.toggle("show"));
  }

  // 3. Collapsible autodidactic guide cards with remembered state
  document.querySelectorAll("[data-guide-id]").forEach((guide) => {
    const id = guide.getAttribute("data-guide-id");
    const storageKey = `fm_guide_collapsed_${id}`;
    if (localStorage.getItem(storageKey) === "1") {
      guide.classList.add("collapsed");
    }
    const head = guide.querySelector(".fm-guide-head");
    if (head) {
      head.addEventListener("click", () => {
        guide.classList.toggle("collapsed");
        localStorage.setItem(storageKey, guide.classList.contains("collapsed") ? "1" : "0");
      });
    }
  });

  // 4. Contextual tooltips (?) click support for touch/accessibility
  document.querySelectorAll(".fm-tip-btn").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      const parent = btn.closest(".fm-tip");
      document.querySelectorAll(".fm-tip.active").forEach((t) => {
        if (t !== parent) t.classList.remove("active");
      });
      if (parent) parent.classList.toggle("active");
    });
  });
  document.addEventListener("click", () => {
    document.querySelectorAll(".fm-tip.active").forEach((t) => t.classList.remove("active"));
  });

  // 5. Auto-focus first [data-autofocus] field (leitores de código de barras e busca rápida)
  const autoEl = document.querySelector("[data-autofocus]");
  if (autoEl) {
    setTimeout(() => {
      autoEl.focus();
      if (autoEl.select) autoEl.select();
    }, 60);
  }

  // 6. Generic modal open/close
  document.querySelectorAll("[data-modal-open]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const targetId = btn.getAttribute("data-modal-open");
      const modal = document.getElementById(targetId);
      if (modal) modal.classList.add("open");
    });
  });
  document.querySelectorAll("[data-modal-close]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const modal = btn.closest(".fm-modal-backdrop");
      if (modal) modal.classList.remove("open");
    });
  });
  document.querySelectorAll(".fm-modal-backdrop").forEach((bg) => {
    bg.addEventListener("click", (e) => {
      if (e.target === bg) bg.classList.remove("open");
    });
  });
});

// Helper: Pure Canvas Bar Chart (zero CDN dependency)
window.renderFmBarChart = function (canvasId, labels, values, titleText) {
  const canvas = document.getElementById(canvasId);
  if (!canvas || !canvas.getContext) return;
  const ctx = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const width = canvas.parentElement ? canvas.parentElement.clientWidth - 20 : 760;
  const height = 300;
  canvas.width = width * dpr;
  canvas.height = height * dpr;
  canvas.style.width = `${width}px`;
  canvas.style.height = `${height}px`;
  ctx.scale(dpr, dpr);

  ctx.clearRect(0, 0, width, height);
  if (!labels || labels.length === 0) {
    ctx.fillStyle = "#64748b";
    ctx.font = "14px Segoe UI, sans-serif";
    ctx.fillText("Sem dados numéricos para exibir no gráfico.", 20, 50);
    return;
  }

  const padL = 48, padR = 20, padT = 36, padB = 64;
  const chartW = Math.max(100, width - padL - padR);
  const chartH = height - padT - padB;
  const maxVal = Math.max(1, ...values);

  if (titleText) {
    ctx.fillStyle = "#1e293b";
    ctx.font = "bold 13px Segoe UI, sans-serif";
    ctx.fillText(titleText, padL, 20);
  }

  // Horizontal grid lines
  ctx.strokeStyle = "#e2e8f0";
  ctx.lineWidth = 1;
  ctx.fillStyle = "#64748b";
  ctx.font = "11px Segoe UI, sans-serif";
  for (let i = 0; i <= 4; i++) {
    const y = padT + (chartH * i) / 4;
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(width - padR, y);
    ctx.stroke();
    const tick = Math.round(maxVal * (1 - i / 4));
    ctx.fillText(String(tick), 8, y + 4);
  }

  const barGap = 12;
  const barW = Math.max(18, Math.min(64, (chartW - barGap * labels.length) / labels.length));
  const step = chartW / labels.length;

  labels.forEach((lbl, idx) => {
    const val = Number(values[idx] || 0);
    const barH = (val / maxVal) * chartH;
    const x = padL + idx * step + (step - barW) / 2;
    const y = padT + chartH - barH;

    ctx.fillStyle = idx % 2 === 0 ? "#e86f1f" : "#334155";
    ctx.beginPath();
    ctx.roundRect ? ctx.roundRect(x, y, barW, barH, [4, 4, 0, 0]) : ctx.rect(x, y, barW, barH);
    ctx.fill();

    // Value label
    ctx.fillStyle = "#0f172a";
    ctx.font = "bold 11px Segoe UI, sans-serif";
    ctx.textAlign = "center";
    ctx.fillText(String(val), x + barW / 2, Math.max(padT + 10, y - 5));

    // X label truncated
    const shortLbl = lbl.length > 14 ? lbl.slice(0, 13) + "…" : lbl;
    ctx.fillStyle = "#475569";
    ctx.font = "11px Segoe UI, sans-serif";
    ctx.fillText(shortLbl, x + barW / 2, padT + chartH + 18);
  });
};
