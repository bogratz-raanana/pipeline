"""The window (in Hebrew, right to left) that asks, the moment the phone is connected, whether to
transcribe the videos copied during this connection.

Runs as its own process (`python -m shiur.popup_window`) so the service never carries a GUI
loop: it writes {"timeout_s": n, "ratio": r} to stdin and reads {"transcribe": true/false} from
stdout.

"No" is the default everywhere: the No button has the focus (Enter, Escape), closing the window
means No, and no answer before the countdown ends means No.
"""

from __future__ import annotations

import json
import sys
from typing import Any, Callable


def run_connection_window(
    timeout_s: float, ratio: float, on_ready: Callable[[dict[str, Any]], None] | None = None
) -> bool:
    """Show the window; True only if the owner pressed the Yes button. `on_ready` lets a test press buttons."""
    import tkinter as tk
    from tkinter import ttk

    answer = {"yes": False}
    root = tk.Tk()
    root.title("האייפון חובר")
    root.attributes("-topmost", True)
    root.resizable(False, False)
    rtl = {"anchor": "e", "justify": "right"}  # Hebrew: aligned to the right edge
    wrap = 520

    ttk.Label(root, text="האייפון חובר.\nלתמלל את הסרטונים שיועתקו בחיבור הזה?",
              font=("Segoe UI", 13, "bold"), wraplength=wrap, **rtl).pack(fill="x", padx=16, pady=(14, 6))
    minutes = 30 * ratio
    ttk.Label(
        root, wraplength=wrap, **rtl,
        text="התשובה חלה על כל סרטון שיועתק עד שתנתקו את הטלפון.\n"
             "תמלול מאפשר לחתוך אוטומטית את ההתחלה והסוף, ולהציע כותרות, פרקים וגם קטעים קצרים לפרסום. "
             "בלי תמלול תכתבו את הכותרת בעצמכם.\n"
             f"התמלול אורך בערך {ratio:.2f} מאורך הסרטון במחשב הזה: סרטון של חצי שעה, בערך {minutes:.0f} דקות.",
    ).pack(fill="x", padx=16, pady=6)

    countdown = ttk.Label(root, foreground="#555555", **rtl)
    countdown.pack(fill="x", padx=16)
    state: dict[str, Any] = {"left": int(timeout_s), "done": False, "timer": None}

    def finish(yes: bool) -> None:
        if state["done"]:
            return
        state["done"] = True
        answer["yes"] = yes
        if state["timer"] is not None:
            root.after_cancel(state["timer"])  # no countdown tick may fire on a destroyed window
        root.destroy()

    def no() -> None:
        finish(False)

    def yes() -> None:
        finish(True)

    buttons = ttk.Frame(root)
    buttons.pack(fill="x", padx=16, pady=(8, 14))
    # Right to left: "No" (the default) is the first button from the right edge.
    no_button = ttk.Button(buttons, text="לא – בלי תמלול (ברירת מחדל)", command=no)
    no_button.pack(side="right")
    ttk.Button(buttons, text="כן – לתמלל", command=yes).pack(side="right", padx=8)
    root.bind("<Return>", lambda _e: no())
    root.bind("<Escape>", lambda _e: no())
    root.protocol("WM_DELETE_WINDOW", no)

    def tick() -> None:
        if state["done"]:
            return
        if state["left"] <= 0:
            no()
            return
        countdown.config(text=f"אם לא תענו תוך {state['left']} שניות, התשובה תהיה ״לא״.")
        state["left"] -= 1
        state["timer"] = root.after(1000, tick)

    tick()
    root.update_idletasks()
    x = (root.winfo_screenwidth() - root.winfo_reqwidth()) // 2
    y = (root.winfo_screenheight() - root.winfo_reqheight()) // 3
    root.geometry(f"+{max(x, 0)}+{max(y, 0)}")
    root.lift()
    root.focus_force()
    no_button.focus_set()
    if on_ready is not None:
        root.after(200, lambda: on_ready({"root": root, "no": no, "yes": yes}))
    root.mainloop()
    return answer["yes"]


def main() -> int:
    request = json.loads(sys.stdin.read())
    sys.stdout.write(json.dumps({"transcribe": run_connection_window(float(request["timeout_s"]), float(request["ratio"]))}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
