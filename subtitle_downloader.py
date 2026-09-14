#!/usr/bin/env python3
"""Local GUI app: queue and download subtitles for one or more YouTube
playlists via yt-dlp."""

import threading
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk

from queue_state import (
    QUEUE_STATE_PATH,
    default_queue,
    has_unfinished,
    load_queue,
    new_queue_item,
    save_queue,
)
from subtitle_engine import OUTPUT_DIR, find_yt_dlp, run_queue

LANGUAGES = [
    ("English", "en"),
    ("Arabic", "ar"),
    ("Spanish", "es"),
    ("French", "fr"),
    ("German", "de"),
    ("Portuguese", "pt"),
    ("Hindi", "hi"),
    ("Japanese", "ja"),
    ("Korean", "ko"),
    ("Russian", "ru"),
    ("Turkish", "tr"),
    ("Chinese", "zh-Hans"),
]
LANG_CODE_BY_NAME = dict(LANGUAGES)
CODE_TO_LANG_NAME = {code: name for name, code in LANGUAGES}


class App:
    def __init__(self, root):
        self.root = root
        root.title("Playlist Subtitle Downloader")
        root.geometry("700x560")
        root.minsize(560, 420)

        self.queue = load_queue(QUEUE_STATE_PATH)
        self.stop_event = threading.Event()
        self.running = False
        self.queue_thread = None

        pad = {"padx": 12, "pady": 6}

        tk.Label(root, text="Playlist URLs (one per line):").pack(anchor="w", **pad)
        self.add_text = tk.Text(root, height=4)
        self.add_text.pack(fill="x", padx=12)

        self.add_text_menu = tk.Menu(root, tearoff=0)
        self.add_text_menu.add_command(label="Paste", command=self.paste_into_add_text)
        self.add_text.bind("<Button-2>", self.show_add_text_menu)
        self.add_text.bind("<Button-3>", self.show_add_text_menu)

        self.add_btn = tk.Button(root, text="Add to Queue", command=self.add_to_queue)
        self.add_btn.pack(pady=(4, 8))

        tk.Label(
            root, text=f"Subtitles save to: {OUTPUT_DIR}/<playlist name>/"
        ).pack(anchor="w", **pad)

        lang_frame = tk.Frame(root)
        lang_frame.pack(fill="x", padx=12)
        tk.Label(lang_frame, text="Auto-caption fallback language:").pack(side="left")
        saved_lang_code = self.queue.get("fallback_lang", "en")
        self.lang_var = tk.StringVar(
            value=CODE_TO_LANG_NAME.get(saved_lang_code, "English")
        )
        self.lang_combo = ttk.Combobox(
            lang_frame,
            textvariable=self.lang_var,
            values=[name for name, _code in LANGUAGES],
            state="readonly",
            width=15,
        )
        self.lang_combo.pack(side="left", padx=(6, 0))
        tk.Label(
            root,
            text="Used only for videos with no real subtitles.",
            fg="gray30",
        ).pack(anchor="w", padx=12)

        tk.Label(root, text="Queue:").pack(anchor="w", **pad)
        self.queue_tree = ttk.Treeview(
            root, columns=("status",), show="tree headings", height=6
        )
        self.queue_tree.heading("#0", text="Playlist URL")
        self.queue_tree.heading("status", text="Status")
        self.queue_tree.column("status", width=110, anchor="center")
        self.queue_tree.pack(fill="x", padx=12)

        self.queue_menu = tk.Menu(root, tearoff=0)
        self.queue_menu.add_command(
            label="Remove from Queue", command=self.remove_selected_items
        )
        self.queue_tree.bind("<Button-2>", self.show_queue_menu)
        self.queue_tree.bind("<Button-3>", self.show_queue_menu)
        self.queue_tree.bind("<Delete>", self.remove_selected_items)
        self.queue_tree.bind("<BackSpace>", self.remove_selected_items)

        btn_frame = tk.Frame(root)
        btn_frame.pack(pady=8)
        self.start_btn = tk.Button(
            btn_frame, text="Start Queue", command=self.start_queue
        )
        self.start_btn.pack(side="left", padx=4)
        self.stop_btn = tk.Button(
            btn_frame, text="Stop", command=self.stop_queue, state="disabled"
        )
        self.stop_btn.pack(side="left", padx=4)
        self.resume_btn = tk.Button(
            btn_frame, text="Resume", command=self.start_queue, state="disabled"
        )
        self.resume_btn.pack(side="left", padx=4)

        self.status_var = tk.StringVar(value="Ready.")
        tk.Label(root, textvariable=self.status_var, anchor="w").pack(
            fill="x", padx=12
        )

        self.log = scrolledtext.ScrolledText(root, state="disabled", height=12)
        self.log.pack(fill="both", expand=True, padx=12, pady=(0, 12))

        self.refresh_queue_view()
        self.refresh_buttons()

    def log_line(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def show_add_text_menu(self, event):
        self.add_text_menu.tk_popup(event.x_root, event.y_root)
        return "break"

    def paste_into_add_text(self):
        try:
            clip = self.root.clipboard_get()
        except tk.TclError:
            return
        self.add_text.insert(tk.INSERT, clip)

    def show_queue_menu(self, event):
        if self.running:
            return "break"
        row_id = self.queue_tree.identify_row(event.y)
        if row_id and row_id not in self.queue_tree.selection():
            self.queue_tree.selection_set(row_id)
        if self.queue_tree.selection():
            self.queue_menu.tk_popup(event.x_root, event.y_root)
        return "break"

    def remove_selected_items(self, event=None):
        if self.running:
            return
        selected_ids = set(self.queue_tree.selection())
        if not selected_ids:
            return
        self.queue["items"] = [
            item for item in self.queue["items"] if item["id"] not in selected_ids
        ]
        save_queue(QUEUE_STATE_PATH, self.queue)
        self.refresh_queue_view()

    def refresh_queue_view(self):
        for row in self.queue_tree.get_children():
            self.queue_tree.delete(row)
        for item in self.queue["items"]:
            label = item["title"] or item["url"]
            self.queue_tree.insert(
                "", "end", iid=item["id"], text=label, values=(item["status"],)
            )

    def refresh_buttons(self):
        self.start_btn.configure(state="disabled" if self.running else "normal")
        self.stop_btn.configure(state="normal" if self.running else "disabled")
        self.add_btn.configure(state="disabled" if self.running else "normal")
        can_resume = (
            not self.running and self.queue.get("queue_status") == "stopped"
        )
        self.resume_btn.configure(state="normal" if can_resume else "disabled")

    def add_to_queue(self):
        raw = self.add_text.get("1.0", "end")
        existing_urls = {item["url"] for item in self.queue["items"]}
        added = 0
        for line in raw.splitlines():
            url = line.strip()
            if not url or url in existing_urls:
                continue
            self.queue["items"].append(new_queue_item(url))
            existing_urls.add(url)
            added += 1
        if added:
            save_queue(QUEUE_STATE_PATH, self.queue)
            self.refresh_queue_view()
            self.add_text.delete("1.0", "end")
        else:
            messagebox.showinfo(
                "Nothing added", "Paste at least one new playlist URL."
            )

    def start_queue(self):
        if self.running:
            return
        if not self.queue["items"]:
            messagebox.showwarning(
                "Empty queue", "Add at least one playlist URL first."
            )
            return
        if not find_yt_dlp():
            messagebox.showerror(
                "yt-dlp not found",
                "Could not find yt-dlp on this machine.\n"
                "Install it with: brew install yt-dlp\n"
                "or: pip install yt-dlp",
            )
            return

        self.queue["fallback_lang"] = LANG_CODE_BY_NAME[self.lang_var.get()]
        self.stop_event.clear()
        self.running = True
        self.status_var.set("Downloading subtitles...")
        self.refresh_buttons()

        self.queue_thread = threading.Thread(target=self.run_queue_thread, daemon=True)
        self.queue_thread.start()

    def stop_queue(self):
        self.stop_event.set()
        self.status_var.set("Stopping...")

    def run_queue_thread(self):
        def log(line):
            self.root.after(0, self.log_line, line)

        def on_item_update(item):
            self.root.after(0, self.handle_item_update, dict(item))

        try:
            run_queue(self.queue, log, self.stop_event, on_item_update, QUEUE_STATE_PATH)
        finally:
            self.root.after(0, self.on_queue_finished)

    def handle_item_update(self, item):
        if self.queue_tree.exists(item["id"]):
            label = item["title"] or item["url"]
            self.queue_tree.item(item["id"], text=label, values=(item["status"],))

    def on_queue_finished(self):
        self.running = False
        if self.queue.get("queue_status") == "stopped":
            self.status_var.set("Stopped. Click Resume to continue.")
        else:
            done = sum(1 for i in self.queue["items"] if i["status"] == "done")
            self.status_var.set(
                f"Done. {done}/{len(self.queue['items'])} playlist(s) saved to {OUTPUT_DIR}"
            )
        self.refresh_buttons()

    def on_close(self):
        if self.running:
            self.stop_event.set()
            if self.queue_thread is not None:
                self.queue_thread.join(timeout=3)
        self.root.destroy()

    def maybe_prompt_resume(self):
        if not has_unfinished(self.queue):
            return
        unfinished = [i for i in self.queue["items"] if i["status"] != "done"]
        resume = messagebox.askyesno(
            "Resume queue?",
            f"Resume previous queue of {len(unfinished)} playlist(s)?",
        )
        if resume:
            self.start_queue()
        else:
            self.queue = default_queue()
            save_queue(QUEUE_STATE_PATH, self.queue)
            self.refresh_queue_view()


if __name__ == "__main__":
    root = tk.Tk()
    app = App(root)
    root.protocol("WM_DELETE_WINDOW", app.on_close)

    def _activate_and_redraw():
        # Launching from a .command/Terminal script often leaves the Tk
        # window as a background window, which on macOS's system Tk
        # renders labels/entries in a near-invisible inactive color.
        # Force it to the front and give it real focus, then nudge its
        # size to force a repaint.
        root.lift()
        root.attributes("-topmost", True)
        root.after(200, lambda: root.attributes("-topmost", False))
        root.focus_force()
        w, h = root.winfo_width(), root.winfo_height()
        root.geometry(f"{w+1}x{h+1}")
        root.geometry(f"{w}x{h}")

    root.after(50, _activate_and_redraw)
    root.after(300, app.maybe_prompt_resume)
    root.mainloop()
