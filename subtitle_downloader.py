#!/usr/bin/env python3
"""Local GUI app: download all subtitles for a YouTube playlist via yt-dlp."""

import threading
import tkinter as tk
from tkinter import scrolledtext, messagebox

from subtitle_engine import OUTPUT_DIR, download_playlist, find_yt_dlp


class App:
    def __init__(self, root):
        self.root = root
        root.title("Playlist Subtitle Downloader")
        root.geometry("640x420")
        root.minsize(480, 320)

        pad = {"padx": 12, "pady": 6}

        tk.Label(root, text="Playlist URL:").pack(anchor="w", **pad)
        self.url_entry = tk.Entry(root)
        self.url_entry.pack(fill="x", padx=12)

        tk.Label(
            root, text=f"Subtitles save to: {OUTPUT_DIR}/<playlist name>/"
        ).pack(anchor="w", **pad)

        fallback_frame = tk.Frame(root)
        fallback_frame.pack(fill="x", padx=12)
        tk.Label(fallback_frame, text="Auto-caption fallback language(s):").pack(
            side="left"
        )
        self.fallback_lang_entry = tk.Entry(fallback_frame, width=12)
        self.fallback_lang_entry.insert(0, "en")
        self.fallback_lang_entry.pack(side="left", padx=(6, 0))
        tk.Label(
            root,
            text="Used only for videos with no real subtitles (comma-separated, e.g. en,ar)",
            fg="gray30",
        ).pack(anchor="w", padx=12)

        self.download_btn = tk.Button(
            root, text="Download Subtitles", command=self.start_download
        )
        self.download_btn.pack(pady=8)

        self.status_var = tk.StringVar(value="Ready.")
        tk.Label(root, textvariable=self.status_var, anchor="w").pack(
            fill="x", padx=12
        )

        self.log = scrolledtext.ScrolledText(root, state="disabled", height=15)
        self.log.pack(fill="both", expand=True, padx=12, pady=(0, 12))

    def log_line(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def start_download(self):
        url = self.url_entry.get().strip()
        if not url:
            messagebox.showwarning("Missing URL", "Paste a playlist URL first.")
            return

        if not find_yt_dlp():
            messagebox.showerror(
                "yt-dlp not found",
                "Could not find yt-dlp on this machine.\n"
                "Install it with: brew install yt-dlp\n"
                "or: pip install yt-dlp",
            )
            return

        self.download_btn.configure(state="disabled")
        self.status_var.set("Downloading subtitles...")
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

        fallback_langs = self.fallback_lang_entry.get().strip() or "en"

        thread = threading.Thread(
            target=self.run_download, args=(url, fallback_langs), daemon=True
        )
        thread.start()

    def run_download(self, url, fallback_langs):
        def log(line):
            self.root.after(0, self.log_line, line)

        returncode, _converted = download_playlist(url, fallback_langs, log)
        self.root.after(0, self.on_finished, returncode)

    def on_finished(self, returncode):
        self.download_btn.configure(state="normal")
        if returncode == 0:
            self.status_var.set(f"Done. Saved to {OUTPUT_DIR}")
        else:
            self.status_var.set("Failed. See log above for details.")


if __name__ == "__main__":
    root = tk.Tk()
    App(root)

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
    root.mainloop()
