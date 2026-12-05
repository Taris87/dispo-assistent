// Dispo-Assistent web app: small progressive enhancements only; every page works without script.
"use strict";

document.addEventListener("DOMContentLoaded", () => {
  // Show or hide the password (sign-in page, mockup "Main").
  for (const button of document.querySelectorAll("[data-toggle-password]")) {
    const input = document.getElementById(button.dataset.togglePassword);
    if (!input) {
      continue;
    }
    button.hidden = false;
    button.addEventListener("click", () => {
      const show = input.type === "password";
      input.type = show ? "text" : "password";
      button.setAttribute("aria-pressed", String(show));
      button.setAttribute("aria-label", show ? "Passwort verbergen" : "Passwort anzeigen");
    });
  }

  // A filter select sends its form at once; without script the "Filtern" button does it.
  for (const select of document.querySelectorAll("select[data-autosubmit]")) {
    const form = select.form;
    if (!form) {
      continue;
    }
    for (const button of form.querySelectorAll("[data-autosubmit-button]")) {
      button.hidden = true;
    }
    select.addEventListener("change", () => form.requestSubmit());
  }

  // The note after a change fades out like in the mockup ("Fahrzeuge"); without script it
  // simply stays.
  for (const toast of document.querySelectorAll(".toast")) {
    setTimeout(() => toast.classList.add("is-gone"), 3400);
  }

  for (const wrap of document.querySelectorAll("[data-map]")) {
    zoomableMap(wrap);
  }

  sheets();
});

// Phone and tablet (WP 2.9): a picked offer opens as a sheet from below over the list; its
// heading takes the focus, and right after a decision (note shown) the sheet scrolls to what
// follows: the question after "Ablehnen" or the note on the order. Escape closes the "Mehr"
// sheet, or the offer sheet like its close link. Without script both still work: "Mehr" is
// details/summary, closing the offer is a link.
function sheets() {
  const sheet = document.querySelector(".offer-detail.is-picked");
  const close = sheet ? sheet.querySelector(".sheet-close") : null;
  const isSheet = () => sheet !== null && getComputedStyle(sheet).position === "fixed";
  if (isSheet()) {
    const heading = sheet.querySelector("[data-sheet-focus]");
    if (heading) {
      heading.focus({ preventScroll: true });
    }
    const next = sheet.querySelector(".decision.question, .taken-note");
    if (next && document.querySelector(".toast")) {
      next.scrollIntoView({ block: "nearest" });
    }
  }
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") {
      return;
    }
    const more = document.querySelector("details[data-more][open]");
    if (more) {
      more.open = false;
      more.querySelector("summary").focus();
      return;
    }
    if (close && isSheet()) {
      window.location.assign(close.href);
    }
  });
}

// The tour map (tour_parts.html): zoom with the buttons or the mouse wheel, move by dragging.
// The first view fits the tour; markers and lines keep their size on screen, the corridor band
// keeps its width in km, and the scale bar shows a round length for the current zoom.
const SCALE_STEPS_KM = [0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000];
const MAX_SCALE_PX = 120;
const MIN_ZOOM = 1 / 3;
const MAX_ZOOM = 16;

function zoomableMap(wrap) {
  const svg = wrap.querySelector("svg.tour-map");
  const controls = wrap.querySelector(".map-controls");
  if (!svg || !controls) {
    return;
  }
  const full = { w: svg.viewBox.baseVal.width, h: svg.viewBox.baseVal.height };
  const pxPerKm = Number.parseFloat(svg.dataset.pxPerKm);
  const marks = svg.querySelectorAll(".map-mark");
  const lines = svg.querySelectorAll("[data-stroke]");
  const scaleLine = wrap.querySelector(".map-scale-line");
  const scaleText = wrap.querySelector(".map-scale-text");
  let view = { x: 0, y: 0, w: full.w, h: full.h };
  let drag = null;

  function draw() {
    const zoom = full.w / view.w;
    svg.setAttribute("viewBox", `${view.x} ${view.y} ${view.w} ${view.h}`);
    for (const mark of marks) {
      mark.setAttribute("transform", `translate(${mark.dataset.x} ${mark.dataset.y}) scale(${1 / zoom})`);
    }
    for (const line of lines) {
      line.setAttribute("stroke-width", String(Number.parseFloat(line.dataset.stroke) / zoom));
      if (line.dataset.dash) {
        const dash = line.dataset.dash.split(" ").map((part) => Number.parseFloat(part) / zoom);
        line.setAttribute("stroke-dasharray", dash.join(" "));
      }
    }
    if (scaleLine && scaleText && pxPerKm > 0) {
      const perKm = pxPerKm * zoom;
      const fitting = SCALE_STEPS_KM.filter((km) => km * perKm <= MAX_SCALE_PX);
      const km = fitting.length > 0 ? fitting[fitting.length - 1] : SCALE_STEPS_KM[0];
      scaleLine.setAttribute("d", `M${-(km * perKm).toFixed(1)} 4V12H0V4`);
      scaleText.textContent = km < 1 ? `${Math.round(km * 1000)} m` : `${km} km`;
    }
    svg.classList.toggle("is-zoomed", zoom > 1.001);
  }

  // Zoom by `factor` around the point (cx, cy) of the drawing, within the zoom limits.
  function zoomAt(factor, cx, cy) {
    const zoom = Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, (full.w / view.w) * factor));
    const w = full.w / zoom;
    const h = full.h / zoom;
    view = { x: cx - ((cx - view.x) * w) / view.w, y: cy - ((cy - view.y) * h) / view.h, w, h };
    draw();
  }

  function pointOf(event) {
    const box = svg.getBoundingClientRect();
    return {
      x: view.x + ((event.clientX - box.left) / box.width) * view.w,
      y: view.y + ((event.clientY - box.top) / box.height) * view.h,
    };
  }

  controls.hidden = false;
  controls.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-zoom]");
    if (!button) {
      return;
    }
    if (button.dataset.zoom === "reset") {
      view = { x: 0, y: 0, w: full.w, h: full.h };
      draw();
      return;
    }
    zoomAt(button.dataset.zoom === "in" ? 2 : 0.5, view.x + view.w / 2, view.y + view.h / 2);
  });
  svg.addEventListener(
    "wheel",
    (event) => {
      event.preventDefault();
      const point = pointOf(event);
      zoomAt(event.deltaY < 0 ? 1.25 : 0.8, point.x, point.y);
    },
    { passive: false },
  );
  svg.addEventListener("pointerdown", (event) => {
    drag = { x: event.clientX, y: event.clientY, view: { ...view } };
    svg.setPointerCapture(event.pointerId);
    svg.classList.add("is-dragging");
  });
  svg.addEventListener("pointermove", (event) => {
    if (!drag) {
      return;
    }
    const box = svg.getBoundingClientRect();
    view = {
      ...drag.view,
      x: drag.view.x - ((event.clientX - drag.x) / box.width) * drag.view.w,
      y: drag.view.y - ((event.clientY - drag.y) / box.height) * drag.view.h,
    };
    draw();
  });
  const stop = () => {
    drag = null;
    svg.classList.remove("is-dragging");
  };
  svg.addEventListener("pointerup", stop);
  svg.addEventListener("pointercancel", stop);
}
