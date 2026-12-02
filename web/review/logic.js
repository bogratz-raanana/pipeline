/* The logic of the review page, with no page in it: read the lesson out of the link, turn the owner's
 * choices into the reply text, say what is still missing. Runs in the browser and in Node (tests).
 *
 * The link is  <page>#z.<payload>  where payload is JSON, raw-deflated, base64url. The part after "#"
 * never travels to the server that hosts the page: it stays in the browser.
 *
 * The reply is written in the plain Hebrew the system already understands (see shiur/approval/text.py):
 * "כותרת 2.  פלייליסט בסדר.  פרסם." and a last line with the code that ties it to this email.
 */
(function (root) {
  "use strict";

  var MAX_TITLE = 100;

  function b64urlToBytes(s) {
    var b = s.replace(/-/g, "+").replace(/_/g, "/");
    while (b.length % 4) b += "=";
    var bin = atob(b), out = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  async function inflateRaw(bytes) {
    if (typeof DecompressionStream === "undefined") throw new Error("browser");
    var stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("deflate-raw"));
    return new Uint8Array(await new Response(stream).arrayBuffer());
  }

  /** "#z.xxxx" -> the payload object, or throws an Error whose message is "empty" | "browser" | "damaged". */
  async function decodePayload(fragment) {
    var f = String(fragment || "").replace(/^#/, "");
    if (!f) throw new Error("empty");
    if (f.slice(0, 2) !== "z.") throw new Error("damaged");
    var data;
    try {
      data = JSON.parse(new TextDecoder("utf-8").decode(await inflateRaw(b64urlToBytes(f.slice(2)))));
    } catch (e) {
      throw new Error(e && e.message === "browser" ? "browser" : "damaged");
    }
    var ok = data && data.v === 1 && typeof data.code === "string" && typeof data.subject === "string" &&
      /^[0-9a-f]{32}$/.test(String(data.token || "")) && /^[^\s@<>,;:?&=]+@[^\s@<>,;:?&=]+$/.test(String(data.to || "")) &&
      Array.isArray(data.titles) && data.code;
    if (!ok) throw new Error("damaged");
    return data;
  }

  function clean(text) {
    // one line, no angle brackets, no leading/trailing spaces: what the reader of the reply can rely on
    return String(text || "").replace(/[<>]/g, "").replace(/\s+/g, " ").trim();
  }

  function note(text) {
    var t = clean(text);
    return t ? ": " + t : "";
  }

  function thumbnailAsked(payload) {
    return payload.thumbnail === "provider" || payload.thumbnail === "placeholder";
  }

  /** Items the owner has to settle before the video may go public (an item approved earlier counts). */
  function missingForPublish(payload, choices) {
    var done = {};
    (payload.approved || []).forEach(function (k) { done[k] = true; });
    var t = choices.title, p = choices.playlist, th = choices.thumbnail;
    if (t && (t.kind === "pick" || t.kind === "custom")) done.title = true;
    if (p && (p.kind === "ok" || p.kind === "other")) done.playlist = true;
    if (th && th.kind === "ok") done.thumbnail = true;
    var need = ["title", "playlist"];
    if (thumbnailAsked(payload)) need.push("thumbnail");
    return need.filter(function (k) { return !done[k]; });
  }

  var ITEM_HE = { title: "כותרת", playlist: "פלייליסט", thumbnail: "תמונה ממוזערת" };

  /** Problems that make the reply unsafe or useless: a list of Hebrew sentences (empty = fine to send). */
  function problems(payload, choices) {
    var out = [];
    var t = choices.title;
    if (t && t.kind === "custom") {
      var c = clean(t.text);
      if (!c) out.push("כתבו את הכותרת שלכם.");
      else if (c.length > MAX_TITLE) out.push("הכותרת ארוכה מדי (עד " + MAX_TITLE + " תווים).");
    }
    var p = choices.playlist;
    if (p && p.kind === "other" && !clean(p.name)) out.push("בחרו פלייליסט.");
    if (choices.publish) {
      missingForPublish(payload, choices).forEach(function (k) {
        out.push("כדי לפרסם צריך להחליט קודם על " + ITEM_HE[k] + ".");
      });
    }
    var any = Object.keys(choices).some(function (k) { return choices[k]; });
    if (!any) out.push("עדיין לא החלטתם על שום סעיף.");
    return out;
  }

  function line(kind, ok, rejectWord, choice) {
    if (!choice) return null;
    if (choice.kind === "ok") return ok;
    if (choice.kind === "reject") return rejectWord + note(choice.note);
    return null;
  }

  /** The reply, line by line, and a short summary for the page. choices has the keys
   *  title playlist description shorts trim thumbnail (each null or {kind,...}) and publish (bool). */
  function composeReply(payload, choices) {
    var lines = [], summary = [];
    var t = choices.title;
    if (t && t.kind === "pick") { lines.push("כותרת " + t.n + "."); summary.push("כותרת " + t.n); }
    else if (t && t.kind === "custom") { lines.push("כותרת משלי: " + clean(t.text)); summary.push("כותרת משלכם"); }
    else if (t && t.kind === "reject") { lines.push("כותרת לא" + note(t.note) + "."); summary.push("כותרת חדשה"); }

    var p = choices.playlist;
    if (p && p.kind === "ok") { lines.push("פלייליסט בסדר."); summary.push("פלייליסט בסדר"); }
    else if (p && p.kind === "other") { lines.push("פלייליסט אחר: " + clean(p.name) + "."); summary.push("פלייליסט אחר"); }
    else if (p && p.kind === "reject") { lines.push("פלייליסט לא" + note(p.note) + "."); summary.push("פלייליסט חדש"); }

    [["description", "תיאור בסדר.", "תיאור לא", "תיאור"],
     ["shorts", "קטעי Shorts בסדר.", "קטעי Shorts לא", "Shorts"],
     ["trim", "חיתוך בסדר.", "חיתוך לא", "חיתוך"],
     ["thumbnail", "תמונה בסדר.", "תמונה לא", "תמונה"]].forEach(function (r) {
      if (r[0] === "thumbnail" && !thumbnailAsked(payload)) return;
      var l = line(r[0], r[1], r[2], choices[r[0]]);
      if (l) {
        lines.push(l + (choices[r[0]].kind === "reject" ? "." : ""));
        summary.push(r[3] + (choices[r[0]].kind === "ok" ? " בסדר" : " לתיקון"));
      }
    });

    if (choices.publish) { lines.push("פרסם."); summary.push("לפרסם"); }
    lines.push("");
    lines.push("קוד אישור: " + payload.token);
    return { text: lines.join("\n"), summary: summary };
  }

  function mailtoHref(payload, text) {
    return "mailto:" + encodeURIComponent(payload.to).replace("%40", "@") +
      "?subject=" + encodeURIComponent(payload.subject) + "&body=" + encodeURIComponent(text);
  }

  root.ReviewLogic = {
    decodePayload: decodePayload, composeReply: composeReply, problems: problems,
    missingForPublish: missingForPublish, mailtoHref: mailtoHref, clean: clean, MAX_TITLE: MAX_TITLE,
  };
})(typeof window !== "undefined" ? window : globalThis);
