/* The review page: draws the lesson from the link, collects the owner's choices, and hands them back
 * as a ready-made reply email. All text from the link is put on the page as plain text, never as HTML. */
(function () {
  "use strict";
  var L = window.ReviewLogic;
  var app = document.getElementById("app");
  var P = null;
  var choices = { title: null, playlist: null, description: null, shorts: null, trim: null, thumbnail: null, publish: false };
  var trimMode = null, trimNote = "", trimAnswers = { start: null, end: null };
  var refreshers = [];
  var saveKey = null;

  var ITEM_HE = { title: "הכותרת", playlist: "הפלייליסט", thumbnail: "התמונה הממוזערת", description: "התיאור", shorts: "קטעי ה-Shorts", trim: "נקודות החיתוך" };

  // ------------------------------------------------------------------ small helpers
  function el(tag, attrs) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === "class") node.className = attrs[k];
      else if (k === "text") node.textContent = attrs[k];
      else if (k === "on") Object.keys(attrs.on).forEach(function (ev) { node.addEventListener(ev, attrs.on[ev]); });
      else if (attrs[k] !== null && attrs[k] !== undefined && attrs[k] !== false) node.setAttribute(k, attrs[k] === true ? "" : attrs[k]);
    });
    for (var i = 2; i < arguments.length; i++) {
      var c = arguments[i];
      if (c === null || c === undefined || c === false) continue;
      node.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
    }
    return node;
  }
  function safeVideoUrl(u) {
    return /^https:\/\/(www\.youtube\.com|youtu\.be)\//.test(String(u || "")) ? u : null;
  }
  function store(save) {
    try { if (save) localStorage.setItem(saveKey, JSON.stringify({ choices: choices, trimMode: trimMode, trimNote: trimNote, trimAnswers: trimAnswers })); else return JSON.parse(localStorage.getItem(saveKey) || "null"); } catch (e) { return null; }
    return null;
  }
  function changed() { store(true); refreshers.forEach(function (f) { f(); }); }

  // ------------------------------------------------------------------ choice widgets
  var uid = 0;
  function option(group, value, title, sub, checked, onPick) {
    var id = "o" + (++uid);
    var input = el("input", { type: "radio", name: group, id: id, value: value, checked: checked });
    input.addEventListener("change", function () { if (input.checked) onPick(); });
    return el("label", { class: "opt", for: id }, input, el("span", null, el("span", { class: "t", text: title }), sub ? el("div", { class: "s", text: sub }) : null));
  }
  function segOption(group, value, title, checked, onPick) {
    var id = "o" + (++uid);
    var input = el("input", { type: "radio", name: group, id: id, value: value, checked: checked });
    input.addEventListener("change", function () { if (input.checked) onPick(); });
    return el("label", { class: "opt", for: id }, input, el("span", { class: "t", text: title }));
  }
  function textArea(placeholder, value, onInput, label) {
    var t = el("textarea", { placeholder: placeholder, "aria-label": label || placeholder, rows: 3 });
    t.value = value || "";
    t.addEventListener("input", function () { onInput(t.value); });
    return t;
  }
  function card(num, title, badge) {
    var c = el("section", { class: "card" }, el("header", null, el("span", { class: "num", text: String(num) }), el("h2", { text: title }), badge ? el("span", { class: "badge", text: badge }) : null));
    return c;
  }
  function approvedBadge(item) { return (P.approved || []).indexOf(item) >= 0 ? "אושר קודם" : null; }

  // ------------------------------------------------------------------ the cards
  function titleCard(n) {
    var c = card(n, "כותרת", approvedBadge("title"));
    if (P.needs_name) c.appendChild(el("div", { class: "banner warn" }, el("b", { text: "לא זיהיתי את שם הרב המרצה" }), "הכותרות המוצעות בלי שמו. כתבו כותרת משלכם שכוללת אותו, למשל: הרב פלוני - הנושא | טועמיה."));
    var cur = choices.title || {};
    var custom = el("div", { class: "field", hidden: cur.kind !== "custom" });
    var count = el("div", { class: "count" });
    var ta = textArea("הכותרת שלכם (עד " + L.MAX_TITLE + " תווים)", cur.text, function (v) { choices.title = { kind: "custom", text: v }; setCount(); changed(); }, "כותרת משלכם");
    ta.rows = 2;
    function setCount() { var len = L.clean(ta.value).length; count.textContent = len + "/" + L.MAX_TITLE; count.className = "count" + (len > L.MAX_TITLE ? " over" : ""); }
    custom.append(ta, count); setCount();
    var reject = el("div", { class: "field", hidden: cur.kind !== "reject" });
    reject.appendChild(textArea("מה לשנות? (לא חובה)", cur.note, function (v) { choices.title = { kind: "reject", note: v }; changed(); }));
    var pick = function (i) { return function () { choices.title = { kind: "pick", n: i + 1 }; custom.hidden = true; reject.hidden = true; changed(); }; };
    P.titles.forEach(function (t, i) { c.appendChild(option("title", "p" + (i + 1), t, "כותרת " + (i + 1), cur.kind === "pick" && cur.n === i + 1, pick(i))); });
    c.appendChild(option("title", "custom", "כותרת משלי", null, cur.kind === "custom", function () { choices.title = { kind: "custom", text: ta.value }; custom.hidden = false; reject.hidden = true; changed(); }));
    c.appendChild(custom);
    c.appendChild(option("title", "reject", "אף כותרת לא מתאימה, הציעו אחרות", null, cur.kind === "reject", function () { choices.title = { kind: "reject", note: reject.querySelector("textarea").value }; custom.hidden = true; reject.hidden = false; changed(); }));
    c.appendChild(reject);
    refreshers.push(function () { c.classList.toggle("done", !!choices.title); });
    return c;
  }

  function playlistCard(n) {
    var c = card(n, "פלייליסט", approvedBadge("playlist"));
    var cur = choices.playlist || {};
    var names = {}; P.playlists.forEach(function (p) { names[p[0]] = p[1]; });
    var suggested = P.playlist_id && names[P.playlist_id] ? names[P.playlist_id] : null;
    var other = el("div", { class: "field", hidden: cur.kind !== "other" });
    var sel = el("select", { "aria-label": "פלייליסט אחר" }, el("option", { value: "", text: "בחרו פלייליסט…" }));
    P.playlists.forEach(function (p) { if (p[0] !== P.playlist_id) sel.appendChild(el("option", { value: p[1], text: p[1] })); });
    sel.value = cur.kind === "other" ? cur.name : "";
    sel.addEventListener("change", function () { choices.playlist = { kind: "other", name: sel.value }; changed(); });
    other.appendChild(sel);
    var reject = el("div", { class: "field", hidden: cur.kind !== "reject" });
    reject.appendChild(textArea("איזה פלייליסט מתאים? (לא חובה)", cur.note, function (v) { choices.playlist = { kind: "reject", note: v }; changed(); }));
    if (suggested) c.appendChild(option("playlist", "ok", suggested, "מוצע", cur.kind === "ok", function () { choices.playlist = { kind: "ok" }; other.hidden = true; reject.hidden = true; changed(); }));
    else c.appendChild(el("p", { class: "hint", text: "לא הוצע פלייליסט." }));
    c.appendChild(option("playlist", "other", "פלייליסט אחר", null, cur.kind === "other", function () { choices.playlist = { kind: "other", name: sel.value }; other.hidden = false; reject.hidden = true; changed(); }));
    c.appendChild(other);
    c.appendChild(option("playlist", "reject", "לא מתאים, הציעו אחר", null, cur.kind === "reject", function () { choices.playlist = { kind: "reject", note: reject.querySelector("textarea").value }; other.hidden = true; reject.hidden = false; changed(); }));
    c.appendChild(reject);
    refreshers.push(function () { c.classList.toggle("done", !!choices.playlist && !(choices.playlist.kind === "other" && !choices.playlist.name)); });
    return c;
  }

  /** An item with two answers: fine, or fix (with a note). `extra` adds content above the choice. */
  function reviewCard(n, item, title, extra) {
    var c = card(n, title, approvedBadge(item));
    var cur = choices[item] || {};
    if (extra) extra.forEach(function (x) { c.appendChild(x); });
    var noteBox = el("div", { class: "field", hidden: cur.kind !== "reject" });
    noteBox.appendChild(textArea("מה לתקן? (לא חובה)", cur.note, function (v) { choices[item] = { kind: "reject", note: v }; changed(); }));
    var seg = el("div", { class: "seg field" },
      segOption(item, "ok", "בסדר", cur.kind === "ok", function () { choices[item] = { kind: "ok" }; noteBox.hidden = true; changed(); }),
      segOption(item, "reject", "לתיקון", cur.kind === "reject", function () { choices[item] = { kind: "reject", note: noteBox.querySelector("textarea").value }; noteBox.hidden = false; changed(); }));
    c.appendChild(seg); c.appendChild(noteBox);
    refreshers.push(function () { c.classList.toggle("done", !!choices[item]); });
    return c;
  }

  function descriptionCard(n) {
    return reviewCard(n, "description", "תיאור", [el("details", null, el("summary", { text: "הצגת התיאור" }), el("div", { class: "text-block", text: P.description }))]);
  }

  function shortsCard(n) {
    if (!P.shorts.length) {
      var c = card(n, "קטעי Shorts"); c.appendChild(el("p", { class: "hint", text: "לא הוצעו קטעים." }));
      return c;
    }
    var rows = P.shorts.map(function (s) {
      return el("div", { class: "short" }, el("span", { class: "times", text: s.start + "–" + s.end }), s.why ? " · " + s.why : "");
    });
    return reviewCard(n, "shorts", "קטעי Shorts", rows);
  }

  function trimCard(n) {
    var c = card(n, "חיתוך", approvedBadge("trim"));
    var line = [];
    if (P.trim_start || P.trim_end) {
      line.push(el("p", null, "תחילת השיעור בסרטון: ", el("b", { class: "times", text: P.trim_start || "מההתחלה" }), " · סיומו: ", el("b", { class: "times", text: P.trim_end || "עד הסוף" })));
    } else line.push(el("p", { text: "הסרטון לא נחתך: ההתחלה והסוף נשארו כפי שהוקלטו." }));
    line.forEach(function (x) { c.appendChild(x); });
    (P.questions || []).forEach(function (q) {
      var side = q.side === "start" ? "מתחיל" : "מסתיים";
      var box = el("div", { class: "q" }, el("p", null, "לא הייתי בטוח אם השיעור " + side + " ב-", el("span", { class: "times", text: q.time }), ". לחתוך שם?"));
      var yes = trimAnswers[q.side] === true, no = trimAnswers[q.side] === false;
      box.appendChild(el("div", { class: "seg" },
        segOption("q-" + q.side, "yes", "כן, לחתוך", yes, function () { trimAnswers[q.side] = true; changed(); }),
        segOption("q-" + q.side, "no", "לא, להשאיר", no, function () { trimAnswers[q.side] = false; changed(); })));
      c.appendChild(box);
    });
    var noteBox = el("div", { class: "field", hidden: trimMode !== "reject" });
    noteBox.appendChild(textArea("מה לשנות בחיתוך? (למשל: להתחיל ב-03:20)", trimNote, function (v) { trimNote = v; changed(); }));
    c.appendChild(el("div", { class: "seg field" },
      segOption("trim", "ok", "בסדר", trimMode === "ok", function () { trimMode = "ok"; noteBox.hidden = true; changed(); }),
      segOption("trim", "reject", "לתיקון", trimMode === "reject", function () { trimMode = "reject"; noteBox.hidden = false; changed(); })));
    c.appendChild(noteBox);
    refreshers.push(function () { choices.trim = trimChoice(); c.classList.toggle("done", !!choices.trim); });
    return c;
  }

  function trimChoice() {
    var parts = [];
    (P.questions || []).forEach(function (q) {
      if (trimAnswers[q.side] === true) parts.push((q.side === "start" ? "התחלת השיעור ב-" : "סיום השיעור ב-") + q.time);
    });
    var extra = L.clean(trimNote);
    if (parts.length || trimMode === "reject") return { kind: "reject", note: parts.concat(extra ? [extra] : []).join(", ") };
    var qs = P.questions || [];
    var allAnswered = qs.length > 0 && qs.every(function (q) { return trimAnswers[q.side] === false; });
    if (trimMode === "ok" || allAnswered) return { kind: "ok" };
    return null;
  }

  function thumbnailCard(n) {
    if (P.thumbnail === "youtube") {
      var c = card(n, "תמונה ממוזערת");
      c.appendChild(el("p", { text: "התמונה תישאר זו ש-YouTube מציע בעצמו, עד שמערכת התמונות תהיה מוכנה. אין מה לאשר כאן." }));
      return c;
    }
    var extra = [el("p", { class: "hint", text: P.thumbnail === "placeholder" ? "תמונה זמנית, מצורפת למכתב המקורי." : "התמונה מצורפת למכתב המקורי." })];
    return reviewCard(n, "thumbnail", "תמונה ממוזערת", extra);
  }

  function publishCard(n) {
    var c = card(n, "פרסום");
    var input = el("input", { type: "checkbox", id: "publish", checked: !!choices.publish });
    var priv = el("p", { class: "private" });
    function text() { priv.textContent = input.checked ? "הסרטון יהפוך לציבורי ברגע שהמערכת תקרא את התשובה." : "הסרטון נשאר פרטי. אפשר לפרסם בתשובה אחרת, אחרי שתחליטו."; }
    input.addEventListener("change", function () { choices.publish = input.checked; text(); changed(); });
    c.appendChild(el("label", { class: "switch", for: "publish" }, input, el("span", { class: "track" }), el("span", { class: "t", text: "לפרסם עכשיו" })));
    text(); c.appendChild(priv);
    return c;
  }

  // ------------------------------------------------------------------ the page
  function applicable() {
    var items = ["title", "playlist"];
    if (P.shorts.length) items.push("description", "shorts"); else items.push("description");
    items.push("trim");
    if (P.thumbnail !== "youtube") items.push("thumbnail");
    return items;
  }

  function build() {
    app.textContent = "";
    var video = safeVideoUrl(P.preview_url);
    var hero = el("div", { class: "hero" },
      el("div", { class: "top" }, el("b", { text: "בית המדרש לבוגרי צבא" }), el("span", { class: "chip", text: P.code + (P.version > 1 ? " · גרסה " + P.version : "") })),
      el("h1", { text: "שיעור חדש מוכן לבדיקה" }),
      el("p", { text: "עברו על הסעיפים, ובסוף לחצו על הכפתור התחתון. נפתח מייל מוכן, שנשאר רק לשלוח." }),
      el("div", { class: "row" }, video ? el("a", { class: "btn", href: video, target: "_blank", rel: "noopener noreferrer", text: "צפייה בסרטון הפרטי" }) : null),
      el("div", { class: "progress", role: "progressbar", "aria-label": "התקדמות" }, el("i", { id: "bar" })),
      el("div", { class: "progress-label", id: "plabel" }));
    app.appendChild(hero);

    if (P.version > 1 && (P.revised || []).length) {
      var ul = el("ul"); P.revised.forEach(function (i) { ul.appendChild(el("li", { text: "הוכנה גרסה חדשה של " + (ITEM_HE[i] || i) })); });
      app.appendChild(el("div", { class: "banner" }, el("b", { text: "מה השתנה בגרסה הזו" }), ul));
    }
    if ((P.notes || []).length) {
      var nl = el("ul"); P.notes.forEach(function (t) { nl.appendChild(el("li", { text: t })); });
      app.appendChild(el("div", { class: "banner warn" }, el("b", { text: "הערות" }), nl));
    }

    var n = 1;
    app.appendChild(titleCard(n++));
    app.appendChild(playlistCard(n++));
    app.appendChild(descriptionCard(n++));
    app.appendChild(shortsCard(n++));
    app.appendChild(trimCard(n++));
    app.appendChild(thumbnailCard(n++));
    app.appendChild(publishCard(n++));

    var pre = el("pre", { class: "text-block", id: "preview" });
    app.appendChild(el("details", { class: "preview" }, el("summary", { text: "הצגת נוסח התשובה שתישלח" }), pre));

    var sum = el("div", { class: "sum", id: "sum" });
    var problems = el("div", { class: "problems", id: "problems", role: "status" });
    var send = el("a", { class: "btn primary", id: "send", href: "#", text: "פתיחת מייל לשליחה" });
    var copy = el("button", { class: "btn", type: "button", id: "copy", text: "העתקה" });
    var sent = el("div", { class: "sent", id: "sent", hidden: true, text: "נפתח מייל מוכן. נשאר ללחוץ שם על שליחה." });
    app.appendChild(el("div", { class: "bar" }, el("div", null, sum, problems, el("div", { class: "actions" }, send, copy), sent,
      el("div", { class: "to", text: "יישלח אל: " + P.to + " (מהכתובת שלכם)" }))));

    send.addEventListener("click", function () { if (send.getAttribute("aria-disabled") !== "true") sent.hidden = false; });
    copy.addEventListener("click", function () {
      var text = L.composeReply(P, choices).text;
      function done() { copy.textContent = "הועתק"; setTimeout(function () { copy.textContent = "העתקה"; }, 1600); }
      try { navigator.clipboard.writeText(text).then(done, fallback); } catch (e) { fallback(); }
      function fallback() { var t = el("textarea"); t.value = text; document.body.appendChild(t); t.select(); try { document.execCommand("copy"); done(); } catch (e) { /* the preview shows the text */ } t.remove(); }
    });

    refreshers.push(function () {
      var r = L.composeReply(P, choices), probs = L.problems(P, choices);
      var asked = applicable(), decided = asked.filter(function (k) {
        return choices[k] && !(k === "playlist" && choices.playlist.kind === "other" && !choices.playlist.name);
      }).length;
      document.getElementById("bar").style.width = Math.round(100 * decided / asked.length) + "%";
      document.getElementById("plabel").textContent = "הוחלט על " + decided + " מתוך " + asked.length + " סעיפים";
      sum.textContent = r.summary.length ? r.summary.join(" · ") : "";
      problems.textContent = probs.length ? probs[0] : "";
      pre.textContent = r.text;
      send.href = L.mailtoHref(P, r.text);
      send.setAttribute("aria-disabled", probs.length ? "true" : "false");
      copy.disabled = !!probs.length;
    });
    changed();
  }

  function message(title, text) {
    app.textContent = "";
    app.appendChild(el("div", { class: "hero empty" }, el("h1", { text: title }), el("p", { text: text })));
  }

  L.decodePayload(location.hash).then(function (data) {
    P = data;
    P.shorts = P.shorts || []; P.playlists = P.playlists || []; P.questions = P.questions || [];
    document.title = "אישור שיעור " + P.code;
    saveKey = "shiur-review:" + P.code + ":v" + P.version + ":" + P.token.slice(0, 8);  // another link, another memory
    var saved = store(false);
    if (saved && saved.choices) {
      choices = saved.choices; trimMode = saved.trimMode || null; trimNote = saved.trimNote || ""; trimAnswers = saved.trimAnswers || trimAnswers;
      choices.publish = false;  // publishing is switched on again on every visit, never remembered
    }
    build();
  }, function (err) {
    var why = err && err.message;
    if (why === "empty") message("אין כאן שיעור", "הדף נפתח בלי נתוני שיעור. פתחו אותו מהקישור שבמייל האישור.");
    else if (why === "browser") message("הדפדפן ישן מדי", "כדי לפתוח את הדף צריך דפדפן עדכני (Chrome, Safari 16.4 ומעלה, Edge או Firefox).");
    else message("הקישור פגום", "לא הצלחתי לקרוא את נתוני השיעור. פתחו את הקישור שוב מהמייל, בלי לקצר או לערוך אותו.");
  });
})();
