import json
import queue
import socket
import threading
import tkinter as tk
from tkinter import ttk, messagebox

PORT = 5555
MAX_MESSAGE = 2000


# ============================================================
# SERVER: built-in socket + threading only
# ============================================================

class ChatServer:
    def __init__(self, host="0.0.0.0", port=PORT):
        self.host = host
        self.port = port
        self.server_socket = None
        self.clients = {}       # client socket -> {"name": str, "lock": Lock}
        self.history = {}       # sorted (name, name) -> list of messages
        self.lock = threading.RLock()
        self.running = False

    def start(self):
        self.server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server_socket.bind((self.host, self.port))
        self.server_socket.listen()
        self.running = True
        threading.Thread(target=self._accept_loop, daemon=True).start()

    def _send(self, sock, data):
        payload = (json.dumps(data, ensure_ascii=False) + "\n").encode("utf-8")
        with self.lock:
            info = self.clients.get(sock)
            send_lock = info["send_lock"] if info else None
        if send_lock is None:
            return False
        try:
            with send_lock:
                sock.sendall(payload)
            return True
        except OSError:
            return False

    def _broadcast_users(self):
        with self.lock:
            users = [
                {"name": info["name"]}
                for info in self.clients.values()
            ]
            sockets = list(self.clients.keys())
        packet = {"type": "users", "users": users}
        for sock in sockets:
            self._send(sock, packet)

    def _accept_loop(self):
        while self.running:
            try:
                sock, address = self.server_socket.accept()
                threading.Thread(
                    target=self._client_loop,
                    args=(sock, address),
                    daemon=True
                ).start()
            except OSError:
                break

    def _client_loop(self, sock, address):
        file = None
        username = None
        try:
            file = sock.makefile("r", encoding="utf-8", newline="\n")

            # First packet must identify the user.
            first = file.readline()
            if not first:
                return
            hello = json.loads(first)
            if hello.get("type") != "join":
                return

            username = " ".join(str(hello.get("name", "")).split())[:32]
            if not username:
                return

            with self.lock:
                # Names are unique while connected, ignoring case.
                if any(
                    info["name"].casefold() == username.casefold()
                    for info in self.clients.values()
                ):
                    self._send_unregistered(sock, {"type": "error",
                        "message": "That username is already online. Choose another name."})
                    return
                self.clients[sock] = {
                    "name": username,
                    "send_lock": threading.Lock()
                }

            self._send(sock, {"type": "welcome", "name": username})
            self._broadcast_users()
            print(f"{username} connected from {address[0]}")

            for line in file:
                if not line:
                    break
                try:
                    data = json.loads(line)
                except (json.JSONDecodeError, TypeError):
                    continue
                if not isinstance(data, dict):
                    continue

                action = data.get("type")

                if action == "chat_open":
                    target = data.get("target")
                    if not isinstance(target, str) or target == username:
                        continue
                    pair = tuple(sorted((username, target), key=str.casefold))
                    with self.lock:
                        messages = list(self.history.get(pair, []))
                        online = any(
                            info["name"].casefold() == target.casefold()
                            for info in self.clients.values()
                        )
                    self._send(sock, {
                        "type": "history",
                        "with": target,
                        "messages": messages,
                        "online": online
                    })

                elif action == "chat_send":
                    target = data.get("target")
                    text = data.get("text")
                    if not isinstance(target, str) or not isinstance(text, str):
                        continue
                    text = text.strip()
                    if not text or len(text) > MAX_MESSAGE or target.casefold() == username.casefold():
                        continue

                    with self.lock:
                        target_sock = next(
                            (s for s, info in self.clients.items()
                             if info["name"].casefold() == target.casefold()),
                            None
                        )
                        if target_sock is None:
                            self._send(sock, {
                                "type": "error",
                                "message": f"{target} is offline. Messages are delivered only to online users."
                            })
                            continue

                        from datetime import datetime
                        message = {
                            "from": username,
                            "text": text,
                            "time": datetime.now().strftime("%H:%M")
                        }
                        pair = tuple(sorted((username, target), key=str.casefold))
                        messages = self.history.setdefault(pair, [])
                        messages.append(message)
                        del messages[:-200]

                    packet = {
                        "type": "chat_message",
                        "from": username,
                        "to": target,
                        "message": message
                    }
                    self._send(sock, packet)
                    self._send(target_sock, packet)

        except (OSError, json.JSONDecodeError):
            pass
        finally:
            if file:
                try:
                    file.close()
                except OSError:
                    pass
            with self.lock:
                info = self.clients.pop(sock, None)
            try:
                sock.close()
            except OSError:
                pass
            if info:
                print(f"{info['name']} disconnected")
                self._broadcast_users()

    @staticmethod
    def _send_unregistered(sock, data):
        try:
            sock.sendall((json.dumps(data) + "\n").encode("utf-8"))
        except OSError:
            pass

    def stop(self):
        self.running = False
        try:
            if self.server_socket:
                self.server_socket.close()
        except OSError:
            pass
        with self.lock:
            sockets = list(self.clients.keys())
            self.clients.clear()
        for sock in sockets:
            try:
                sock.close()
            except OSError:
                pass


# ============================================================
# CLIENT + TKINTER INTERFACE
# ============================================================

class Secure ChatApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Secure Chat")
        self.root.geometry("940x650")
        self.root.minsize(700, 500)
        self.root.configure(bg="#080f1d")

        self.bg = "#080f1d"
        self.panel = "#142238"
        self.panel2 = "#1d304b"
        self.text = "#f4f7fb"
        self.muted = "#9aabc2"
        self.accent = "#647ff1"
        self.green = "#35d49a"

        self.server = None
        self.sock = None
        self.reader_thread = None
        self.send_lock = threading.Lock()
        self.events = queue.Queue()
        self.username = ""
        self.active_user = None
        self.online_users = []
        self.unread = {}
        self.connected = False

        self._build_login()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(100, self._process_events)

    def _label(self, parent, text, size=11, color=None, bold=False):
        return tk.Label(
            parent, text=text, bg=parent.cget("bg"),
            fg=color or self.text,
            font=("Segoe UI", size, "bold" if bold else "normal")
        )

    def _build_login(self):
        self.login_frame = tk.Frame(self.root, bg=self.bg)
        self.login_frame.pack(fill="both", expand=True)

        card = tk.Frame(self.login_frame, bg=self.panel, padx=32, pady=30)
        card.place(relx=0.5, rely=0.5, anchor="center")

        tk.Label(card, text="V", bg=self.accent, fg="white",
                 font=("Segoe UI", 20, "bold"), width=3, height=1).pack(anchor="w")
        tk.Label(card, text="Secure Chat", bg=self.panel, fg=self.text,
                 font=("Segoe UI", 25, "bold")).pack(anchor="w", pady=(15, 4))
        tk.Label(card, text="Real-time private messaging over your network",
                 bg=self.panel, fg=self.muted,
                 font=("Segoe UI", 10)).pack(anchor="w", pady=(0, 22))

        tk.Label(card, text="Display name", bg=self.panel, fg=self.muted).pack(anchor="w")
        self.name_entry = tk.Entry(card, width=34, font=("Segoe UI", 12),
                                   bg="#0c1729", fg="white", insertbackground="white",
                                   relief="flat")
        self.name_entry.pack(fill="x", ipady=10, pady=(6, 16))
        self.name_entry.insert(0, "Guest")

        tk.Label(card, text="Connection mode", bg=self.panel, fg=self.muted).pack(anchor="w")
        self.mode = tk.StringVar(value="Host a chat server on this computer")
        self.mode_box = ttk.Combobox(
            card, textvariable=self.mode, state="readonly", width=38,
            values=[
                "Host a chat server on this computer",
                "Connect to an existing server"
            ]
        )
        self.mode_box.pack(fill="x", ipady=5, pady=(6, 15))
        self.mode_box.bind("<<ComboboxSelected>>", self._mode_changed)

        self.host_label = tk.Label(card, text="Server IP address (for client mode)",
                                   bg=self.panel, fg=self.muted)
        self.host_entry = tk.Entry(card, width=34, font=("Segoe UI", 11),
                                   bg="#0c1729", fg="white",
                                   insertbackground="white", relief="flat")
        self.host_entry.insert(0, "127.0.0.1")

        self.join_button = tk.Button(
            card, text="Join Secure Chat", command=self.join,
            bg=self.accent, fg="white", activebackground="#536ce2",
            activeforeground="white", relief="flat",
            font=("Segoe UI", 11, "bold"), padx=18, pady=11, cursor="hand2"
        )
        self.join_button.pack(fill="x", pady=(20, 8))

        self.login_status = tk.Label(card, text="Choose a name and join.",
                                     bg=self.panel, fg=self.muted,
                                     font=("Segoe UI", 9), wraplength=330)
        self.login_status.pack(anchor="w")

        self._mode_changed()

    def _mode_changed(self, event=None):
        if self.mode.get().startswith("Connect"):
            self.host_label.pack(anchor="w")
            self.host_entry.pack(fill="x", ipady=9, pady=(6, 0))
        else:
            self.host_label.pack_forget()
            self.host_entry.pack_forget()

    def join(self):
        name = " ".join(self.name_entry.get().split())[:32]
        if not name:
            messagebox.showwarning("Name required", "Please enter a display name.")
            return

        self.username = name
        self.join_button.config(state="disabled")
        self.login_status.config(text="Connecting...")

        try:
            if self.mode.get().startswith("Host"):
                self.server = ChatServer()
                self.server.start()
                host = "127.0.0.1"
                self.login_status.config(
                    text=f"Server started on port {PORT}. Other devices can connect using this computer's LAN IP."
                )
            else:
                host = self.host_entry.get().strip()
                if not host:
                    raise ValueError("Enter the server computer's IP address.")

            self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.sock.settimeout(8)
            self.sock.connect((host, PORT))
            self.sock.settimeout(None)
            self._send({
                "type": "join",
                "name": self.username
            })

            self.connected = True
            self.reader_thread = threading.Thread(target=self._receive_loop, daemon=True)
            self.reader_thread.start()
            self._build_chat()

        except Exception as exc:
            if self.sock:
                try:
                    self.sock.close()
                except OSError:
                    pass
                self.sock = None
            if self.server:
                self.server.stop()
                self.server = None
            self.join_button.config(state="normal")
            self.login_status.config(text=f"Connection failed: {exc}")

    def _send(self, data):
        if not self.sock:
            return False
        try:
            payload = (json.dumps(data, ensure_ascii=False) + "\n").encode("utf-8")
            with self.send_lock:
                self.sock.sendall(payload)
            return True
        except OSError:
            self.events.put({"type": "disconnected"})
            return False

    def _receive_loop(self):
        buffer = b""
        try:
            while True:
                chunk = self.sock.recv(4096)
                if not chunk:
                    break
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    if not line:
                        continue
                    try:
                        data = json.loads(line.decode("utf-8"))
                        self.events.put(data)
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        continue
        except OSError:
            pass
        finally:
            self.events.put({"type": "disconnected"})

    def _build_chat(self):
        self.login_frame.destroy()

        outer = tk.Frame(self.root, bg=self.bg, padx=18, pady=16)
        outer.pack(fill="both", expand=True)

        header = tk.Frame(outer, bg=self.bg)
        header.pack(fill="x", pady=(0, 16))

        tk.Label(header, text="Secure Chat", bg=self.bg, fg=self.text,
                 font=("Segoe UI", 22, "bold")).pack(side="left")
        tk.Label(header, text="CHAT", bg=self.bg, fg="#9db3ff",
                 font=("Segoe UI", 10, "bold")).pack(side="left", padx=10, pady=(8, 0))
        self.connection_label = tk.Label(header, text="● Connected",
                                         bg=self.bg, fg=self.green,
                                         font=("Segoe UI", 10))
        self.connection_label.pack(side="right", pady=8)

        body = tk.Frame(outer, bg=self.bg)
        body.pack(fill="both", expand=True)

        sidebar = tk.Frame(body, bg=self.panel, width=255, padx=14, pady=15)
        sidebar.pack(side="left", fill="y", padx=(0, 14))
        sidebar.pack_propagate(False)

        tk.Label(sidebar, text="PEOPLE ONLINE", bg=self.panel, fg=self.muted,
                 font=("Segoe UI", 10, "bold")).pack(anchor="w")
        self.count_label = tk.Label(sidebar, text="0 online", bg=self.panel,
                                    fg=self.green, font=("Segoe UI", 9))
        self.count_label.pack(anchor="w", pady=(5, 13))

        self.users_list = tk.Frame(sidebar, bg=self.panel)
        self.users_list.pack(fill="both", expand=True)

        chat = tk.Frame(body, bg=self.panel)
        chat.pack(side="left", fill="both", expand=True)

        chat_header = tk.Frame(chat, bg=self.panel2, padx=17, pady=14)
        chat_header.pack(fill="x")
        self.chat_title = tk.Label(chat_header, text="Welcome to Secure Chat",
                                   bg=self.panel2, fg=self.text,
                                   font=("Segoe UI", 13, "bold"))
        self.chat_title.pack(anchor="w")
        self.chat_subtitle = tk.Label(chat_header, text="Select someone to start chatting",
                                      bg=self.panel2, fg=self.muted,
                                      font=("Segoe UI", 9))
        self.chat_subtitle.pack(anchor="w", pady=(3, 0))

        self.messages = tk.Frame(chat, bg="#0d192b", padx=16, pady=14)
        self.messages.pack(fill="both", expand=True)

        self.message_canvas = tk.Canvas(self.messages, bg="#0d192b",
                                        highlightthickness=0)
        scrollbar = ttk.Scrollbar(self.messages, orient="vertical",
                                  command=self.message_canvas.yview)
        self.message_inner = tk.Frame(self.message_canvas, bg="#0d192b")
        self.message_inner.bind(
            "<Configure>",
            lambda e: self.message_canvas.configure(
                scrollregion=self.message_canvas.bbox("all")
            )
        )
        self.message_canvas.create_window((0, 0), window=self.message_inner,
                                          anchor="nw", tags="inner")
        self.message_canvas.configure(yscrollcommand=scrollbar.set)
        self.message_canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self.message_canvas.bind(
            "<Configure>",
            lambda e: self.message_canvas.itemconfigure("inner", width=e.width)
        )

        compose = tk.Frame(chat, bg=self.panel2, padx=12, pady=12)
        compose.pack(fill="x")
        self.message_entry = tk.Entry(
            compose, bg="#0c1729", fg="white", insertbackground="white",
            relief="flat", font=("Segoe UI", 11), state="disabled"
        )
        self.message_entry.pack(side="left", fill="x", expand=True, ipady=11, padx=(0, 9))
        self.message_entry.bind("<Return>", lambda e: self.send_message())

        self.send_button = tk.Button(
            compose, text="Send", command=self.send_message,
            bg=self.accent, fg="white", relief="flat",
            font=("Segoe UI", 10, "bold"), padx=18, pady=9,
            state="disabled", cursor="hand2"
        )
        self.send_button.pack(side="right")

        self.toast_label = tk.Label(self.root, text="", bg="#263852",
                                    fg="white", padx=16, pady=9)
        self._render_users()

    def _render_users(self):
        if not hasattr(self, "users_list"):
            return
        for child in self.users_list.winfo_children():
            child.destroy()

        others = [u for u in self.online_users
                  if u.get("name", "").casefold() != self.username.casefold()]
        self.count_label.config(text=f"{len(self.online_users)} online")

        if not others:
            tk.Label(self.users_list, text="No other users online yet.",
                     bg=self.panel, fg=self.muted, wraplength=210,
                     justify="left").pack(anchor="w", pady=8)
            return

        for user in others:
            name = user.get("name", "Guest")
            row = tk.Frame(self.users_list, bg=self.panel2, padx=9, pady=9)
            row.pack(fill="x", pady=4)

            label = tk.Label(row, text="●  " + name, bg=self.panel2,
                             fg=self.text, font=("Segoe UI", 9, "bold"))
            label.pack(side="left", fill="x", expand=True)

            unread = self.unread.get(name.casefold(), 0)
            button = tk.Button(
                row, text=f"Chat ({unread})" if unread else "Chat",
                bg=self.accent, fg="white", relief="flat",
                font=("Segoe UI", 8, "bold"), padx=8, pady=5,
                command=lambda n=name: self.open_chat(n)
            )
            button.pack(side="right")

    def open_chat(self, name):
        self.active_user = name
        self.unread[name.casefold()] = 0
        self._render_users()
        self.chat_title.config(text=name)
        self.chat_subtitle.config(text="Private one-to-one conversation")
        self.message_entry.config(state="normal")
        self.send_button.config(state="normal")
        self.message_entry.focus_set()
        self._clear_messages("Loading conversation...")
        self._send({"type": "chat_open", "target": name})

    def _clear_messages(self, note=None):
        for child in self.message_inner.winfo_children():
            child.destroy()
        if note:
            tk.Label(self.message_inner, text=note, bg="#0d192b",
                     fg=self.muted, font=("Segoe UI", 10)).pack(pady=20)

    def _show_message(self, message):
        if not hasattr(self, "message_inner"):
            return
        # Remove the initial empty/loading note.
        for child in list(self.message_inner.winfo_children()):
            if isinstance(child, tk.Label) and child.cget("text") in (
                "Loading conversation...", "Start your conversation!"
            ):
                child.destroy()

        mine = message.get("from", "").casefold() == self.username.casefold()
        row = tk.Frame(self.message_inner, bg="#0d192b")
        row.pack(fill="x", pady=5)

        bubble_bg = self.accent if mine else "#263852"
        anchor = "e" if mine else "w"
        bubble = tk.Frame(row, bg=bubble_bg, padx=11, pady=8)
        bubble.pack(anchor=anchor, padx=(55, 0) if mine else (0, 55))

        tk.Label(bubble, text=message.get("text", ""), bg=bubble_bg,
                 fg="white", justify="left", wraplength=420,
                 font=("Segoe UI", 10)).pack(anchor="w")
        tk.Label(bubble, text=message.get("time", ""), bg=bubble_bg,
                 fg="#e0e6f5", font=("Segoe UI", 8)).pack(anchor="e", pady=(4, 0))

        self.message_canvas.update_idletasks()
        self.message_canvas.yview_moveto(1.0)

    def _render_history(self, messages):
        self._clear_messages()
        if not messages:
            self._clear_messages("Start your conversation!")
            return
        for message in messages:
            self._show_message(message)

    def send_message(self):
        if not self.active_user:
            return
        text = self.message_entry.get().strip()
        if not text:
            return
        if len(text) > MAX_MESSAGE:
            messagebox.showwarning("Message too long", f"Messages must be {MAX_MESSAGE} characters or fewer.")
            return
        if self._send({
            "type": "chat_send",
            "target": self.active_user,
            "text": text
        }):
            self.message_entry.delete(0, "end")

    def _notify(self, text):
        if not hasattr(self, "toast_label"):
            return
        self.toast_label.config(text=text)
        self.toast_label.place(relx=0.5, rely=0.96, anchor="s")
        self.root.after(2800, self.toast_label.place_forget)

    def _process_events(self):
        try:
            while True:
                data = self.events.get_nowait()
                kind = data.get("type")

                if kind == "welcome":
                    pass

                elif kind == "users":
                    self.online_users = data.get("users", [])
                    self._render_users()

                elif kind == "history":
                    if (self.active_user and
                            self.active_user.casefold() == data.get("with", "").casefold()):
                        self._render_history(data.get("messages", []))
                        if not data.get("online", True):
                            self.chat_subtitle.config(text="Conversation history · user offline")

                elif kind == "chat_message":
                    message = data.get("message", {})
                    other = (data.get("to") if
                             data.get("from", "").casefold() == self.username.casefold()
                             else data.get("from"))
                    if self.active_user and other and self.active_user.casefold() == other.casefold():
                        self._show_message(message)
                    elif message.get("from", "").casefold() != self.username.casefold():
                        key = str(other).casefold()
                        self.unread[key] = self.unread.get(key, 0) + 1
                        self._render_users()
                        self._notify(f"New message from {other}")

                elif kind == "error":
                    self._notify(data.get("message", "An error occurred."))

                elif kind == "disconnected":
                    self.connected = False
                    if hasattr(self, "connection_label"):
                        self.connection_label.config(text="● Disconnected", fg="#ff647c")
                    self.message_entry.config(state="disabled") if hasattr(self, "message_entry") else None
                    self.send_button.config(state="disabled") if hasattr(self, "send_button") else None

        except queue.Empty:
            pass

        self.root.after(100, self._process_events)

    def close(self):
        self.connected = False
        try:
            if self.sock:
                self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            if self.sock:
                self.sock.close()
        except OSError:
            pass
        if self.server:
            self.server.stop()
        self.root.destroy()


def main():
    root = tk.Tk()
    Secure ChatApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
