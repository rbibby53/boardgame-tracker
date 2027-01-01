// "Help us pick" on the picker and "How do you play?" on a game page (both optional, answered by Claude).
(() => {
  const csrf = () => (document.querySelector("input[name=csrf]") || {}).value || "";
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  async function post(url, body) {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf(), Accept: "application/json" }, body: JSON.stringify(body || {}) });
    let j = null;
    try { j = await r.json(); } catch (e) { /* not JSON */ }
    if (!r.ok) throw new Error((j && (j.error || j.detail)) || "That didn't work. Try again in a moment.");
    return j;
  }
  function busy(btn, on, label) {
    btn.disabled = on;
    if (on) { btn.dataset.label = btn.textContent; btn.textContent = label; } else if (btn.dataset.label) btn.textContent = btn.dataset.label;
  }

  const form = document.getElementById("wishForm");
  if (form) {
    const out = document.getElementById("wishOut"), btn = form.querySelector("button"), wish = document.getElementById("wish");
    form.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      out.hidden = false; out.replaceChildren(); busy(btn, true, "Thinking…");
      try {
        const val = (id) => (document.getElementById(id) || {}).value || "";
        const j = await post("/pick/suggest", { wish: wish.value, players: val("players"), minutes: val("minutes"), shelf: val("shelf") });
        if (!j.picks.length) out.append(el("p", "muted", j.note || "Nothing on the list fits that. Try other words, or loosen the players and time."));
        j.picks.forEach((p, i) => {
          const card = el("div", "wish-pick");
          if (p.has_cover) { const img = el("img", "cover sm"); img.src = `/covers/${p.id}`; img.alt = ""; card.append(img); }
          const body = el("div");
          const h = el("strong"); const a = el("a", null, p.name); a.href = `/games/${p.id}`; h.append(a);
          body.append(el("span", "small muted", i === 0 ? "Best fit · " : ""), h);
          const facts = [p.length ? `~${p.length} min` : "", p.last ? `last played ${p.last}` : "never played"].filter(Boolean).join(" · ");
          body.append(el("div", "small muted", facts), el("p", null, p.why));
          if (p.how) body.append(el("p", "small muted", p.how));
          card.append(body); out.append(card);
        });
        if (j.picks.length) out.append(el("p", "small muted", `Chosen by Claude from ${j.considered} of the ${j.of} games that fit${j.considered < j.of ? " (the least recently played)" : ""}. How a game plays is from its general knowledge: the rulebook wins.`));
      } catch (e) { out.append(el("p", "flash err", e.message)); }
      busy(btn, false);
    });
  }

  const teach = document.getElementById("teachBtn");
  if (teach) {
    const out = document.getElementById("teachOut");
    teach.addEventListener("click", async () => {
      out.hidden = false; out.replaceChildren(); busy(teach, true, "Thinking…");
      try {
        const j = await post(`/games/${teach.dataset.game}/teach`);
        if (!j.known) out.append(el("p", "muted", "Claude doesn't know this game well enough to explain it. The rulebook is the place to look."));
        else {
          out.append(el("p", null, j.summary));
          const list = (title, items, ordered) => { if (!items.length) return; out.append(el("h3", null, title)); const l = el(ordered ? "ol" : "ul", "teach-list"); items.forEach((s) => l.append(el("li", null, s))); out.append(l); };
          list("Set up", j.setup, true); list("On your turn", j.turn, true);
          if (j.end) { out.append(el("h3", null, "How it ends")); out.append(el("p", null, j.end)); }
          list("Easy to forget", j.forgotten, false);
          out.append(el("p", "small muted", "A reminder from Claude's general knowledge of the game, not the rulebook. House rules and exact numbers: check the box."));
        }
        teach.hidden = true;
      } catch (e) { out.append(el("p", "flash err", e.message)); }
      busy(teach, false);
    });
  }
})();
