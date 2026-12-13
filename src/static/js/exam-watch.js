/* Results page (studio/exam_results.html): watch or listen to a student live.

   WATCH / LISTEN / BOTH asks the student's exam page for its camera and/or
   microphone (ExamLiveService.request). The exam page answers with a
   connection description; this page answers back, and the picture and sound
   then go straight from the student's browser to this one (WebRTC).
   CLOSE-UP (#90) needs no direct link: while it is open this page asks the
   server every second, and the student's exam page sends a photo every
   second, over the same HTTPS as the rest of the site. It works on mobile
   data and school Wi-Fi, where live video often cannot connect.

   The page does not reload by itself while the viewer is open. */
(function () {
  var panel = document.getElementById("watch");
  if (!panel) return;
  var video = panel.querySelector("video"), status = panel.querySelector("[data-status]"), title = document.getElementById("watch-title");
  var csrf = (document.querySelector('[name="csrf_token"]') || {}).value || "";
  var ice = [];
  try { ice = JSON.parse(panel.dataset.ice || "[]"); } catch (e) { ice = []; }
  var cur = null;

  var img = panel.querySelector("[data-closeup]"), tryLive = panel.querySelector("[data-try-live]");
  function focusUrl(attemptId) { return panel.dataset.focus.replace(/\/attempts\/0\/focus$/, "/attempts/" + attemptId + "/focus"); }
  function requestUrl(attemptId) { return panel.dataset.request.replace(/\/attempts\/0\/av$/, "/attempts/" + attemptId + "/av"); }
  function stateUrl(id) { return panel.dataset.state.replace(/\/av\/0$/, "/av/" + id); }
  function post(url, data) {
    var body = new FormData();
    for (var k in data) body.append(k, data[k]);
    body.append("csrf_token", csrf);
    return fetch(url, { method: "POST", body: body, credentials: "same-origin", headers: { "X-CSRF-Token": csrf } })
      .then(function (r) { return r.json().catch(function () { return {}; }); });
  }
  function say(text) { status.textContent = text; }

  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("[data-watch]");
    if (b) open(b.dataset.attempt, b.dataset.watch, b.dataset.name);
  });
  panel.querySelector("[data-stop]").addEventListener("click", function () { close(); });

  function open(attemptId, kind, name) {
    close();
    if (kind === "photos") return closeUp(attemptId, name);
    window.liveWatching = true;
    panel.hidden = false;
    video.hidden = kind === "audio";
    title.textContent = (kind === "video" ? tr("Watching %(name)s", { name: name })
      : kind === "audio" ? tr("Listening to %(name)s", { name: name }) : tr("Watching and listening to %(name)s", { name: name }));
    say(tr("Asking the student's exam page…"));
    var c = cur = { kind: kind, started: Date.now() };
    post(requestUrl(attemptId), { kind: kind }).then(function (d) {
      if (cur !== c) return;
      if (!d.id) { say(d.error || tr("Could not reach this attempt.")); return; }
      c.id = d.id;
      poll(c);
    }, function () { if (cur === c) say(tr("Could not reach the server.")); });
  }

  function poll(c) {
    if (cur !== c) return;
    fetch(stateUrl(c.id), { credentials: "same-origin", cache: "no-store" }).then(function (r) { return r.json(); }).then(function (d) {
      if (cur !== c) return;
      if (d.status === "requested") {
        if (Date.now() - c.started > 25000) say(tr("No answer yet from the student's exam page (closed, offline, or still on the start screen). Still waiting…"));
      } else if (d.status === "offered" && !c.pc) {
        say(tr("Connecting…"));
        connect(c, d.offer);
      } else if (d.status === "failed") {
        say(tr("The camera/microphone did not start on the student's device.") + (d.note ? " (" + d.note + ")" : ""));
        return finishPolling(c);
      } else if (d.status === "stopped") {
        say(tr("Stopped. (The attempt was submitted, or someone else started watching it.)"));
        return finishPolling(c);
      }
      setTimeout(function () { poll(c); }, d.status === "answered" ? 5000 : 1500);
    }).catch(function () { setTimeout(function () { poll(c); }, 3000); });
  }
  /* close-up over HTTPS (#90) */
  function closeUp(attemptId, name) {
    window.liveWatching = true;
    panel.hidden = false;
    video.hidden = true;
    img.hidden = false;
    img.removeAttribute("src");
    tryLive.hidden = !window.RTCPeerConnection;
    tryLive.onclick = function () { open(attemptId, "both", name); };
    title.textContent = tr("Close-up: %(name)s", { name: name });
    say(tr("Asking the student's exam page… (a few seconds)"));
    var c = cur = { kind: "photos", attempt: attemptId, started: Date.now(), shown: null };
    (function tick() {
      if (cur !== c) return;
      post(focusUrl(attemptId), {}).then(function (d) {
        if (cur !== c) return;
        if (d.status && d.status !== "in_progress") { say(tr("Stopped. (The attempt was submitted, or someone else started watching it.)")); return; }
        if (d.photo && d.age !== null && d.age <= 4) {
          if (d.photo !== c.shown) { img.src = d.photo; c.shown = d.photo; }
          say(tr("Close-up: a new photo every second. Works on any network."));
        } else if (Date.now() - c.started > 15000) {
          if (d.photo && d.photo !== c.shown) { img.src = d.photo; c.shown = d.photo; }
          say(tr("No new photo from the student's device (camera off, or the exam page is closed). Still asking…"));
        }
        setTimeout(tick, 1000);
      }, function () { if (cur === c) setTimeout(tick, 3000); });
    })();
  }

  function finishPolling(c) { if (c.pc) c.pc.close(); c.pc = null; video.srcObject = null; }

  function connect(c, offer) {
    var pc = c.pc = new RTCPeerConnection({ iceServers: ice });
    pc.addEventListener("track", function (e) {
      if (cur !== c) return;
      video.srcObject = e.streams[0];
      var playing = video.play();
      if (playing && playing.catch) playing.catch(function () { say(tr("Press the picture to start the sound.")); video.controls = true; });
    });
    pc.addEventListener("connectionstatechange", function () {
      if (cur !== c) return;
      if (pc.connectionState === "connected") say(c.kind === "audio" ? tr("Live: you are hearing the student.") : tr("Live."));
      else if (pc.connectionState === "failed")
        say(tr("Live video cannot connect on these networks. Use CLOSE-UP: it works on any network."));
      else if (pc.connectionState === "disconnected") say(tr("The connection dropped."));
    });
    pc.setRemoteDescription({ type: "offer", sdp: offer })
      .then(function () { return pc.createAnswer(); })
      .then(function (answer) { return pc.setLocalDescription(answer); })
      .then(function () {
        return new Promise(function (done) {
          if (pc.iceGatheringState === "complete") return done();
          var t = setTimeout(done, 3000);
          pc.addEventListener("icegatheringstatechange", function () { if (pc.iceGatheringState === "complete") { clearTimeout(t); done(); } });
        });
      })
      .then(function () { if (cur === c) return post(stateUrl(c.id) + "/answer", { sdp: pc.localDescription.sdp }); })
      .catch(function (e) { if (cur === c) say(tr("Could not connect: %(error)s", { error: String(e) })); });
  }

  function close() {
    if (cur) {
      if (cur.kind === "photos") post(focusUrl(cur.attempt), { action: "stop" }).catch(function () {});
      if (cur.id) post(stateUrl(cur.id) + "/stop", {}).catch(function () {});
      if (cur.pc) cur.pc.close();
    }
    cur = null;
    video.srcObject = null;
    video.controls = false;
    video.hidden = false;
    if (img) { img.hidden = true; img.removeAttribute("src"); }
    if (tryLive) tryLive.hidden = true;
    panel.hidden = true;
    if (window.liveWatching) {
      window.liveWatching = false;
      if (window.resultsStamp) window.resultsStamp();
    }
  }
  window.addEventListener("pagehide", function () { if (cur && cur.id) navigator.sendBeacon && navigator.sendBeacon(stateUrl(cur.id) + "/stop", (function () { var f = new FormData(); f.append("csrf_token", csrf); return f; })()); });
})();
