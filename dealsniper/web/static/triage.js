// Tri rapide : une annonce à la fois, de la mieux classée à la moins bonne — garder, masquer ou passer à la suivante,
// au clavier, à la souris, ou en glissant la fiche à droite / à gauche sur téléphone. S'appuie sur app.js.

const triage = { ads: [], at: 0, done: [] };  // file, position, choix faits (pour annuler)
const triageBox = $("#triage");
let markQueue = Promise.resolve();  // choix enregistrés un par un, dans l'ordre : une annulation rapide passe toujours après

const TRIAGE_CHOICES = {
  keep: { favorite: true, hidden: false, reviewed: true },
  hide: { favorite: false, hidden: true, reviewed: true },
  next: { reviewed: true },  // ni gardée ni masquée : reste dans la liste, marquée « déjà triée »
};
const TRIAGE_KEYS = { arrowright: "keep", g: "keep", arrowleft: "hide", m: "hide", arrowdown: "next", " ": "next",
  arrowup: "undo", backspace: "undo", z: "undo", o: "open", i: "details" };

// L'annonce affichée, relue dans la liste (à jour après une analyse approfondie ou un rafraîchissement).
const triageAd = () => { const ad = triage.ads[triage.at]; return ad && (findAd(ad.uid) || ad); };

// Liste affichée, dans l'ordre du tri choisi ; `all` : avec celles déjà triées.
function openTriage(all = false) {
  const list = shownAds().filter((ad) => !ad.gone);
  Object.assign(triage, { ads: all ? list : toReview(list), at: 0, done: [], left: list.length });
  drawTriage();
  if (!triageBox.open) triageBox.showModal();
  triageBox.focus();
}

function triageCard(ad) {
  const desc = String(ad.description || "").trim();
  return `<div class="t-ad" data-uid="${esc(ad.uid)}" ${ad.image == null ? "data-need-image" : ""}>
      <div class="t-photo thumb">${ad.image ? photo(ad.image) : noPhoto}${dropBadge(ad)}<span class="t-swipe"></span></div>
      <div class="t-info">
        <h3>${tagsOf(ad)}${esc(ad.title)}</h3>
        ${siteLine(ad)}
        ${statsBlock(ad)}
        ${ad.status === "rejected" ? cardAdvice(ad) : verdictBlock(ad.rank)}
        ${notesBlock(ad)}
        ${desc ? `<p class="t-desc">${esc(desc.slice(0, 900))}${desc.length > 900 ? "…" : ""}</p>` : ""}
      </div>
    </div>
    <div class="t-actions">
      <button class="t-hide" data-t="hide">Masquer <kbd>←</kbd></button>
      <button data-t="next">Suivante <kbd>Espace</kbd></button>
      <button class="t-keep" data-t="keep">Garder <kbd>→</kbd></button>
    </div>
    <div class="t-more">
      <button class="link" data-t="undo" ${triage.done.length ? "" : "disabled"}>Annuler <kbd>Z</kbd></button>
      <button class="link" data-t="details">Fiche complète <kbd>I</kbd></button>
      <button class="link" data-t="open">Voir l'annonce ↗ <kbd>O</kbd></button>
    </div>`;
}

function triageEnd() {
  const n = (choice) => triage.done.filter((d) => d.choice === choice).length;
  const plural = (count, word) => `${count} ${word}${count > 1 ? "s" : ""}`;
  return `<div class="t-end">
      <b>${triage.done.length ? "C'est trié !" : triage.left ? "Tout est déjà trié" : "Aucune annonce à trier"}</b>
      <p class="muted">${triage.done.length
        ? `${plural(n("keep"), "gardée")} · ${plural(n("hide"), "masquée")} · ${plural(n("next"), "laissée")} dans la liste`
        : triage.left ? "Les nouvelles annonces, et celles dont le prix baisse, reviendront ici." : "Changez les filtres pour en afficher."}</p>
      <div class="t-actions">
        ${n("keep") ? '<button class="primary" data-t="favorites">Voir mes favoris</button>' : ""}
        ${triage.left ? '<button data-t="again">Tout revoir</button>' : ""}
        <button data-t="close">Fermer</button>
      </div>
      ${triage.done.length ? '<button class="link" data-t="undo">Annuler le dernier choix <kbd>Z</kbd></button>' : ""}
    </div>`;
}

function drawTriage() {
  const ad = triageAd(), total = triage.ads.length;
  $("#t-count").textContent = ad ? `${triage.at + 1} / ${total}` : "";
  $("#t-fill").style.width = `${total ? (100 * triage.at) / total : 100}%`;
  $("#t-card").innerHTML = ad ? triageCard(ad) : triageEnd();
  loadMissingImagesIn("#triage");
  const next = triage.ads[triage.at + 1];
  if (next?.image) Object.assign(new Image(), { referrerPolicy: "no-referrer", src: next.image });  // photo suivante prête
}

function sendMark(uid, change) {
  markQueue = markQueue.then(() => saveMark(uid, change)).catch((e) => toast("Choix non enregistré : " + e.message));
}

function choose(choice) {
  const ad = triageAd();
  if (!ad) return;
  const before = { favorite: !!ad.favorite, hidden: !!ad.hidden, reviewed: !!ad.reviewed };
  triage.done.push({ uid: ad.uid, choice, before });
  sendMark(ad.uid, TRIAGE_CHOICES[choice]);
  triage.at += 1;
  drawTriage();
  $("#t-card").dataset.from = choice;  // sens de l'animation d'entrée de la suivante
}

function undoChoice() {
  const last = triage.done.pop();
  if (!last) return;
  sendMark(last.uid, last.before);
  triage.at -= 1;
  drawTriage();
  $("#t-card").dataset.from = "undo";
}

function triageAction(action) {
  const ad = triageAd();
  if (TRIAGE_CHOICES[action]) choose(action);
  else if (action === "undo") undoChoice();
  else if (action === "open" && ad) window.open(ad.url, "_blank", "noopener");
  else if (action === "details" && ad) return showDetails(ad.uid);  // par-dessus ; Échap revient au tri
  else if (action === "again") openTriage(true);
  else if (action === "close") return triageBox.close();
  else if (action === "favorites") {
    triageBox.close();
    showTab("ads");
    return setStatus("fav");
  }
  triageBox.focus();  // Espace ne doit pas « re-cliquer » le dernier bouton
}

$("#triage-open").addEventListener("click", () => openTriage());
triageBox.addEventListener("click", (e) => {
  const action = e.target.closest("[data-t]")?.dataset.t;
  if (action) triageAction(action);
  else if (e.target === triageBox) triageBox.close();  // clic à côté
});
triageBox.addEventListener("keydown", (e) => {
  const action = TRIAGE_KEYS[e.key.toLowerCase()];
  if (!action || e.ctrlKey || e.metaKey || e.altKey) return;
  e.preventDefault();
  if (!e.repeat) triageAction(action);  // touche restée enfoncée : on ne masque pas vingt annonces
});
triageBox.addEventListener("close", () => markQueue.then(() => {
  renderAds(true);
  if (triage.done.length) loadAds();  // relue en base : un rafraîchissement parti avant vos choix ne les efface pas
}));
$("#details").addEventListener("close", () => { if (triageBox.open) { drawTriage(); triageBox.focus(); } });

// Téléphone : glisser la fiche à droite (garder) ou à gauche (masquer). Le défilement vertical reste normal.
const SWIPE = 90;  // pixels
let swipe = null;
$("#t-card").addEventListener("pointerdown", (e) => {
  if (e.pointerType !== "mouse" && e.target.closest(".t-ad")) swipe = { id: e.pointerId, x: e.clientX, dx: 0 };
});
$("#t-card").addEventListener("pointermove", (e) => {
  if (swipe?.id !== e.pointerId) return;
  swipe.dx = e.clientX - swipe.x;
  const card = $("#triage .t-ad"), side = swipe.dx > SWIPE ? "keep" : swipe.dx < -SWIPE ? "hide" : "";
  card.style.transform = `translateX(${swipe.dx}px) rotate(${swipe.dx / 45}deg)`;
  card.dataset.swipe = side;
  card.querySelector(".t-swipe").textContent = { keep: "Garder", hide: "Masquer" }[side] || "";
});
["pointerup", "pointercancel"].forEach((type) => $("#t-card").addEventListener(type, (e) => {
  if (swipe?.id !== e.pointerId) return;
  const { dx } = swipe;
  swipe = null;
  if (type === "pointerup" && Math.abs(dx) > SWIPE) return choose(dx > 0 ? "keep" : "hide");
  const card = $("#triage .t-ad");  // geste abandonné : la fiche revient en place
  card.style.transform = "";
  card.dataset.swipe = "";
}));
