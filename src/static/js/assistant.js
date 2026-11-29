/* The Studio assistant (studio/assistant.html): a chat with the lecturer's own AI.
   The conversation is kept in this page (and sessionStorage) and sent back with each message. */
(function () {
  var box = document.getElementById("assistant");
  if (!box) return;
  var chat = document.getElementById("chat"), form = document.getElementById("ask"), text = document.getElementById("ask-text");
  var send = document.getElementById("ask-send"), status = document.getElementById("ask-status");
  var provider = document.getElementById("ask-provider");
  var KEY = "studiamo-assistant";
  var history = [];
  try { history = JSON.parse(sessionStorage.getItem(KEY) || "[]"); } catch (e) { history = []; }

  function save() { try { sessionStorage.setItem(KEY, JSON.stringify(history.slice(-40))); } catch (e) { /* private mode */ } }

  function bubble(role, body, actions, isError) {
    var hint = chat.querySelector(".muted"); if (hint && history.length) hint.remove();
    var d = document.createElement("div");
    d.className = "rounded-[12px] p-[14px] " + (role === "user" ? "bg-accent-soft justify-self-end max-w-[85%]" : "border-[2px] border-solid border-line");
    var who = document.createElement("strong"); who.className = "block text-[0.95rem] mb-[4px]";
    who.textContent = role === "user" ? tr("You") : tr("Assistant");
    var p = document.createElement("div"); p.className = "whitespace-pre-wrap break-words" + (isError ? " text-danger" : "");
    p.textContent = body;
    d.appendChild(who); d.appendChild(p);
    (actions || []).forEach(function (a) {
      var link = document.createElement("a"); link.className = "btn xs mt-[8px] mr-[6px]"; link.href = a.url; link.textContent = a.label + " »";
      d.appendChild(link);
    });
    chat.appendChild(d);
    d.scrollIntoView({block: "end", behavior: "smooth"});
  }

  history.forEach(function (m) { bubble(m.role, m.text, m.actions); });

  function ask(message) {
    message = message.trim(); if (!message) return;
    bubble("user", message);
    var past = history.map(function (m) { return {role: m.role, text: m.text}; });
    history.push({role: "user", text: message}); save();
    text.value = ""; send.disabled = true; status.textContent = tr("Thinking… (it can take a minute)");
    fetch(box.dataset.url, {method: "POST", credentials: "same-origin",
      headers: {"Content-Type": "application/json", "X-CSRF-Token": box.dataset.csrf},
      body: JSON.stringify({message: message, history: past, provider: provider ? provider.value : ""})})
      .then(function (r) { return r.json().catch(function () { return {error: tr("Something went wrong. Try again.")}; }); })
      .then(function (data) {
        if (data.error) {
          bubble("assistant", data.error, data.actions, true);
          history.pop();   // not answered: leave it out of the conversation
          if (data.actions && data.actions.length) history.push({role: "user", text: message}, {role: "assistant", text: data.error, actions: data.actions});
        } else {
          bubble("assistant", data.reply, data.actions);
          history.push({role: "assistant", text: data.reply, actions: data.actions});
        }
        save();
      })
      .catch(function () { history.pop(); save(); bubble("assistant", tr("Could not reach the server. Check your connection."), [], true); })
      .then(function () { send.disabled = false; status.textContent = ""; text.focus(); });
  }

  form.addEventListener("submit", function (e) { e.preventDefault(); if (!send.disabled) ask(text.value); });
  text.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); if (!send.disabled) ask(text.value); }
  });
  document.getElementById("ask-clear").addEventListener("click", function () {
    history = []; save(); location.reload();
  });
  chat.querySelectorAll(".example").forEach(function (b) {
    b.addEventListener("click", function () { text.value = b.textContent; text.focus(); });
  });
})();
