(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  let token = "",
    bots = [],
    selected = null,
    editing = null,
    offset = 0,
    epoch = 0;
  let operator = false;
  const notice = (text) => {
    $("notice").textContent = text;
  };
  async function api(path = "", method = "GET", data) {
    const res = await fetch("/api/bots" + path, {
      method,
      headers: {
        Authorization: "Bearer " + token,
        "Content-Type": "application/json",
      },
      body: data === undefined ? undefined : JSON.stringify(data),
      cache: "no-store",
    });
    const payload = res.status === 204 ? null : await res.json();
    if (!res.ok) {
      const detail = payload?.detail;
      throw Error(
        Array.isArray(detail)
          ? detail
              .map((x) => x.loc.slice(1).join(".") + " — " + x.msg)
              .join("\n")
          : detail || "Request failed.",
      );
    }
    return payload;
  }
  function busy(button, action) {
    return async () => {
      button.disabled = true;
      notice("");
      try {
        await action();
      } catch (error) {
        notice(error.message);
      } finally {
        button.disabled = false;
      }
    };
  }
  function renderNav() {
    $("bots").replaceChildren();
    for (const b of bots) {
      const el = document.createElement("button");
      el.textContent = b.name;
      el.setAttribute("aria-current", String(b.id === selected?.id));
      el.onclick = () => select(b).catch((err) => notice(err.message));
      $("bots").append(el);
    }
  }
  function draw() {
    renderNav();
    $("empty").hidden = !!selected;
    $("detail").hidden = !selected;
    if (!selected) return;
    $("name").textContent = selected.name;
    $("url").textContent = selected.website_url;
    $("crawl-state").textContent =
      selected.ingest_detail || "This website has not been indexed yet.";
    $("crawl").disabled =
      selected.ingest_state === "pending" || !$("crawl-authorized").checked;
    $("snippet").hidden = $("copy").hidden = !selected.embed_enabled;
    $("embed-status").textContent = selected.embed_enabled
      ? "Website installation enabled."
      : "Test your assistant here. Website installation unlocks after payment.";
    $("toggle-embed").hidden = !operator;
    $("toggle-embed").textContent = selected.embed_enabled
      ? "Lock installation"
      : "Unlock after payment";
    $("snippet").textContent = selected.embed_enabled
      ? `<script defer src="${location.origin}/widget.js" data-bot-id="${selected.id}" data-api-url="${location.origin}"></script>`
      : "";
  }
  async function loadBookings(reset = true) {
    if (!selected) return;
    const id = selected.id,
      seq = ++epoch,
      start = reset ? 0 : offset;
    const rows = await api(`/${id}/bookings?offset=${start}`);
    if (id !== selected?.id || seq !== epoch) return;
    const target = $("bookings");
    if (reset) target.replaceChildren();
    if (!rows.length && reset) target.textContent = "No booking requests yet.";
    for (const r of rows) {
      const item = document.createElement("div");
      item.className = "booking";
      for (const [tag, value] of [
        ["strong", r.item_or_service],
        ["div", r.preferred_datetime],
        [
          "div",
          `${r.customer_name} · ${r.customer_email} · ${r.customer_phone}`,
        ],
        ["small", `${r.status} / Webhook ${r.webhook}`],
      ]) {
        const el = document.createElement(tag);
        el.textContent = value;
        item.append(el);
      }
      target.append(item);
    }
    offset = start + rows.length;
    $("more").hidden = rows.length !== 50;
  }
  let preview;
  function closePreview() {
    if (!preview) return;
    preview.dispatchEvent(new Event("relay:close"));
    preview.remove();
    preview = null;
  }
  async function select(bot) {
    $("crawl-authorized").checked = false;
    closePreview();
    selected = bot;
    draw();
    $("bookings").replaceChildren();
    $("more").hidden = true;
    if (bot) await loadBookings();
  }
  $("sign-in").onsubmit = async (ev) => {
    ev.preventDefault();
    const signup = ev.submitter === $("signup");
    if (signup && !$("email").value.trim()) {
      notice("Enter your email and choose a password to create an account.");
      $("email").focus();
      return;
    }
    token = $("token").value.trim();
    await busy(ev.submitter, async () => {
      if ($("email").value.trim()) {
        const response = await fetch(signup ? "/api/signup" : "/api/login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            email: $("email").value.trim(),
            password: $("token").value,
          }),
        });
        const data = await response.json();
        if (!response.ok) throw Error(data.detail || "Sign-in failed.");
        if (signup && !data.access_token) {
          token = "";
          $("token").value = "";
          notice(
            "Check your inbox for a confirmation link, then return here to sign in. If you already have an account, sign in with your password.",
          );
          return;
        }
        token = data.access_token;
      }
      bots = await api();
      operator = !$("email").value.trim();
      $("login").hidden = true;
      $("logout").hidden = false;
      $("new").hidden = false;
      $("workspace").hidden = false;
      $("token").value = "";
      await select(bots[0] || null);
    })();
  };
  $("logout").onclick = () => location.reload();
  function editor(bot) {
    editing = bot;
    $("settings").reset();
    $("remove-logo").hidden = !bot?.logo_url;
    $("form-error").textContent = "";
    for (const el of $("settings").elements) {
      if (!el.name || !bot || el.name === "api_key") continue;
      el.value = Array.isArray(bot[el.name])
        ? bot[el.name].join(", ")
        : bot[el.name] || "";
    }
    $("dialog-title").textContent = bot ? "Edit assistant" : "Create assistant";
    $("key-hint").textContent = bot?.has_api_key
      ? "A key is saved. Leave blank to keep it."
      : "Optional. Leave blank to use the server key.";
    $("editor").showModal();
  }
  $("new").onclick = () => editor(null);
  $("edit").onclick = () => editor(selected);
  $("cancel").onclick = () => $("editor").close();
  $("settings").onsubmit = async (ev) => {
    ev.preventDefault();
    const data = Object.fromEntries(new FormData(ev.target));
    data.allowed_domains = data.allowed_domains
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
    data.booking_webhook_url ||= null;
    if (!data.api_key) delete data.api_key;
    $("save").disabled = true;
    $("form-error").textContent = "";
    try {
      const logo = $("logo").files[0];
      if (logo) {
        if (
          !["image/png", "image/jpeg", "image/webp", "image/gif"].includes(
            logo.type,
          ) ||
          logo.size > 250 * 1024
        )
          throw Error("Choose a PNG, JPEG, WebP or GIF up to 250 KB.");
        data.logo_url = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(reader.result);
          reader.onerror = () => reject(Error("The logo could not be read."));
          reader.readAsDataURL(logo);
        });
      } else if ($("clear-logo").checked) data.logo_url = null;
      const saved = await api(
        editing ? "/" + editing.id : "",
        editing ? "PUT" : "POST",
        data,
      );
      bots = [saved, ...bots.filter((b) => b.id !== saved.id)];
      $("editor").close();
      await select(saved);
    } catch (err) {
      ($("editor").open ? $("form-error") : $("notice")).textContent =
        err.message;
    } finally {
      $("save").disabled = false;
    }
  };
  $("crawl-authorized").onchange = () => {
    $("crawl").disabled =
      !selected ||
      selected.ingest_state === "pending" ||
      !$("crawl-authorized").checked;
  };
  $("crawl").onclick = async () => {
    if (!selected || !$("crawl-authorized").checked) return;
    const id = selected.id;
    $("crawl").disabled = true;
    try {
      await api("/" + id + "/ingest", "POST", {
        authorized: true,
        website_url: selected.website_url,
      });
      if (selected?.id === id) $("crawl-authorized").checked = false;
      const current = await api("/" + id);
      if (selected?.id === id) {
        Object.assign(selected, current);
        draw();
      }
    } catch (err) {
      notice(err.message);
      draw();
    }
  };
  let polling = false;
  setInterval(async () => {
    const id = selected?.id;
    if (!id || selected.ingest_state !== "pending" || polling) return;
    polling = true;
    try {
      const current = await api("/" + id);
      if (selected?.id === id) {
        Object.assign(selected, current);
        draw();
      }
    } catch (err) {
      notice(err.message);
    } finally {
      polling = false;
    }
  }, 3000);
  $("toggle-embed").onclick = busy($("toggle-embed"), async () => {
    const bot = selected;
    if (!bot) return;
    Object.assign(
      bot,
      await api(`/${bot.id}/embed?enabled=${!bot.embed_enabled}`, "PUT"),
    );
    draw();
  });
  $("test-chat").onclick = busy($("test-chat"), async () => {
    if (!selected) return;
    closePreview();
    notice("");
    const botId = selected.id;
    const { preview: access } = await api(`/${botId}/preview`, "POST");
    if (selected?.id !== botId) return;
    const script = document.createElement("script");
    script.src = "/widget.js";
    script.dataset.botId = selected.id;
    script.dataset.preview = "true";
    script.dataset.previewAccess = access;
    script.addEventListener("relay:error", ({ detail }) => {
      closePreview();
      notice(
        detail === 403
          ? `Add ${location.hostname} to this bot’s Allowed domains and try again.`
          : "The chatbot preview could not load. Try again.",
      );
    });
    script.onerror = () => {
      closePreview();
      notice("The chatbot preview could not load. Try again.");
    };
    script.addEventListener("relay:dismiss", () => {
      closePreview();
      $("test-chat").focus();
    });
    preview = script;
    document.body.append(script);
  });
  $("copy").onclick = busy($("copy"), async () => {
    await navigator.clipboard.writeText($("snippet").textContent);
    notice("Embed script copied.");
  });
  $("refresh").onclick = busy($("refresh"), () => loadBookings());
  $("more").onclick = busy($("more"), () => loadBookings(false));
})();
