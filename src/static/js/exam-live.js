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
     shows a red sign until it stops;
   - photo wall (#88, only when the lecturer switched photos on): a small photo
     from the camera every few seconds, for the lecturer's wall, with a small
     self-view so the student sees what is sent.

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
        handleFocus(!!d.focus);
      })
      .catch(function () {})
      .then(function () { if (!gone) setTimeout(check, fast ? 1500 : focusing ? 3000 : 5000); });
  }
  setTimeout(check, 1500);

  function ended(byLecturer) {
    if (gone) return;
    gone = true;
    stopAv();
    stopPhotos();
    if (window.examGuard) window.examGuard.release();
    var box = document.getElementById("live-end");
    box.querySelector("[data-text]").textContent = byLecturer
      ? tr("Your lecturer ended your exam. It was graded on the answers saved until then.")
      : tr("Your exam is already submitted.");
    box.hidden = false;
    setTimeout(function () { location.reload(); }, 3000);
  }

  /* ------------------------------------- photo wall (#88) and close-up (#90) */
  var wallOn = !!form.dataset.photoEvery;                       // a photo every few seconds, all exam long
  var every = (parseInt(form.dataset.photoEvery, 10) || 12) * 1000;
  var photoStream = null, photoTimer = null, photoBox = null, photoFailed = false, focusing = false, opening = false;
  function stopPhotos() {
    clearInterval(photoTimer);
    if (photoStream) photoStream.getTracks().forEach(function (tr_) { tr_.stop(); });
    photoStream = null;
    if (photoBox) { photoBox.remove(); photoBox = null; }
  }
  function photoSign() {
    if (!photoBox) {
      photoBox = document.createElement("div");
      photoBox.className = "pself";
      photoBox.setAttribute("role", "status");
      var v = document.createElement("video");
      v.muted = true; v.playsInline = true; v.autoplay = true;
      photoBox.appendChild(v);
      photoBox.appendChild(document.createElement("span"));
      document.body.appendChild(photoBox);
    }
    var on = !!photoStream;
    photoBox.classList.toggle("off", !on || focusing);
    photoBox.lastChild.textContent = !on ? tr("Camera off")
      : focusing ? tr("Your lecturer is watching you (camera on)") : tr("Photos on");
  }
  function snap() {
    var video = photoBox && photoBox.firstChild;
    if (gone || !photoStream || !video || !video.videoWidth) return;
    var c = document.createElement("canvas");
    c.width = 320; c.height = 240;
    var w = video.videoWidth, h = video.videoHeight, side = Math.min(w, h * 4 / 3);  // crop to 4:3
    c.getContext("2d").drawImage(video, (w - side) / 2, (h - side * 3 / 4) / 2, side, side * 3 / 4, 0, 0, 320, 240);
    c.toBlob(function (blob) {
      if (!blob) return;
      var body = new FormData();
      body.append("photo", blob, "photo.jpg");
      post(form.dataset.photo, body).then(function (d) { if (d._status === 409) ended(false); }, function () {});
    }, "image/jpeg", 0.6);
  }
  function schedule() {                     // one a second during a close-up, else the wall's pace, else none
    clearInterval(photoTimer);
    if (!photoStream) return;
    if (focusing) { snap(); photoTimer = setInterval(snap, 1000); }
    else if (wallOn) photoTimer = setInterval(snap, every);
    else stopPhotos();
    if (photoStream) photoSign();
  }
  function startPhotos() {
    if (gone || photoStream || opening || !form.dataset.photo || !window.camCheck || !(wallOn || focusing)) return;
    opening = true;
    window.camCheck.open({ video: { width: { ideal: 320 }, height: { ideal: 240 }, facingMode: "user" } }).then(function (stream) {
      opening = false;
      if (gone || !(wallOn || focusing)) { stopTracks(stream); return; }
      photoStream = stream;
      photoSign();
      photoBox.firstChild.srcObject = stream;
      stream.getVideoTracks().forEach(function (tr_) {
        tr_.addEventListener("ended", function () { photoStream = null; clearInterval(photoTimer); photoSign(); setTimeout(startPhotos, 5000); });
      });
      setTimeout(schedule, 1000);
    }, function (e) {
      opening = false;
      photoSign();
      if (!photoFailed) report(window.camCheck.event((e && e.reason) || "failed"));
      photoFailed = true;
      setTimeout(startPhotos, focusing ? 8000 : 30000);   // the student may fix it (allow, close the other app)
    });
  }
  function handleFocus(on) {
    if (on === focusing) return;
    focusing = on;
    if (photoStream) schedule();
    else if (on) startPhotos();
  }
  if (wallOn) {
    var gateStart = document.querySelector("#guard-gate [data-gate-start]");
    if (gateStart) gateStart.addEventListener("click", function () { setTimeout(startPhotos, 300); });
    else setTimeout(startPhotos, 500);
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
