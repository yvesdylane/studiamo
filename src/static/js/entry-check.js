/* Entry check before an exam (tests/entry_check.html, src/web/entry_check.py).

   1. camera and microphone: a live preview and a level bar; the microphone
      counts as working once it has heard something;
   2. the room: records data-seconds of video (MediaRecorder), shows it back,
      and sends it with the camera / mic results to data-upload;
   3. waiting: asks data-status every few seconds until the lecturer lets the
      person in (then the "go to the exam" card) or refuses (their reason, and
      the steps again).
*/
(function () {
  "use strict";
  var root = document.getElementById("entry-check");
  if (!root) return;

  var $ = function (id) { return document.getElementById(id); };
  var csrf = (root.querySelector('input[name="csrf_token"]') || {}).value || "";
  var seconds = parseInt(root.dataset.seconds || "20", 10);
  var video = $("ec-video"), level = $("ec-level"), errorBox = $("ec-error");
  var stream = null, facing = "user", camOk = false, micOk = false, audioCtx = null;
  var recorder = null, chunks = [], recorded = null, polling = null;

  function show(id, on) { $(id).hidden = !on; }
  function fail(text) { errorBox.textContent = text; errorBox.hidden = !text; }
  function setText(id, text) { $(id).textContent = text; }

  function state(name, note) {
    show("ec-wait", name === "pending");
    show("ec-in", name === "approved");
    show("ec-refused", name === "refused");
    show("ec-steps", name === "none");
    if (name === "refused") setText("ec-note", note || "");
    if (name === "pending") poll(); else stopPolling();
    if (name !== "none") stopCamera();
  }

  /* --------------------------------------------------- camera and mic */
  function stopCamera() {
    if (stream) stream.getTracks().forEach(function (t) { t.stop(); });
    stream = null;
    if (audioCtx) { audioCtx.close().catch(function () {}); audioCtx = null; }
  }

  function startCamera() {
    fail("");
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      fail(tr("This browser cannot use a camera here. Use a recent Chrome, Firefox, Edge or Safari, on a secure (https) address."));
      return;
    }
    stopCamera();
    navigator.mediaDevices.getUserMedia({
      video: { facingMode: facing, width: { ideal: 640 }, height: { ideal: 480 } },
      audio: { echoCancellation: true, noiseSuppression: false }
    }).then(function (s) {
      stream = s;
      video.srcObject = s;
      video.style.transform = facing === "user" ? "scaleX(-1)" : "";
      video.onloadedmetadata = function () {
        camOk = video.videoWidth > 0;
        setText("ec-cam", camOk ? tr("working") : tr("no picture"));
      };
      listen(s);
      $("ec-start").textContent = tr("TURN IT ON AGAIN");
      $("ec-record").disabled = false;
      $("ec-room").removeAttribute("aria-disabled");
      navigator.mediaDevices.enumerateDevices().then(function (list) {
        show("ec-flip", list.filter(function (d) { return d.kind === "videoinput"; }).length > 1);
      }).catch(function () {});
    }).catch(function (err) {
      var denied = err && (err.name === "NotAllowedError" || err.name === "SecurityError");
      fail(denied ? tr("The camera or microphone was not allowed. Allow them for this site (the icon next to the address), then press the button again.")
                  : tr("No camera or microphone was found, or another app is using it."));
      setText("ec-cam", tr("not working"));
      setText("ec-mic", tr("not working"));
    });
  }

  function listen(s) {
    var Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx || !s.getAudioTracks().length) { setText("ec-mic", tr("not working")); return; }
    audioCtx = new Ctx();
    var analyser = audioCtx.createAnalyser();
    analyser.fftSize = 512;
    audioCtx.createMediaStreamSource(s).connect(analyser);
    var data = new Uint8Array(analyser.fftSize), heard = 0;
    setText("ec-mic", tr("say something…"));
    (function tick() {
      if (!audioCtx) { level.style.width = "0"; return; }
      analyser.getByteTimeDomainData(data);
      var sum = 0;
      for (var i = 0; i < data.length; i++) { var v = (data[i] - 128) / 128; sum += v * v; }
      var rms = Math.sqrt(sum / data.length);
      level.style.width = Math.min(100, Math.round(rms * 400)) + "%";
      if (rms > 0.04 && ++heard > 8 && !micOk) { micOk = true; setText("ec-mic", tr("working")); }
      requestAnimationFrame(tick);
    })();
  }

  /* -------------------------------------------------------- the room */
  function pickType() {
    var types = ["video/webm;codecs=vp8,opus", "video/webm", "video/mp4"];
    for (var i = 0; i < types.length; i++) {
      if (window.MediaRecorder && MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(types[i])) return types[i];
    }
    return "";
  }

  function record() {
    if (!stream) return;
    if (!window.MediaRecorder) { fail(tr("This browser cannot record video. Use a recent Chrome, Firefox, Edge or Safari.")); return; }
    var type = pickType();
    chunks = [];
    try {
      recorder = new MediaRecorder(stream, type ? { mimeType: type, videoBitsPerSecond: 700000 } : {});
    } catch (e) {
      fail(tr("This browser cannot record video. Use a recent Chrome, Firefox, Edge or Safari."));
      return;
    }
    recorder.ondataavailable = function (e) { if (e.data && e.data.size) chunks.push(e.data); };
    recorder.onstop = function () {
      recorded = new Blob(chunks, { type: recorder.mimeType || type || "video/webm" });
      var play = $("ec-playback");
      play.src = URL.createObjectURL(recorded);
      show("ec-rec", false);
      show("ec-review", true);
      $("ec-record").disabled = false;
      $("ec-flip").disabled = false;
    };
    recorder.start(1000);
    $("ec-record").disabled = true;
    $("ec-flip").disabled = true;
    show("ec-review", false);
    var left = seconds, badge = $("ec-rec");
    badge.textContent = "● " + left + " s";
    show("ec-rec", true);
    var timer = setInterval(function () {
      left -= 1;
      badge.textContent = "● " + left + " s";
      if (left <= 0) { clearInterval(timer); if (recorder.state !== "inactive") recorder.stop(); }
    }, 1000);
  }

  function send() {
    if (!recorded) return;
    var d = new FormData();
    d.append("csrf_token", csrf);
    d.append("camera_ok", camOk ? "1" : "0");
    d.append("mic_ok", micOk ? "1" : "0");
    d.append("video", recorded, /mp4/.test(recorded.type) ? "room.mp4" : "room.webm");
    var xhr = new XMLHttpRequest();
    var button = $("ec-send"), progress = $("ec-progress");
    button.disabled = true;
    xhr.open("POST", root.dataset.upload);
    xhr.upload.onprogress = function (e) {
      if (e.lengthComputable) progress.textContent = tr("Sending… %(n)s%", { n: Math.round(e.loaded * 100 / e.total) });
    };
    xhr.onload = function () {
      button.disabled = false;
      var body = {};
      try { body = JSON.parse(xhr.responseText); } catch (e) {}
      if (xhr.status === 200) { progress.textContent = ""; state(body.status, body.note); }
      else progress.textContent = body.error || tr("Sending failed. Try again.");
    };
    xhr.onerror = function () { button.disabled = false; progress.textContent = tr("Sending failed. Check your connection and try again."); };
    xhr.send(d);
  }

  /* ---------------------------------------------------------- waiting */
  function poll() {
    if (polling) return;
    polling = setInterval(function () {
      fetch(root.dataset.status, { credentials: "same-origin" }).then(function (r) { return r.json(); })
        .then(function (body) { if (body.status !== "pending") state(body.status, body.note); })
        .catch(function () {});
    }, 4000);
  }
  function stopPolling() { if (polling) { clearInterval(polling); polling = null; } }

  $("ec-start").addEventListener("click", startCamera);
  $("ec-flip").addEventListener("click", function () { facing = facing === "user" ? "environment" : "user"; startCamera(); });
  $("ec-record").addEventListener("click", record);
  $("ec-retake").addEventListener("click", record);
  $("ec-send").addEventListener("click", send);
  $("ec-again").addEventListener("click", function () { show("ec-refused", false); show("ec-steps", true); });
  window.addEventListener("pagehide", stopCamera);

  if (root.dataset.state === "pending") poll();
})();
