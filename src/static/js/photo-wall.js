/* Photo wall (studio/photo_wall.html, #88): refreshes the tiles every few
   seconds (?data=1). A tile is a [data-watch] button: exam-watch.js opens the
   close-up (#90) of that student when it is clicked. */
(function () {
  "use strict";
  var wall = document.getElementById("pwall");
  if (!wall) return;
  var t = window.tr || function (s, v) { return s.replace(/%\((\w+)\)s/g, function (_m, k) { return v[k]; }); };

  function tile(d) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = "ptile" + (d.stale ? " stale" : "");
    b.dataset.watch = "photos";
    b.dataset.attempt = d.attempt;
    b.dataset.name = d.name;
    if (d.photo) {
      var img = document.createElement("img");
      img.src = d.photo;
      img.alt = d.name;
      b.appendChild(img);
    } else {
      var none = document.createElement("span");
      none.className = "pnone";
      none.textContent = t("No photo yet");
      b.appendChild(none);
    }
    var name = document.createElement("span");
    name.className = "pname";
    name.textContent = d.name;
    b.appendChild(name);
    var meta = document.createElement("span");
    meta.className = "pmeta";
    if (d.age !== null) meta.textContent = t("%(n)s s ago", { n: d.age });
    if (d.left) {
      if (d.age !== null) meta.appendChild(document.createTextNode(" · "));
      var left = document.createElement("b");
      left.textContent = t("left %(n)s×", { n: d.left });
      meta.appendChild(left);
    }
    b.appendChild(meta);
    return b;
  }

  function draw(tiles) {
    var frag = document.createDocumentFragment();
    tiles.forEach(function (d) { frag.appendChild(tile(d)); });
    if (!tiles.length) {
      var p = document.createElement("p");
      p.className = "empty";
      p.textContent = t("Nobody is taking the exam right now.");
      frag.appendChild(p);
    }
    wall.textContent = "";
    wall.appendChild(frag);
  }

  function refresh() {
    if (document.hidden) return;
    fetch(wall.dataset.url, { credentials: "same-origin", cache: "no-store" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (d && d.tiles) draw(d.tiles); }, function () {});
  }
  setInterval(refresh, 6000);
  document.addEventListener("visibilitychange", refresh);
})();
