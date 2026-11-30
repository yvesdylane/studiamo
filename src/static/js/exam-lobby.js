/* The page before an exam starts (tests/exam.html, join/exam.html).

   1. Devices that cannot show a page in full screen (an iPhone, old browsers)
      cannot take an exam: the Start button is replaced by a message asking
      for another device, before any attempt (and its timer) begins.
   2. Waiting for the exam to open: data-opens-in is the number of seconds
      until it opens, from the server, so the student's own clock does not
      matter. The countdown runs on the page and the page reloads by itself
      when the exam opens, showing the Start button. The reload waits a random
      0-4 s so a whole class does not arrive at once.
*/
(function () {
  "use strict";
  var canFullscreen = !!(document.fullscreenEnabled && document.documentElement.requestFullscreen);
  if (!canFullscreen) {
    document.querySelectorAll("form[data-needs-fullscreen]").forEach(function (form) {
      form.hidden = true;
      var note = form.parentNode.querySelector("[data-no-fullscreen]");
      if (note) note.hidden = false;
    });
  }

  var box = document.querySelector("[data-opens-in]");
  if (!box) return;
  var seconds = parseInt(box.dataset.opensIn, 10);
  if (!(seconds > 0) || seconds > 86400) return;      // more than a day away: no point waiting on the page
  var end = Date.now() + seconds * 1000;
  var shown = box.querySelector("[data-countdown]");
  function pad(n) { return String(n).padStart(2, "0"); }
  (function tick() {
    var left = Math.max(0, Math.round((end - Date.now()) / 1000));
    var h = Math.floor(left / 3600), m = Math.floor(left / 60) % 60, s = left % 60;
    shown.textContent = (h ? h + ":" + pad(m) : m) + ":" + pad(s);
    if (left === 0) { setTimeout(function () { location.reload(); }, Math.random() * 4000); return; }
    setTimeout(tick, 1000);
  })();
})();
