/* PollBox front end. Plain JavaScript, no build step.
   All user-supplied text is inserted with textContent (via h()), never innerHTML, so poll
   questions and usernames cannot inject markup. */
(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const MAX_CHOICES = 6;

  // localStorage can throw (private mode, blocked cookies), so wrap it.
  const store = {
    get(key) { try { return localStorage.getItem(key); } catch { return null; } },
    set(key, value) { try { localStorage.setItem(key, value); } catch { /* ignore */ } },
    remove(key) { try { localStorage.removeItem(key); } catch { /* ignore */ } },
  };

  const state = {
    token: store.get("pollbox_token"),
    user: null,
    tab: "all",
    search: "",
    polls: [],
    next: null,
    viewing: new Set(), // poll ids where the person chose "View results" before voting
    selected: {}, // poll id -> chosen option id (before pressing Vote)
    requestId: 0, // guards against out-of-order responses
  };

  /* ---------- tiny helpers ---------- */
  function h(tag, props = {}, ...children) {
    const el = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (value === false || value == null) continue;
      if (key === "class") el.className = value;
      else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
      else if (value === true) el.setAttribute(key, "");
      else el.setAttribute(key, value);
    }
    for (const child of children.flat()) {
      if (child == null || child === false) continue;
      el.append(child.nodeType ? child : document.createTextNode(String(child)));
    }
    return el;
  }

  function svg(markup) {
    const wrap = document.createElement("template");
    wrap.innerHTML = markup.trim(); // static, trusted markup only
    return wrap.content.firstChild;
  }
  const tickIcon = (stroke) =>
    svg(`<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5.5 12.5l4.2 4.2L18.5 7.5" fill="none" stroke="${stroke}" stroke-width="3.4" stroke-linecap="round" stroke-linejoin="round"/></svg>`);

  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

  function timeAgo(iso) {
    const seconds = (Date.now() - new Date(iso).getTime()) / 1000;
    if (seconds < 45) return "just now";
    const rtf = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
    if (seconds < 3600) return rtf.format(-Math.round(seconds / 60), "minute");
    if (seconds < 86400) return rtf.format(-Math.round(seconds / 3600), "hour");
    if (seconds < 86400 * 30) return rtf.format(-Math.round(seconds / 86400), "day");
    return "on " + new Date(iso).toLocaleDateString("en", { day: "numeric", month: "short", year: "numeric" });
  }

  function toast(message, isError = false) {
    const el = h("div", { class: "toast" + (isError ? " error" : "") }, message);
    $("#toasts").append(el);
    setTimeout(() => el.remove(), isError ? 5000 : 3000);
  }

  /* ---------- API ---------- */
  class ApiError extends Error {
    constructor(status, message) { super(message); this.status = status; }
  }

  function errorText(data) {
    if (data == null) return "Something went wrong. Try again.";
    if (typeof data === "string") return data;
    if (Array.isArray(data)) return data.map(errorText).join(" ");
    if (data.detail) return errorText(data.detail);
    return Object.entries(data)
      .map(([field, value]) => {
        const label = field === "non_field_errors" ? "" : field.charAt(0).toUpperCase() + field.slice(1) + ": ";
        return label + errorText(value);
      })
      .join(" ");
  }

  async function api(path, { method = "GET", body } = {}) {
    const headers = { Accept: "application/json" };
    if (body) headers["Content-Type"] = "application/json";
    if (state.token) headers.Authorization = "Token " + state.token;
    let response;
    try {
      response = await fetch(path, { method, headers, body: body ? JSON.stringify(body) : undefined });
    } catch {
      throw new ApiError(0, "Can't reach the server. Check that it's running and try again.");
    }
    if (response.status === 204) return null;
    let data = null;
    try { data = await response.json(); } catch { /* non-JSON body */ }
    if (!response.ok) {
      if (response.status === 401 && state.token) {
        setSession(null, null);
        render();
        loadPolls(true);
        throw new ApiError(401, "Your session has ended. Log in again.");
      }
      throw new ApiError(response.status, errorText(data));
    }
    return data;
  }

  /* ---------- session ---------- */
  function setSession(token, user) {
    state.token = token;
    state.user = user;
    if (token) store.set("pollbox_token", token);
    else store.remove("pollbox_token");
    renderAuthBar();
  }

  function renderAuthBar() {
    const bar = $("#auth-bar");
    if (state.user) {
      bar.replaceChildren(
        h("span", { class: "whoami", title: state.user.username }, state.user.username),
        h("button", { type: "button", class: "btn", onclick: logout }, "Log out"),
      );
    } else {
      bar.replaceChildren(
        h("button", { type: "button", class: "btn", onclick: () => openAuth("login") }, "Log in"),
        h("button", { type: "button", class: "btn primary", onclick: () => openAuth("register") }, "Create account"),
      );
    }
  }

  async function logout() {
    try { await api("/api/logout/", { method: "POST" }); } catch { /* token may already be invalid */ }
    setSession(null, null);
    state.viewing.clear();
    toast("Logged out");
    await loadPolls(true);
  }

  /* ---------- polls: loading ---------- */
  async function loadPolls(reset) {
    const myRequest = ++state.requestId;
    const list = $("#poll-list");
    let url = state.next;
    if (reset) {
      const params = new URLSearchParams();
      if (state.tab === "mine") params.set("mine", "1");
      if (state.search) params.set("search", state.search);
      url = "/api/polls/?" + params;
    }
    if (reset && state.tab === "mine" && !state.user) {
      state.polls = [];
      state.next = null;
      render();
      return;
    }
    list.setAttribute("aria-busy", "true");
    try {
      const page = await api(url);
      if (myRequest !== state.requestId) return; // a newer request replaced this one
      const fresh = page.results;
      state.polls = reset ? fresh : state.polls.concat(fresh);
      state.next = page.next ? page.next.replace(/^https?:\/\/[^/]+/, "") : null;
      if (reset) render();
      else appendPolls(fresh);
    } catch (error) {
      if (myRequest !== state.requestId) return;
      if (reset) {
        $("#poll-list").replaceChildren(
          h("div", { class: "empty" }, h("strong", {}, "Couldn't load polls"), error.message,
            h("div", {}, h("button", { type: "button", class: "btn", onclick: () => loadPolls(true) }, "Try again"))),
        );
      } else toast(error.message, true);
    } finally {
      if (myRequest === state.requestId) list.setAttribute("aria-busy", "false");
      updateMoreButton();
    }
  }

  function updateMoreButton() { $("#more-btn").hidden = !state.next; }

  /* ---------- polls: rendering ---------- */
  function render() {
    renderAuthBar();
    document.querySelectorAll(".tab").forEach((tab) =>
      tab.setAttribute("aria-pressed", String(tab.dataset.tab === state.tab)));

    const list = $("#poll-list");
    if (state.tab === "mine" && !state.user) {
      list.replaceChildren(h("div", { class: "empty" },
        h("strong", {}, "Log in to see your polls"), "Polls you create will show up here.",
        h("div", {}, h("button", { type: "button", class: "btn primary", onclick: () => openAuth("login") }, "Log in"))));
    } else if (!state.polls.length) {
      const message = state.search
        ? [h("strong", {}, `No polls match “${state.search}”`), "Try a different word."]
        : state.tab === "mine"
          ? [h("strong", {}, "You haven't created a poll yet"), "Type a question in the box above to ask your first one."]
          : [h("strong", {}, "No polls yet"), "Be the first: type a question in the box above."];
      list.replaceChildren(h("div", { class: "empty" }, message));
    } else {
      list.replaceChildren(...state.polls.map(renderPoll));
    }
    updateMoreButton();
  }

  function appendPolls(polls) {
    $("#poll-list").append(...polls.map(renderPoll));
  }

  function replacePoll(updated) {
    const index = state.polls.findIndex((p) => p.id === updated.id);
    if (index === -1) return;
    state.polls[index] = updated;
    const old = document.querySelector(`.poll[data-id="${updated.id}"]`);
    if (old) old.replaceWith(renderPoll(updated));
  }

  function removePoll(id) {
    state.polls = state.polls.filter((p) => p.id !== id);
    render();
  }

  function renderPoll(poll) {
    const canVote = poll.is_open && poll.my_choice == null;
    const showResults = !canVote || state.viewing.has(poll.id);
    return h("article", { class: "poll", "data-id": poll.id, "aria-labelledby": `q-${poll.id}` },
      h("div", { class: "poll-top" },
        h("span", { class: "chip " + (poll.is_open ? "open" : "closed") }, poll.is_open ? "Open" : "Closed"),
        poll.is_owner ? ownerActions(poll) : null),
      h("h2", { class: "question", id: `q-${poll.id}` }, poll.question),
      h("p", { class: "byline" }, `Asked by ${poll.created_by} ${timeAgo(poll.created_at)}`),
      showResults ? resultsView(poll, canVote) : voteView(poll),
    );
  }

  function ownerActions(poll) {
    return h("div", { class: "owner-actions" },
      h("button", { type: "button", class: "link-btn", onclick: (e) => toggleOpen(poll, e.currentTarget) },
        poll.is_open ? "Close poll" : "Reopen poll"),
      h("button", { type: "button", class: "link-btn danger", onclick: (e) => deletePoll(poll, e.currentTarget) }, "Delete"),
    );
  }

  function voteView(poll) {
    const voteButton = h("button", { type: "submit", class: "btn primary", disabled: state.selected[poll.id] == null }, "Vote");
    const options = poll.choices.map((choice) =>
      h("label", { class: "option" },
        h("input", {
          type: "radio", name: `poll-${poll.id}`, value: choice.id,
          checked: state.selected[poll.id] === choice.id,
          onchange: () => { state.selected[poll.id] = choice.id; voteButton.disabled = false; },
        }),
        h("span", { class: "box" }, tickIcon("var(--accent-ink)")),
        h("span", {}, choice.text)));

    return h("form", {
      onsubmit: (e) => { e.preventDefault(); submitVote(poll, voteButton); },
    },
      h("fieldset", { class: "options" }, h("legend", { class: "sr-only" }, "Choose one"), options),
      h("div", { class: "poll-foot" },
        voteButton,
        h("button", { type: "button", class: "btn", onclick: () => { state.viewing.add(poll.id); replacePoll(poll); } }, "View results"),
        h("span", { class: "total" }, poll.total_votes ? plural(poll.total_votes, "vote") : "No votes yet")),
    );
  }

  function resultsView(poll, canVote) {
    const top = Math.max(0, ...poll.choices.map((c) => c.votes));
    const rows = poll.choices.map((choice) => {
      const lead = top > 0 && choice.votes === top;
      const mine = poll.my_choice === choice.id;
      const fill = h("i", { class: lead ? "lead" : "" });
      fill.style.setProperty("--w", `${choice.percent}%`);
      return h("li", {},
        h("div", { class: "row-head" },
          h("span", { class: "row-label" },
            mine ? h("span", { class: "mine-mark", title: "Your vote" }, tickIcon("currentColor"), h("span", { class: "sr-only" }, "Your vote: ")) : null,
            choice.text),
          h("span", { class: "row-pct" }, `${Math.round(choice.percent)}%`),
          h("span", { class: "row-count" }, plural(choice.votes, "vote"))),
        h("div", { class: "bar", role: "img", "aria-label": `${choice.text}: ${choice.percent}%` }, fill));
    });
    return h("div", {},
      h("ul", { class: "results" }, rows),
      h("div", { class: "poll-foot" },
        canVote ? h("button", { type: "button", class: "btn", onclick: () => { state.viewing.delete(poll.id); replacePoll(poll); } }, "Back to voting") : null,
        h("span", { class: "total" }, poll.total_votes ? plural(poll.total_votes, "vote") + " in total" : "No votes yet")));
  }

  /* ---------- poll actions ---------- */
  async function busy(button, task) {
    button.disabled = true;
    try { return await task(); } finally { button.disabled = false; }
  }

  function submitVote(poll, button) {
    if (!state.user) return openAuth("login", "Log in to cast your vote.", () => submitVote(poll, button));
    return busy(button, async () => {
      try {
        const updated = await api(`/api/polls/${poll.id}/vote/`, { method: "POST", body: { choice: state.selected[poll.id] } });
        delete state.selected[poll.id];
        state.viewing.delete(poll.id);
        replacePoll(updated);
        toast("Vote recorded");
      } catch (error) { toast(error.message, true); }
    });
  }

  function toggleOpen(poll, button) {
    return busy(button, async () => {
      try {
        const updated = await api(`/api/polls/${poll.id}/`, { method: "PATCH", body: { is_open: !poll.is_open } });
        replacePoll(updated);
        toast(updated.is_open ? "Poll reopened" : "Poll closed");
      } catch (error) { toast(error.message, true); }
    });
  }

  function deletePoll(poll, button) {
    if (!confirm("Delete this poll and all of its votes? This can't be undone.")) return;
    return busy(button, async () => {
      try {
        await api(`/api/polls/${poll.id}/`, { method: "DELETE" });
        removePoll(poll.id);
        toast("Poll deleted");
      } catch (error) { toast(error.message, true); }
    });
  }

  /* ---------- dialogs ---------- */
  document.querySelectorAll("dialog").forEach((dialog) => {
    dialog.addEventListener("click", (e) => { if (e.target === dialog) dialog.close(); }); // click on backdrop
    dialog.querySelectorAll("[data-close]").forEach((b) => b.addEventListener("click", () => dialog.close()));
  });

  /* auth dialog */
  const authDialog = $("#auth-dialog");
  let authMode = "login";
  let afterAuth = null;

  function setAuthMode(mode) {
    authMode = mode;
    const login = mode === "login";
    $("#auth-title").textContent = login ? "Log in" : "Create account";
    $("#auth-submit").textContent = login ? "Log in" : "Create account";
    $("#auth-switch").textContent = login ? "Need an account? Create one" : "Have an account? Log in";
    $("#auth-pass").autocomplete = login ? "current-password" : "new-password";
    $("#auth-hint").hidden = login;
    $("#auth-error").hidden = true;
  }

  function openAuth(mode, note, then) {
    afterAuth = then || null;
    setAuthMode(mode);
    const noteEl = $("#auth-note");
    noteEl.hidden = !note;
    noteEl.textContent = note || "";
    $("#auth-form").reset();
    authDialog.showModal();
    $("#auth-user").focus();
  }

  $("#auth-switch").addEventListener("click", () => setAuthMode(authMode === "login" ? "register" : "login"));

  $("#auth-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errorEl = $("#auth-error");
    const username = $("#auth-user").value.trim();
    const password = $("#auth-pass").value;
    const fail = (message) => { errorEl.textContent = message; errorEl.hidden = false; };
    if (!username || !password) return fail("Enter a username and password.");
    errorEl.hidden = true;
    await busy($("#auth-submit"), async () => {
      try {
        const data = await api(authMode === "login" ? "/api/login/" : "/api/register/", {
          method: "POST", body: { username, password },
        });
        setSession(data.token, data.user);
        authDialog.close();
        toast(authMode === "login" ? "Logged in" : "Account created");
        await loadPolls(true);
        const next = afterAuth;
        afterAuth = null;
        if (next) next();
      } catch (error) { fail(error.message); }
    });
  });

  /* create-poll dialog */
  const createDialog = $("#create-dialog");

  function addChoiceRow(value = "") {
    const list = $("#choice-list");
    if (list.children.length >= MAX_CHOICES) return;
    const row = h("div", { class: "choice-row" },
      h("input", { type: "text", maxlength: "100", "aria-label": `Choice ${list.children.length + 1}`, value }),
      h("button", { type: "button", class: "icon-btn", "aria-label": "Remove this choice", onclick: () => { row.remove(); syncChoiceRows(); } },
        svg('<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/></svg>')));
    list.append(row);
    syncChoiceRows();
  }

  function syncChoiceRows() {
    const rows = [...$("#choice-list").children];
    rows.forEach((row, i) => {
      $("input", row).setAttribute("aria-label", `Choice ${i + 1}`);
      $("button", row).hidden = rows.length <= 2; // always keep at least two
    });
    $("#add-choice").hidden = rows.length >= MAX_CHOICES;
  }

  function openCreate(question = "") {
    $("#create-form").reset();
    $("#create-error").hidden = true;
    $("#choice-list").replaceChildren();
    addChoiceRow();
    addChoiceRow();
    $("#create-q").value = question;
    createDialog.showModal();
    ($("#create-q").value ? $("#choice-list input") : $("#create-q")).focus();
  }

  $("#add-choice").addEventListener("click", () => {
    addChoiceRow();
    const inputs = $("#choice-list").querySelectorAll("input");
    inputs[inputs.length - 1].focus();
  });

  $("#create-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const errorEl = $("#create-error");
    const fail = (message) => { errorEl.textContent = message; errorEl.hidden = false; };
    const question = $("#create-q").value.trim();
    const choices = [...$("#choice-list").querySelectorAll("input")].map((i) => i.value.trim());
    if (!question) return fail("Enter a question.");
    if (choices.some((c) => !c)) return fail("Fill in every choice, or remove the empty ones.");
    errorEl.hidden = true;
    await busy($("#create-submit"), async () => {
      try {
        await api("/api/polls/", { method: "POST", body: { question, choices } });
        createDialog.close();
        toast("Poll created");
        state.tab = "all";
        state.search = "";
        $("#search").value = "";
        await loadPolls(true);
      } catch (error) { fail(error.message); }
    });
  });

  /* composer: type a question, press Enter */
  $("#composer").addEventListener("submit", (e) => {
    e.preventDefault();
    const question = $("#composer-q").value.trim();
    const start = () => { $("#composer-q").value = ""; openCreate(question); };
    if (!state.user) return openAuth("login", "Log in to create a poll.", start);
    start();
  });

  /* ---------- toolbar ---------- */
  document.querySelectorAll(".tab").forEach((tab) =>
    tab.addEventListener("click", () => {
      if (state.tab === tab.dataset.tab) return;
      state.tab = tab.dataset.tab;
      loadPolls(true);
    }));

  let searchTimer;
  $("#search").addEventListener("input", (e) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => { state.search = e.target.value.trim(); loadPolls(true); }, 300);
  });

  $("#more-btn").addEventListener("click", (e) => busy(e.currentTarget, () => loadPolls(false)));

  $("#theme-btn").addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    store.set("pollbox_theme", next);
  });

  /* ---------- start ---------- */
  async function start() {
    if (state.token) {
      try { state.user = await api("/api/me/"); } catch { /* api() already cleared an invalid token */ }
    }
    renderAuthBar();
    await loadPolls(true);
  }
  start();
})();
