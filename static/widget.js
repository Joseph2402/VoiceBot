(async function () {
  "use strict";
  const script = document.currentScript;
  const bot = script?.dataset.botId;
  if (!bot) return;
  const api = new URL(
    script.dataset.apiUrl || new URL(script.src).origin,
    document.baseURI,
  ).href.replace(/\/$/, "");
  const preview = script.dataset.preview === "true";
  const access = script.dataset.previewAccess;
  const query = access ? "?preview=" + encodeURIComponent(access) : "";
  const lifetime = new AbortController();
  if (preview)
    script.addEventListener("relay:close", () => lifetime.abort(), {
      once: true,
    });
  const key = `relay:${api}:${bot}${preview ? ":preview" : ""}`;
  let state = {};
  try {
    state = JSON.parse(localStorage.getItem(key)) || {};
  } catch {}
  const session =
    typeof state.session === "string" ? state.session : crypto.randomUUID();
  let history = Array.isArray(state.history)
    ? state.history
        .filter(
          (x) =>
            x &&
            ["assistant", "user"].includes(x.role) &&
            typeof x.content === "string",
        )
        .slice(-16)
    : [];
  let humanMode = state.humanMode === true;
  let activeChat;
  let lastReply = Number(state.lastReply) || 0;
  const persist = () => {
    try {
      localStorage.setItem(
        key,
        JSON.stringify({ session, history, lastReply, humanMode }),
      );
    } catch {}
  };
  persist();
  let cfg;
  try {
    const response = await fetch(
      `${api}/api/widget/config/${encodeURIComponent(bot)}${query}`,
      {
        credentials: "omit",
        signal: lifetime.signal,
        referrerPolicy: "origin",
      },
    );
    if (!response.ok) {
      if (preview)
        script.dispatchEvent(
          new CustomEvent("relay:error", { detail: response.status }),
        );
      return;
    }
    cfg = await response.json();
  } catch {
    if (lifetime.signal.aborted) return;
    if (preview) script.dispatchEvent(new CustomEvent("relay:error"));
    else console.warn("Website assistant configuration could not be loaded.");
    return;
  }
  if (lifetime.signal.aborted) return;
  const host = document.createElement("div");
  host.style.cssText =
    "all:initial!important;position:fixed!important;inset:auto 18px 18px auto!important;z-index:2147483600!important;display:block!important";
  document.body.append(host);
  const root = host.attachShadow({ mode: "open" });
  root.innerHTML = `<style>
  :host{--brand:#176256;--ink:#192b27;--muted:#51655e;--line:#d6dfd9;--paper:#fff;--soft:#edf3ee;--onbrand:white}
  *{box-sizing:border-box} .wrap{all:initial;font:16px/1.45 system-ui,sans-serif;color:var(--ink);direction:ltr}
  [hidden]{display:none!important}button,input{font:inherit}button{cursor:pointer}button:focus-visible,input:focus-visible,a:focus-visible{outline:3px solid var(--ink);outline-offset:2px}
  header img{width:32px;height:32px;border-radius:6px;object-fit:contain;margin-right:10px}header strong{margin-right:auto}
  .products{margin:0 0 12px}.product{display:block;border:1px solid var(--line);border-radius:12px;overflow:hidden;color:var(--ink);text-decoration:none;padding:10px;background:var(--paper)}
  .product img{display:block;width:100%;height:130px;object-fit:contain;margin-bottom:8px}
  .product-nav{display:flex;align-items:center;justify-content:space-between;margin-top:6px}.product-nav button,.voice{border:1px solid var(--line);background:var(--paper);color:var(--ink);border-radius:8px;padding:6px 9px}
  .handoff{align-self:flex-start;margin:4px 16px 8px;background:none;border:0;text-decoration:underline;color:var(--ink);padding:4px 0}
  .launch,.send{background:var(--brand);color:var(--onbrand);border:0;border-radius:30px;padding:12px 20px;font-weight:650}
  .launch{float:right;box-shadow:0 4px 18px #142c2329}.panel{width:min(375px,calc(100vw - 36px));height:min(540px,calc(100dvh - 42px));display:flex;flex-direction:column;border:1px solid var(--line);border-radius:18px;background:var(--paper);box-shadow:0 12px 40px #142c232a;overflow:hidden}
  header{display:flex;align-items:center;justify-content:space-between;padding:15px 17px;background:var(--brand);color:var(--onbrand)}header strong{overflow-wrap:anywhere}
  .close{color:inherit;background:transparent;border:0;font-size:25px;min-width:40px}.log{flex:1;overflow:auto;padding:18px;overscroll-behavior:contain}
  .msg{white-space:pre-wrap;overflow-wrap:anywhere;margin:0 20px 12px 0;padding:10px 13px;border-radius:12px;background:var(--soft)}.user{margin:0 0 12px 20px;background:var(--brand);color:var(--onbrand)}
  .msg ul{padding-left:20px;margin:4px 0}.msg a{color:inherit;text-decoration:underline}.status{font-size:14px;color:var(--muted);padding:0 16px}
  form{border-top:1px solid var(--line);padding:12px;display:flex;gap:8px}input{min-width:0;flex:1;color:var(--ink);background:var(--paper);border:1px solid var(--line);border-radius:20px;padding:8px 12px}.send{padding:8px 14px}button:disabled{opacity:.55;cursor:wait}
  </style><div class="wrap"><section class="panel" role="dialog" aria-label="Website chat" hidden><header><strong></strong><button class="close" aria-label="Close chat">×</button></header><div class="log" role="log" aria-live="polite"></div><div class="status" role="status"></div><button type="button" class="handoff">Connect to human</button><form><input aria-label="Your message" placeholder="Write a message…" maxlength="4000" required><button type="button" class="voice">Voice</button><button class="send">Send</button></form></section><button class="launch" aria-expanded="false">Chat with us</button></div>`;
  const $ = (s) => root.querySelector(s);
  if (/^#[\da-f]{6}$/i.test(cfg.brand_color)) {
    host.style.setProperty("--brand", cfg.brand_color);
    const rgb = cfg.brand_color
      .slice(1)
      .match(/../g)
      .map((x) => parseInt(x, 16) / 255)
      .map((x) => (x <= 0.04045 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4));
    host.style.setProperty(
      "--onbrand",
      rgb[0] * 0.2126 + rgb[1] * 0.7152 + rgb[2] * 0.0722 > 0.179
        ? "black"
        : "white",
    );
  }
  $("header strong").textContent = cfg.name;
  if (/^data:image\/(png|jpeg|webp|gif);base64,/i.test(cfg.logo_url || "")) {
    const logo = document.createElement("img");
    logo.src = cfg.logo_url;
    logo.alt = "";
    $("header strong").before(logo);
  }
  function showProducts(products) {
    const items = products.filter((item) =>
      /^https?:\/\//i.test(item.product_url),
    );
    if (!items.length) return;
    const section = document.createElement("section");
    section.className = "products";
    section.setAttribute("aria-label", "Products");
    section.innerHTML =
      '<a class="product" target="_blank" rel="noopener noreferrer"></a><div class="product-nav"><button type="button" aria-label="Previous product">←</button><span aria-live="polite"></span><button type="button" aria-label="Next product">→</button></div>';
    const card = section.querySelector("a"),
      [previous, next] = section.querySelectorAll("button");
    let index = 0;
    function draw() {
      const item = items[index];
      card.href = item.product_url;
      card.textContent =
        item.title +
        (item.price != null
          ? " · " + [item.currency, item.price].filter(Boolean).join(" ")
          : "");
      if (/^https:\/\//i.test(item.image_url || "")) {
        const image = document.createElement("img");
        image.src = item.image_url;
        image.alt = "";
        image.loading = "lazy";
        image.referrerPolicy = "no-referrer";
        image.onerror = () => image.remove();
        card.prepend(image);
      }
      section.querySelector("span").textContent =
        `${index + 1} of ${items.length}`;
      previous.disabled = index === 0;
      next.disabled = index === items.length - 1;
    }
    previous.onclick = () => {
      index--;
      draw();
    };
    next.onclick = () => {
      index++;
      draw();
    };
    section.querySelector(".product-nav").hidden = items.length < 2;
    draw();
    $(".log").append(section);
    $(".log").scrollTop = $(".log").scrollHeight;
  }
  function inline(parent, text) {
    const rx = /(\*\*([^*\n]+)\*\*|\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\))/gi;
    let end = 0;
    for (const m of text.matchAll(rx)) {
      parent.append(text.slice(end, m.index));
      const el = document.createElement(m[2] ? "strong" : "a");
      el.textContent = m[2] || m[3];
      if (m[4]) {
        el.href = m[4];
        el.target = "_blank";
        el.rel = "noopener noreferrer";
      }
      parent.append(el);
      end = m.index + m[0].length;
    }
    parent.append(text.slice(end));
  }
  function render(el, content) {
    el.replaceChildren();
    let list;
    for (const [index, line] of content.split("\n").entries()) {
      if (/^\s*[-*] /.test(line)) {
        if (!list) {
          list = document.createElement("ul");
          el.append(list);
        }
        const li = document.createElement("li");
        list.append(li);
        inline(li, line.replace(/^\s*[-*] /, ""));
      } else {
        if (index && !list) el.append("\n");
        list = null;
        inline(el, line);
      }
    }
    $(".log").scrollTop = $(".log").scrollHeight;
  }
  function message(role, text) {
    const el = document.createElement("div");
    el.className = "msg " + role;
    $(".log").append(el);
    render(el, text);
    return el;
  }
  message("assistant", cfg.welcome_message);
  history.forEach((h) => message(h.role, h.content));
  let stopVoice = null;
  $(".voice").onclick = async () => {
    if (stopVoice) {
      stopVoice();
      return;
    }
    let context,
      mic,
      socket,
      processor,
      ended = false,
      cursor = 0;
    const playing = new Set();
    let transcript = {};
    const clearAudio = () => {
      for (const node of playing) node.stop();
      playing.clear();
      cursor = 0;
    };
    const finish = (message = "") => {
      if (ended) return;
      ended = true;
      processor?.disconnect();
      mic?.getTracks().forEach((t) => t.stop());
      clearAudio();
      socket?.close();
      if (context) context.close().catch(() => {});
      $(".voice").textContent = "Voice";
      $(".status").textContent = message;
      stopVoice = null;
    };
    stopVoice = finish;
    $(".voice").textContent = "End voice";
    $(".status").textContent = "Connecting microphone…";
    try {
      context = new AudioContext({ sampleRate: 16000 });
      await context.resume();
      mic = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true },
      });
      if (ended) {
        mic.getTracks().forEach((t) => t.stop());
        return;
      }
      const url = new URL(
        api + "/api/widget/voice/" + encodeURIComponent(bot) + query,
      );
      url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
      url.searchParams.set("session_id", session);
      socket = new WebSocket(url);
      socket.binaryType = "arraybuffer";
      socket.onclose = (e) =>
        finish(
          e.code === 1000
            ? "Voice session ended."
            : "Voice disconnected. Check model access or try again.",
        );
      socket.onmessage = (e) => {
        if (ended) return;
        if (e.data === "ready") {
          const source = context.createMediaStreamSource(mic);
          processor = context.createScriptProcessor(2048, 1, 1);
          processor.onaudioprocess = (event) => {
            if (
              socket.readyState !== WebSocket.OPEN ||
              socket.bufferedAmount > 65536
            )
              return;
            const samples = event.inputBuffer.getChannelData(0);
            socket.send(
              Int16Array.from(
                samples,
                (x) => Math.max(-1, Math.min(1, x)) * 32767,
              ),
            );
          };
          source.connect(processor);
          processor.connect(context.destination);
          $(".status").textContent = "Listening · microphone on";
        } else if (e.data === "interrupted") {
          clearAudio();
          transcript = {};
        } else if (e.data === "turn-complete") {
          transcript = {};
        } else if (typeof e.data === "string") {
          try {
            const packet = JSON.parse(e.data);
            if (
              packet.transcript &&
              ["user", "assistant"].includes(packet.role)
            ) {
              const line = (transcript[packet.role] ||= message(
                packet.role,
                "",
              ));
              line.textContent += packet.transcript;
              $(".log").scrollTop = $(".log").scrollHeight;
            }
          } catch {}
        } else if (e.data instanceof ArrayBuffer) {
          const samples = new Int16Array(e.data);
          const buffer = context.createBuffer(1, samples.length, 24000);
          buffer.copyToChannel(
            Float32Array.from(samples, (x) => x / 32768),
            0,
          );
          const node = context.createBufferSource();
          node.buffer = buffer;
          node.connect(context.destination);
          cursor = Math.max(context.currentTime, cursor);
          node.start(cursor);
          cursor += buffer.duration;
          playing.add(node);
          node.onended = () => playing.delete(node);
        }
      };
    } catch {
      finish(
        "Voice could not start. Allow microphone access on an HTTPS page.",
      );
    }
  };

  function switchToHuman() {
    humanMode = true;
    stopVoice?.();
    $(".voice").hidden = $(".handoff").hidden = true;
    $("input").placeholder = "Write to the team…";
    $(".status").textContent =
      "Human support requested. Team replies will appear here.";
    persist();
  }
  if (humanMode) switchToHuman();

  let replyPoll,
    checkingReplies = false;
  async function checkReplies() {
    if (checkingReplies) return;
    checkingReplies = true;
    try {
      const params = new URLSearchParams({
        session_id: session,
        after: lastReply,
        include_mode: "true",
      });
      if (access) params.set("preview", access);
      const response = await fetch(
        `${api}/api/widget/replies/${encodeURIComponent(bot)}?${params}`,
        { signal: lifetime.signal, credentials: "omit" },
      );
      if (!response.ok || $(".panel").hidden || lifetime.signal.aborted) return;
      const data = await response.json();
      if (data.human && !humanMode) {
        activeChat?.abort();
        switchToHuman();
      }
      for (const reply of data.replies) {
        lastReply = reply.id;
        const content = "Team: " + reply.content;
        message("assistant", content);
        history.push({ role: "assistant", content });
      }
      history = history.slice(-16);
      persist();
    } catch {
    } finally {
      checkingReplies = false;
    }
  }
  $(".handoff").onclick = async () => {
    const input = $("input");
    const draft = input.value.trim();
    const text = draft || "The visitor requested human support.";
    $(".handoff").disabled = true;
    try {
      const response = await fetch(
        `${api}/api/widget/handoff/${encodeURIComponent(bot)}${query}`,
        {
          method: "POST",
          credentials: "omit",
          signal: lifetime.signal,
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ session_id: session, message: text }),
        },
      );
      if (!response.ok) throw Error();
      activeChat?.abort();
      if (draft) {
        message("user", draft);
        history = [...history, { role: "user", content: draft }].slice(-16);
        if (input.value.trim() === draft) input.value = "";
      }
      switchToHuman();
    } catch {
      $(".status").textContent = "Could not reach the team. Try again.";
    } finally {
      $(".handoff").disabled = false;
    }
  };
  function toggle(open) {
    if (!open && preview) {
      script.dispatchEvent(new Event("relay:dismiss"));
      return;
    }
    if (!open && stopVoice) stopVoice();
    $(".panel").hidden = !open;
    $(".launch").hidden = open;
    $(".launch").setAttribute("aria-expanded", String(open));
    (open ? $("input") : $(".launch")).focus();
    clearInterval(replyPoll);
    if (open) {
      $(".log").scrollTop = $(".log").scrollHeight;
      checkReplies();
      replyPoll = setInterval(checkReplies, 10000);
    }
  }
  if (preview) {
    lifetime.signal.addEventListener(
      "abort",
      () => {
        stopVoice?.();
        activeChat?.abort();
        clearInterval(replyPoll);
        host.remove();
      },
      { once: true },
    );
    toggle(true);
  }
  $(".launch").onclick = () => toggle(true);
  $(".close").onclick = () => toggle(false);
  root.addEventListener("keydown", (e) => {
    if (e.key === "Escape") toggle(false);
  });
  $("form").onsubmit = async (event) => {
    event.preventDefault();
    const input = $("input"),
      text = input.value.trim();
    if (!text || $(".send").disabled) return;
    const prior = history.slice(-16);
    message("user", text);
    input.value = "";
    $(".send").disabled = true;
    $(".status").textContent = humanMode ? "Sending to the team…" : "Thinking…";
    const controller = new AbortController();
    activeChat = controller;
    let reply = "",
      bubble,
      done = false;
    try {
      const res = await fetch(`${api}/api/widget/chat${query}`, {
        method: "POST",
        signal: AbortSignal.any([controller.signal, lifetime.signal]),
        credentials: "omit",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          bot_id: bot,
          session_id: session,
          message: text,
          history: prior,
        }),
      });
      if (!res.ok)
        throw Error(
          res.status === 403 && preview
            ? "This preview has expired or lost access. Close it and click Test chatbot again."
            : res.status === 403
            ? "Chat is not enabled for this website. Contact the site team for help."
            : res.status === 429
            ? "Chat is busy. Try again in a minute."
            : "Chat is unavailable. Try again later.",
        );
      const reader = res.body.getReader(),
        decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const chunk = await reader.read();
        buffer += decoder.decode(chunk.value, { stream: !chunk.done });
        let split;
        while ((split = buffer.indexOf("\n\n")) >= 0) {
          const frame = buffer.slice(0, split);
          buffer = buffer.slice(split + 2);
          if (!frame.startsWith("data:")) continue;
          const packet = JSON.parse(frame.slice(5));
          if (packet.error) throw Error(packet.error);
          if (Array.isArray(packet.products)) showProducts(packet.products);
          if (packet.text) {
            bubble ||= message("assistant", "");
            reply += packet.text;
            render(bubble, reply);
            $(".status").textContent = "";
          }
          if (packet.human) switchToHuman();
          if (packet.done) done = true;
        }
        if (chunk.done) break;
      }
      if (!done)
        throw Error("The connection closed before the reply finished.");
      history = [
        ...prior,
        { role: "user", content: text },
        ...(reply
          ? [{ role: "assistant", content: reply.slice(0, 12000) }]
          : []),
      ].slice(-16);
      persist();
    } catch (err) {
      if (controller.signal.aborted || lifetime.signal.aborted) return;
      $(".status").textContent =
        err.message || "Connection failed. Please try again.";
      if (!input.value) input.value = text;
    } finally {
      activeChat = null;
      $(".send").disabled = false;
      if (!$(".panel").hidden) input.focus();
    }
  };
})();
