// Living background: colored color clouds, a glowing neuron network, and light that reacts to the
// cursor (neurons light up as it passes, and a click sends a ripple through the network).
// Decorative only. It never touches the trading state.
(function neuronBackground() {
  if (document.querySelector(".bg-art")) return;
  const NS = "http://www.w3.org/2000/svg";
  const W = 1600, H = 1000;
  let seed = 7;
  const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  const palette = ["#22e6ff", "#b26bff", "#ff3fd0", "#ffc53d", "#3dffa0", "#5b8cff"];
  const pick = () => palette[Math.floor(rnd() * palette.length)];

  const art = document.createElement("div");
  art.className = "bg-art";
  art.setAttribute("aria-hidden", "true");
  art.innerHTML = '<i class="b1"></i><i class="b2"></i><i class="b3"></i><i class="b4"></i><i class="b5"></i><i class="sweep"></i>';

  const nodes = Array.from({ length: 58 }, () => ({ x: rnd() * W, y: rnd() * H, r: 2.5 + rnd() * 4.5, c: pick() }));
  const links = new Set();
  nodes.forEach((a, i) => {
    nodes
      .map((b, j) => ({ j, d: Math.hypot(a.x - b.x, a.y - b.y) }))
      .filter((o) => o.j !== i)
      .sort((p, q) => p.d - q.d)
      .slice(0, 2 + Math.floor(rnd() * 2))
      .forEach((o) => links.add(i < o.j ? `${i}-${o.j}` : `${o.j}-${i}`));
  });

  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("class", "neurons");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  svg.setAttribute("preserveAspectRatio", "xMidYMid slice");
  const add = (tag, attrs, parent = svg) => {
    const el = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    parent.appendChild(el);
    return el;
  };

  // Shared glow filter and a gradient for the ripple.
  const defs = add("defs", {});
  const glow = add("filter", { id: "nz-glow", x: "-50%", y: "-50%", width: "200%", height: "200%" }, defs);
  add("feGaussianBlur", { stdDeviation: "3", result: "b" }, glow);
  const merge = add("feMerge", {}, glow);
  add("feMergeNode", { in: "b" }, merge);
  add("feMergeNode", { in: "SourceGraphic" }, merge);
  const grad = add("radialGradient", { id: "nz-ripple" }, defs);
  add("stop", { offset: "0", "stop-color": "#ffffff", "stop-opacity": "0.9" }, grad);
  add("stop", { offset: "0.5", "stop-color": "#22e6ff", "stop-opacity": "0.45" }, grad);
  add("stop", { offset: "1", "stop-color": "#b26bff", "stop-opacity": "0" }, grad);

  const linkList = [];
  for (const key of links) {
    const [i, j] = key.split("-").map(Number);
    const a = nodes[i], b = nodes[j];
    const mx = (a.x + b.x) / 2 + (rnd() - 0.5) * 220;
    const my = (a.y + b.y) / 2 + (rnd() - 0.5) * 220;
    const d = `M${a.x.toFixed(1)} ${a.y.toFixed(1)} Q${mx.toFixed(1)} ${my.toFixed(1)} ${b.x.toFixed(1)} ${b.y.toFixed(1)}`;
    add("path", { d, class: "axon", stroke: a.c, "stroke-width": 1.4, opacity: 0.55 });
    const pulse = add("path", { d, class: "pulse", stroke: rnd() < 0.5 ? a.c : b.c, "stroke-width": 2.6, filter: "url(#nz-glow)",
      style: `animation-delay:${(-rnd() * 4).toFixed(2)}s;animation-duration:${(2.2 + rnd() * 2.6).toFixed(2)}s` });
    linkList.push({ i, j, pulse });
  }

  nodes.forEach((n) => {
    for (let k = 0; k < 3; k++) {
      const ang = rnd() * Math.PI * 2, len = 25 + rnd() * 45;
      const ex = n.x + Math.cos(ang) * len, ey = n.y + Math.sin(ang) * len;
      const cx = n.x + Math.cos(ang + 0.6) * len * 0.5, cy = n.y + Math.sin(ang + 0.6) * len * 0.5;
      add("path", { d: `M${n.x.toFixed(1)} ${n.y.toFixed(1)} Q${cx.toFixed(1)} ${cy.toFixed(1)} ${ex.toFixed(1)} ${ey.toFixed(1)}`,
        class: "dendrite", stroke: n.c, "stroke-width": 1, opacity: 0.4 });
    }
  });

  nodes.forEach((n) => {
    n.halo = add("circle", { cx: n.x.toFixed(1), cy: n.y.toFixed(1), r: (n.r * 3.6).toFixed(1), fill: n.c, class: "halo",
      style: `animation-delay:${(-rnd() * 2).toFixed(2)}s` });
    n.soma = add("circle", { cx: n.x.toFixed(1), cy: n.y.toFixed(1), r: n.r.toFixed(1), fill: "#ffffff", class: "soma",
      filter: "url(#nz-glow)", style: `animation-delay:${(-rnd() * 2).toFixed(2)}s;color:${n.c}` });
  });

  art.prepend(svg);
  document.body.prepend(art);

  // Cursor reacts: neurons near the pointer light up.
  const toLocal = (x, y) => {
    const pt = svg.createSVGPoint();
    pt.x = x; pt.y = y;
    return pt.matrixTransform(svg.getScreenCTM().inverse());
  };
  let pending = null;
  const light = (n, on) => {
    n.soma.classList.toggle("lit", on);
    n.halo.classList.toggle("lit", on);
  };
  const lit = new Set();
  window.addEventListener("pointermove", (e) => {
    if (pending) return;
    pending = requestAnimationFrame(() => {
      pending = null;
      if (!svg.getScreenCTM()) return;
      const p = toLocal(e.clientX, e.clientY);
      const near = new Set();
      nodes.forEach((n, idx) => { if (Math.hypot(n.x - p.x, n.y - p.y) < 150) near.add(idx); });
      lit.forEach((idx) => { if (!near.has(idx)) { light(nodes[idx], false); lit.delete(idx); } });
      near.forEach((idx) => { if (!lit.has(idx)) { light(nodes[idx], true); lit.add(idx); } });
    });
  }, { passive: true });

  // Click: a ripple spreads from the click, and the nearest fibres flash.
  window.addEventListener("pointerdown", (e) => {
    if (!svg.getScreenCTM()) return;
    const p = toLocal(e.clientX, e.clientY);
    const ripple = add("circle", { cx: p.x.toFixed(1), cy: p.y.toFixed(1), r: 4, fill: "url(#nz-ripple)", class: "ripple" });
    setTimeout(() => ripple.remove(), 1400);
    linkList
      .map((l) => ({ l, d: Math.min(Math.hypot(nodes[l.i].x - p.x, nodes[l.i].y - p.y), Math.hypot(nodes[l.j].x - p.x, nodes[l.j].y - p.y)) }))
      .sort((a, b) => a.d - b.d)
      .slice(0, 10)
      .forEach(({ l }) => {
        l.pulse.classList.add("burst");
        setTimeout(() => l.pulse.classList.remove("burst"), 900);
      });
  }, { passive: true });
})();
