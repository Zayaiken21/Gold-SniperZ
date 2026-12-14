// Living background: colored color clouds plus a neuron network with light pulses.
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

  // Neurons: scattered somas, each linked to its nearest neighbours.
  const nodes = Array.from({ length: 52 }, () => ({ x: rnd() * W, y: rnd() * H, r: 2.5 + rnd() * 4.5, c: pick() }));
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

  // Axons: curved fibres between linked somas, with a travelling pulse on each.
  for (const key of links) {
    const [i, j] = key.split("-").map(Number);
    const a = nodes[i], b = nodes[j];
    const mx = (a.x + b.x) / 2 + (rnd() - 0.5) * 220;
    const my = (a.y + b.y) / 2 + (rnd() - 0.5) * 220;
    const d = `M${a.x.toFixed(1)} ${a.y.toFixed(1)} Q${mx.toFixed(1)} ${my.toFixed(1)} ${b.x.toFixed(1)} ${b.y.toFixed(1)}`;
    add("path", { d, class: "axon", stroke: a.c, "stroke-width": 1.4, opacity: 0.5 });
    add("path", { d, class: "pulse", stroke: rnd() < 0.5 ? a.c : b.c, "stroke-width": 2.4,
      style: `animation-delay:${(-rnd() * 6).toFixed(2)}s;animation-duration:${(4 + rnd() * 4).toFixed(2)}s` });
  }

  // Dendrites: short branches off each soma.
  nodes.forEach((n) => {
    for (let k = 0; k < 3; k++) {
      const ang = rnd() * Math.PI * 2, len = 25 + rnd() * 45;
      const ex = n.x + Math.cos(ang) * len, ey = n.y + Math.sin(ang) * len;
      const cx = n.x + Math.cos(ang + 0.6) * len * 0.5, cy = n.y + Math.sin(ang + 0.6) * len * 0.5;
      add("path", { d: `M${n.x.toFixed(1)} ${n.y.toFixed(1)} Q${cx.toFixed(1)} ${cy.toFixed(1)} ${ex.toFixed(1)} ${ey.toFixed(1)}`,
        class: "dendrite", stroke: n.c, "stroke-width": 1, opacity: 0.35 });
    }
  });

  // Somas: a glowing halo and a bright core, breathing at their own pace.
  nodes.forEach((n) => {
    add("circle", { cx: n.x.toFixed(1), cy: n.y.toFixed(1), r: (n.r * 3.4).toFixed(1), fill: n.c, class: "halo",
      style: `animation-delay:${(-rnd() * 3).toFixed(2)}s` });
    add("circle", { cx: n.x.toFixed(1), cy: n.y.toFixed(1), r: n.r.toFixed(1), fill: "#ffffff", class: "soma",
      style: `animation-delay:${(-rnd() * 3).toFixed(2)}s;color:${n.c}` });
  });

  art.prepend(svg);
  document.body.prepend(art);
})();
