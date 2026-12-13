/* Exam page, the live parts (tests/take.html, on exams only):

   - the time left comes from the server every few seconds, so a wrong clock on
     the device changes nothing;
   - the answers are saved as they change, so a late or interrupted exam is
     graded on what was saved in time;
   - when the lecturer ends the attempt from the results page, the page says so
     and closes;
   - live watching: the camera and microphone are allowed once, before the exam
     starts, and stay off. When the lecturer presses WATCH / LISTEN, the page
     turns on what was asked, sends it straight to the lecturer (WebRTC), and
     shows a red sign until it stops.

   Server side: AttemptService.save_exam_draft / exam_live_status, ExamLiveService. */
(function () {
  var form = document.getElementById("take");
  if (!form || !form.dataset.liveStatus) return;
  var csrf = (form.querySelector('[name="csrf_token"]') || {}).value || "";
  var ice = [];
  try { ice = JSON.parse(form.dataset.ice || "[]"); } catch (e) { ice = []; }
  var media = navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.RTCPeerConnection;
  var gone = false;

  function post(url, data) {
    var body = data instanceof FormData ? data : new FormData();
    if (!(data instanceof FormData)) for (var k in data) body.append(k, data[k]);
    if (!body.has("csrf_token")) body.append("csrf_token", csrf);
    return fetch(url, { method: "POST", body: body, credentials: "same-origin", headers: { "X-CSRF-Token": csrf } })
      .then(function (r) { return r.json().catch(function () { return {}; }).then(function (d) { d._status = r.status; return d; }); });
  }
  function report(event) {
    if (form.dataset.guardUrl) post(form.dataset.guardUrl, { event: event }).catch(function () {});
  }
  function sync(d) {
    if (typeof d.remaining === "number" && window.examTimer) window.examTimer.sync(d.remaining);
  }

  /* ------------------------------------------------------------ saving */
  var dirty = false, saving = false, lastSave = 0, closed = false;
  form.addEventListener("input", function () { dirty = true; });
  form.addEventListener("change", function () { dirty = true; });
  function save() {
    if (gone || saving || closed || !dirty) return;
    saving = true; dirty = false;
    var body = new FormData(form);
    body.delete("auto_submit");
    post(form.dataset.liveSave, body).then(function (d) {
      sync(d);
      if (d._status === 409) return ended(false);
      if (d.saved === false) closed = true;        // past the time: what was saved before stays
      else if (d._status !== 200) dirty = true;
    }, function () { dirty = true; })              // offline for a moment: try again
      .then(function () { saving = false; lastSave = Date.now(); });
  }
  setInterval(function () { if (dirty && Date.now() - lastSave > 4000) save(); }, 1000);

  /* -------------------------------------------- time left, ended, watching */
  var fast = false;
  function check() {
    if (gone) return;
    fetch(form.dataset.liveStatus, { credentials: "same-origin", cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d.status && d.status !== "in_progress") return ended(d.by_lecturer);
        sync(d);
        handleAv(d.av);
      })
      .catch(function () {})
      .then(function () { if (!gone) setTimeout(check, fast ? 1500 : 8000); });
  }
  setTimeout(check, 1500);

  function ended(byLecturer) {
    if (gone) return;
    gone = true;
    stopAv();
    if (window.examGuard) window.examGuard.release();
    var box = document.getElementById("live-end");
    box.querySelector("[data-text]").textContent = byLecturer
      ? tr("Your lecturer ended your exam. It was graded on the answers saved until then.")
      : tr("Your exam is already submitted.");
    box.hidden = false;
    setTimeout(function () { location.reload(); }, 3000);
  }

  /* ------------------------------------------- allowing camera and mic first */
  function stopTracks(stream) { if (stream) stream.getTracks().forEach(function (t) { t.stop(); }); }
  var gate = document.getElementById("guard-gate");
  var step = gate && gate.querySelector("[data-av-step]");
  var start = gate && gate.querySelector("[data-gate-start]");
  if (step && !start.hidden) {      // (hidden: this device cannot take the exam at all)
    var allow = step.querySelector("[data-av-allow]"), text = step.querySelector("[data-av-text]");
    var finish = function (message, problem) {
      text.textContent = message;
      if (problem) text.className = "alert mb-[12px]";
      allow.hidden = true;
      start.hidden = false;
      start.focus();
    };
    var helpBox = step.querySelector("[data-av-help]");
    var cam = window.camCheck;
    var trouble = function (reason) {      // say exactly what is wrong and how to fix it (#86); the exam can still start
      report(cam.event(reason));
      text.hidden = true;
      cam.showHelp(helpBox, reason);
      allow.disabled = false;
      allow.textContent = tr("TRY AGAIN");
      allow.hidden = reason === "in_app" || reason === "unsupported" || reason === "no_device";
      start.hidden = false;
    };
    start.hidden = true;
    step.hidden = false;
    if (cam.inApp()) trouble("in_app");
    else if (!media) trouble("unsupported");
    allow.addEventListener("click", function () {
      allow.disabled = true;
      cam.open({ video: true, audio: true })
        .catch(function (e) {   // no camera (or no microphone) on this device: allow the other one
          if (!e || e.reason !== "no_device") throw e;
          return cam.open({ audio: true }).catch(function () { return cam.open({ video: true }); });
        })
        .then(function (stream) {
          stopTracks(stream);
          helpBox.hidden = true;
          text.hidden = false;
          finish(tr("Thank you. The camera and microphone are off; your lecturer may turn them on during the exam."));
        }, function (e) { trouble((e && e.reason) || "failed"); });
    });
  }

  /* ------------------------------------------------------ live watching */
  var av = null, seen = {};
  var onAir = document.getElementById("on-air");
  function sign(kind) {
    onAir.hidden = !kind;
    if (kind) onAir.textContent = "● " + (kind === "video" ? tr("Your lecturer is watching you (camera on)")
      : kind === "audio" ? tr("Your lecturer is listening (microphone on)")
      : tr("Your lecturer is watching and listening (camera and microphone on)"));
  }
  function avUrl(id) { return form.dataset.liveAv.replace(/\/av\/0$/, "/av/" + id); }
  function handleAv(info) {
    fast = !!info;
    if (!info) { stopAv(); return; }
    if (av && av.id !== info.id) stopAv();
    if (!av) { if (info.status === "requested" && !seen[info.id]) startAv(info); return; }
    if (info.status === "answered" && info.answer && !av.answered && av.pc) {
      av.answered = true;
      av.pc.setRemoteDescription({ type: "answer", sdp: info.answer }).catch(function (e) { failAv(av, "answer: " + e); });
    }
  }
  function startAv(info) {
    seen[info.id] = true;
    var cur = av = { id: info.id, kind: info.kind };
    if (!media) { failAv(cur, "unsupported", "unsupported"); return; }
    var constraints = { video: info.kind !== "audio" ? { width: { ideal: 640 }, height: { ideal: 480 }, facingMode: "user" } : false,
                        audio: info.kind !== "video" };
    var asked = window.camCheck.open(constraints).catch(function (e) { throw { name: "cam:" + ((e && e.reason) || "failed"), reason: e && e.reason }; });
    if (window.examGuard && window.examGuard.pause) asked = window.examGuard.pause(asked);
    asked.then(function (stream) {
      if (av !== cur) { stopTracks(stream); return; }
      cur.stream = stream;
      sign(info.kind);
      var pc = cur.pc = new RTCPeerConnection({ iceServers: ice });
      stream.getTracks().forEach(function (t) { pc.addTrack(t, stream); });
      pc.addEventListener("connectionstatechange", function () {
        if (pc.connectionState === "failed" && av === cur) failAv(cur, "connection failed");
      });
      return pc.createOffer()
        .then(function (offer) { return pc.setLocalDescription(offer); })
        .then(function () { return gathered(pc); })
        .then(function () {
          if (av !== cur) return;
          return post(avUrl(cur.id), { action: "offer", sdp: pc.localDescription.sdp }).then(function (d) {
            if (d._status !== 200 && av === cur) stopAv();
          });
        });
    }).catch(function (e) { if (av === cur) failAv(cur, (e && (e.name || e.message)) || String(e), e && e.reason); });
  }
  function gathered(pc) {   // send one complete description: wait for the network candidates (3 s at most)
    return new Promise(function (done) {
      if (pc.iceGatheringState === "complete") return done();
      var timer = setTimeout(done, 3000);
      pc.addEventListener("icegatheringstatechange", function () {
        if (pc.iceGatheringState === "complete") { clearTimeout(timer); done(); }
      });
    });
  }
  function failAv(cur, note, reason) {
    post(avUrl(cur.id), { action: "fail", note: String(note).slice(0, 190) }).catch(function () {});
    report(reason ? window.camCheck.event(reason) : "av_failed");
    if (av === cur) stopAv();
  }
  function stopAv() {
    if (!av) return;
    if (av.pc) av.pc.close();
    stopTracks(av.stream);
    av = null;
    sign(null);
  }
  window.addEventListener("pagehide", stopAv);
})();
