/* Opening the camera and microphone, and saying exactly why it failed (#86).

   window.camCheck.open(constraints) -> Promise of a MediaStream, or rejects with
   {reason, name}: reason is one of
     in_app       the page is open inside WhatsApp, Facebook, Instagram… (they cannot use the camera)
     unsupported  this browser cannot use a camera at all (or the page is not https)
     blocked      the browser was told to always block the camera for this site
     denied       the student said no this time
     no_device    no camera or microphone on this device
     in_use       another app (or tab) is using the camera
     failed       anything else
   window.camCheck.help(reason) -> {text, steps: [..]} in the page's language.
   window.camCheck.event(reason) -> the exam event to report (av_blocked…).
   window.camCheck.showHelp(box, reason) fills a box with the help and, inside
   an app's browser, buttons to open the page in Chrome or copy its link. */
(function () {
  "use strict";
  var t = window.tr || function (s) { return s; };
  var UA = navigator.userAgent || "";

  function inApp() {
    return /FBAN|FBAV|FB_IAB|Instagram|WhatsApp|Line\/|Snapchat|TikTok|musical_ly|Twitter|MicroMessenger|GSA\//.test(UA)
      || (/Android/.test(UA) && /; wv\)/.test(UA));
  }
  function supported() {
    return !!(window.isSecureContext !== false && navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
  }
  function permission(name) {          // "granted" | "denied" | "prompt" | null (unknown)
    try {
      if (!navigator.permissions || !navigator.permissions.query) return Promise.resolve(null);
      return navigator.permissions.query({ name: name }).then(function (p) { return p.state; }, function () { return null; });
    } catch (e) { return Promise.resolve(null); }
  }
  function reasonOf(err, before, quick) {
    var name = (err && err.name) || "";
    if (name === "NotAllowedError" || name === "PermissionDeniedError" || name === "SecurityError") {
      // refused with no question asked (or in a blink): the site is blocked in the browser's settings
      return (before === "denied" || quick) ? "blocked" : "denied";
    }
    if (name === "NotFoundError" || name === "DevicesNotFoundError" || name === "OverconstrainedError") return "no_device";
    if (name === "NotReadableError" || name === "TrackStartError" || name === "AbortError") return "in_use";
    return "failed";
  }
  function open(constraints) {
    if (inApp()) return Promise.reject({ reason: "in_app", name: "in_app" });
    if (!supported()) return Promise.reject({ reason: "unsupported", name: "unsupported" });
    var wantsVideo = !!constraints.video;
    return permission(wantsVideo ? "camera" : "microphone").then(function (before) {
      var asked = Date.now();
      return navigator.mediaDevices.getUserMedia(constraints).catch(function (err) {
        throw { reason: reasonOf(err, before, Date.now() - asked < 250), name: (err && err.name) || String(err) };
      });
    });
  }
  function isAndroid() { return /Android/.test(UA); }
  function isIOS() { return /iPhone|iPad|iPod/.test(UA) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1); }

  function help(reason) {
    switch (reason) {
      case "in_app":
        return { text: t("This page is open inside another app (WhatsApp, Facebook…), which cannot use the camera."),
                 steps: [t("Open it in Chrome: tap the ⋮ menu, then “Open in Chrome” (or “Open in browser”)."),
                         t("Or copy the link below and paste it in Chrome.")] };
      case "unsupported":
        return { text: t("This browser cannot use the camera here."),
                 steps: [t("Use a recent Chrome, Firefox, Edge or Safari."), t("Make sure the address starts with https://.")] };
      case "blocked":
        if (isAndroid()) return { text: t("The camera is blocked for this site in your browser."),
          steps: [t("Tap the icon left of the address (a lock or sliders)."), t("Tap “Permissions”, then set Camera and Microphone to Allow."),
                  t("Reload the page and try again.")] };
        if (isIOS()) return { text: t("The camera is blocked for this site in your browser."),
          steps: [t("In Safari, tap “aA” left of the address, then “Website Settings”."), t("Set Camera and Microphone to Allow."),
                  t("Or open Settings › Safari › Camera, and choose Ask or Allow."), t("Reload the page and try again.")] };
        return { text: t("The camera is blocked for this site in your browser."),
                 steps: [t("Click the icon left of the address (a lock or sliders)."), t("Set Camera and Microphone to Allow."),
                         t("Reload the page and try again.")] };
      case "denied":
        return { text: t("You did not allow the camera or microphone."),
                 steps: [t("Press the button again and choose Allow when your browser asks.")] };
      case "no_device":
        return { text: t("No camera or microphone was found on this device."),
                 steps: [t("Use a phone or a computer with a camera."), t("On a computer, check the camera is plugged in and switched on.")] };
      case "in_use":
        return { text: t("Another app is using the camera."),
                 steps: [t("Close the other apps and browser tabs that use the camera (video calls, camera app)."), t("Then press the button again.")] };
      default:
        return { text: t("The camera and microphone could not start."),
                 steps: [t("Reload the page and try again."), t("If it still fails, restart the browser or the phone.")] };
    }
  }
  var EVENTS = { in_app: "av_in_app", unsupported: "av_unsupported", blocked: "av_blocked", denied: "av_denied",
                 no_device: "av_no_device", in_use: "av_in_use", failed: "av_failed" };

  function showHelp(box, reason) {
    var h = help(reason);
    box.textContent = "";
    var p = document.createElement("p");
    p.className = "m-0 font-semibold";
    p.textContent = h.text;
    box.appendChild(p);
    var ol = document.createElement("ol");
    ol.className = "cam-steps";
    h.steps.forEach(function (s) { var li = document.createElement("li"); li.textContent = s; ol.appendChild(li); });
    box.appendChild(ol);
    if (reason === "in_app") {
      var row = document.createElement("div");
      row.className = "row gap-[8px]";
      if (isAndroid()) {
        var chrome = document.createElement("a");
        chrome.className = "btn s";
        chrome.textContent = t("Open in Chrome");
        chrome.href = "intent://" + location.host + location.pathname + location.search + "#Intent;scheme=https;package=com.android.chrome;end";
        row.appendChild(chrome);
      }
      var copy = document.createElement("button");
      copy.type = "button";
      copy.className = "btn s o";
      copy.textContent = t("Copy the link");
      copy.addEventListener("click", function () {
        var done = function () { copy.textContent = t("Link copied"); };
        if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(location.href).then(done, function () { window.prompt(t("Copy the link"), location.href); });
        else window.prompt(t("Copy the link"), location.href);
      });
      row.appendChild(copy);
      box.appendChild(row);
    }
    box.hidden = false;
  }

  /* "Test my camera" on an exam's page, before starting (partials/cam_test.html):
     a local preview only, nothing is sent; it stops by itself after 20 s. */
  function wireTest(box) {
    var btn = box.querySelector("[data-cam-test-start]"), video = box.querySelector("video"),
        status = box.querySelector("[data-cam-test-status]"), helpBox = box.querySelector("[data-cam-test-help]");
    var stream = null, timer = null;
    function stop() {
      if (stream) stream.getTracks().forEach(function (tr_) { tr_.stop(); });
      stream = null; video.srcObject = null; video.hidden = true; clearTimeout(timer);
      btn.textContent = t("TEST MY CAMERA");
    }
    if (inApp()) showHelp(helpBox, "in_app");
    btn.addEventListener("click", function () {
      if (stream) { stop(); return; }
      helpBox.hidden = true;
      status.textContent = t("Asking your browser…");
      open({ video: { width: { ideal: 320 }, height: { ideal: 240 }, facingMode: "user" }, audio: true })
        .catch(function (e) {
          if (!e || e.reason !== "no_device") throw e;
          return open({ video: { facingMode: "user" } });
        })
        .then(function (s) {
          stream = s; video.srcObject = s; video.hidden = false;
          status.textContent = s.getAudioTracks().length ? t("Your camera and microphone work.") : t("Your camera works (no microphone found).");
          btn.textContent = t("STOP THE TEST");
          timer = setTimeout(stop, 20000);
        }, function (e) { status.textContent = ""; showHelp(helpBox, (e && e.reason) || "failed"); });
    });
    window.addEventListener("pagehide", stop);
  }
  document.querySelectorAll("[data-cam-test]").forEach(wireTest);

  window.camCheck = { open: open, inApp: inApp, supported: supported, help: help, showHelp: showHelp,
                      event: function (reason) { return EVENTS[reason] || "av_failed"; } };
})();
