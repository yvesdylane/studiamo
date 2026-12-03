/* Results page (studio/exam_results.html): watch or listen to a student live.

   WATCH / LISTEN / BOTH asks the student's exam page for its camera and/or
   microphone (ExamLiveService.request). The exam page answers with a
   connection description; this page answers back, and the picture and sound
   then go straight from the student's browser to this one (WebRTC).
   The page does not reload by itself while the viewer is open. */
(function () {
  var panel = document.getElementById("watch");
  if (!panel) return;
  var video = panel.querySelector("video"), status = panel.querySelector("[data-status]"), title = document.getElementById("watch-title");
  var csrf = (document.querySelector('[name="csrf_token"]') || {}).value || "";
  var ice = [];
  try { ice = JSON.parse(panel.dataset.ice || "[]"); } catch (e) { ice = []; }
  var cur = null;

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
        say(tr("The connection failed: the networks do not allow a direct link. A TURN server (WEBRTC_ICE_SERVERS) fixes this."));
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
      if (cur.id) post(stateUrl(cur.id) + "/stop", {}).catch(function () {});
      if (cur.pc) cur.pc.close();
    }
    cur = null;
    video.srcObject = null;
    video.controls = false;
    panel.hidden = true;
    if (window.liveWatching) {
      window.liveWatching = false;
      if (window.resultsStamp) window.resultsStamp();
    }
  }
  window.addEventListener("pagehide", function () { if (cur && cur.id) navigator.sendBeacon && navigator.sendBeacon(stateUrl(cur.id) + "/stop", (function () { var f = new FormData(); f.append("csrf_token", csrf); return f; })()); });
})();
