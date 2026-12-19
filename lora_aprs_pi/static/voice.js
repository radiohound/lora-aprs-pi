// The Voice tab: hold the button to talk through the headset on the Pi.
"use strict";

(() => {
  const button = $("#v-ptt");
  let held = false, id = null, beat = null;

  function show(v) {
    const talking = v.state === "talking", hearing = v.state === "hearing";
    $("#v-channel").textContent = `${v.freq_mhz.toFixed(3)} MHz · SF${v.sf} · ${v.mode === "2400ec" ? "2400 EC" : v.mode}`;
    $("#v-who").textContent = talking ? "You're on the air" : hearing ? (v.who || "Someone") : "\u00a0";
    $("#v-sub").textContent = talking ? `${v.left_s} s left` : v.state === "off" ? "Voice is off on this station."
      : !hearing && v.who ? `Last heard: ${v.who}` : "\u00a0";
    if (!held) button.textContent = hearing ? "Listen" : "Hold to talk";
    button.disabled = !held && (v.state !== "ready");
    button.classList.toggle("tx", talking);
    $("#v-note").textContent = talking ? "Stops by itself if this page loses the Pi."
      : hearing ? "The button waits until they finish." : "Talks through the headset on the Pi.";
  }

  function stop() {
    if (!held) return;
    held = false;
    clearInterval(beat);
    button.classList.remove("tx");
    button.textContent = "Hold to talk";
    if (id !== null) api("/api/voice/stop", { id }).catch(() => {});      // if this is lost, the Pi stops by itself
    id = null;
  }

  async function start() {
    if (held || button.disabled) return;
    held = true;
    button.textContent = "Release to stop";
    try {
      const r = await api("/api/voice/start", {});
      if (r.error || r.id === undefined) throw new Error(r.error || "Could not start.");
      if (!held) { await api("/api/voice/stop", { id: r.id }); return; }    // let go while we asked (or typed the password)
      id = r.id;
      button.classList.add("tx");
      beat = setInterval(async () => {
        try { if ((await api("/api/voice/keep", { id })).left_s === null) stop(); } catch (e) { stop(); }
      }, 400);
    } catch (e) {
      stop();
      $("#v-note").textContent = e.message;
    }
  }

  button.addEventListener("pointerdown", (e) => { e.preventDefault(); button.setPointerCapture(e.pointerId); start(); });
  for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) button.addEventListener(name, stop);
  button.addEventListener("contextmenu", (e) => e.preventDefault());
  window.addEventListener("blur", stop);
  document.addEventListener("visibilitychange", () => { if (document.hidden) stop(); });

  setInterval(async () => {
    if ($("#tab-voice").hidden || document.hidden) return;
    try { show(await api("/api/voice")); } catch (e) { button.disabled = !held; }
  }, 500);
})();
