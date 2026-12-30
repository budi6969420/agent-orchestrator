"""The view-only copy of the dashboard for other devices on the local network.

It has its own listener and its own handler, which knows no action and never sends the token of the local page.
It is off until the user switches it on, only works in the networks it was switched on in, and only for devices that
the user allowed or that opened the link with the key.
"""
import hashlib
import hmac
import html
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
import threading
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import delegate as d
import learn

SETTINGS = d.LOG_DIR / "share.json"
KEY_LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"  # none that look alike
KEY_LENGTH = 14  # 69 bits
WAIT_SECONDS = 120
MAX_WAITING = 3
BLOCK_SECONDS = 600  # how long an ignored or removed device cannot ask again
MAX_WRONG_KEYS = 20
CACHE_SECONDS = 1.5
LOOK_AGAIN_SECONDS = 60  # while there is no known network
LOOK_SOON_SECONDS = 4  # the same in the first minute after a change, when Windows may still be finding out its name
WATCHING_SECONDS = 45  # a page in the background asks only once a minute, so it does not count as watching
MAX_DEVICES = 20
ASLEEP_SECONDS = 20  # a longer gap between two checks means the PC slept and may have moved
COOKIE = "dispo"
FRESH = "/api/state?fresh"  # what a page asks for when it is looked at again
HERE = Path(__file__).resolve().parent
ICONS = {"/dispo.svg": "image/svg+xml", "/dispo-32.png": "image/png", "/dispo-180.png": "image/png", "/dispo-192.png": "image/png", "/dispo-512.png": "image/png"}

# Prints the address and network name of the first cable or Wi-Fi adapter with a way out, so not WSL, Hyper-V or a VPN.
FIND_NETWORK = """
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$names = @{}
Get-NetConnectionProfile | ForEach-Object { $names[[int]$_.InterfaceIndex] = $_.Name }
[Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces() | Where-Object {
  $_.OperationalStatus -eq 'Up' -and "$($_.NetworkInterfaceType)" -match 'Ethernet|Wireless80211' -and $_.Description -notmatch 'virtual|hyper-v|vpn|tap-'
} | ForEach-Object {
  $ip = $_.GetIPProperties()
  $out = $ip.GatewayAddresses | Where-Object { "$($_.Address.AddressFamily)" -eq 'InterNetwork' }
  $own = $ip.UnicastAddresses | Where-Object { "$($_.Address.AddressFamily)" -eq 'InterNetwork' } | Select-Object -First 1
  if ($out -and $own) {
    $name = $names[[int]$ip.GetIPv4Properties().Index]
    if ($name) { @{ address = "$($own.Address)"; name = $name } | ConvertTo-Json -Compress }
  }
} | Select-Object -First 1
"""


def route_address():
    """The address this PC uses to reach others. Connecting a UDP socket sends nothing."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
            return probe.getsockname()[0]
        except OSError:
            return None


def addresses():
    """All current addresses, cheap enough to look for a change every few seconds."""
    try:
        return {route_address(), *socket.gethostbyname_ex(socket.gethostname())[2]}
    except OSError:
        return {route_address()}


def find_network():
    """Return (address, name of the network), or None without a private local network."""
    if os.name == "nt":
        shown = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", FIND_NETWORK],
            capture_output=True, stdin=subprocess.DEVNULL, timeout=30, creationflags=d.NO_WINDOW)
        try:
            found = json.loads(shown.stdout.decode("utf-8", "replace"))
            address, name = found["address"], found["name"]
        except (ValueError, KeyError, TypeError):
            return None
    else:
        address = route_address()
        name = address and address.rpartition(".")[0] + ".x"
    try:
        local = ipaddress.ip_address(address)
    except ValueError:
        return None
    return (address, name) if name and local.is_private and not local.is_loopback and not local.is_link_local else None


def digest(secret):
    return hashlib.sha256(secret.encode("utf-8", "replace")).hexdigest()


def device_name(agent):
    names = (("AFT", "Fire TV"), ("Silk", "Amazon device"), ("iPhone", "iPhone"), ("iPad", "iPad"), ("TV", "TV"), ("Android", "Android device"),
             ("Windows", "Windows PC"), ("Macintosh", "Mac"), ("Linux", "Linux device"))
    return next((name for part, name in names if part in agent), "Device")


class Page(BaseHTTPRequestHandler):
    """What both listeners have in common: how a reply is sent. Neither logs requests."""
    timeout = 30  # for a client that never sends the rest of its request

    def reply(self, code, kind, body, headers=()):
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src 'self'; frame-ancestors 'none'")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def icon(self):
        """The logo, which even a device that is not allowed may see. A home screen asks for it without the cookie."""
        self.reply(200, ICONS[self.path], (HERE / self.path[1:]).read_bytes())

    def manifest(self):
        self.reply(200, "application/manifest+json", (HERE / "dispo.webmanifest").read_bytes())

    def answer(self, code, data):
        self.reply(code, "application/json", json.dumps(data).encode())

    def log_message(self, *args):
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"  # on Windows this would let two servers share the port


NOTE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark">{refresh}<title>Dispo</title><link rel="icon" href="/dispo.svg"><style>
body {{ margin: 0; min-height: 100vh; display: flex; flex-direction: column; justify-content: center; align-items: center; box-sizing: border-box;
  padding: 6vw; background: #131618; color: #eceeec; font: 600 calc(16px + 1vw)/1.45 system-ui, sans-serif; text-align: center; }}
p {{ margin: 0; max-width: 32em; }} b {{ margin: .25em 0; font-size: 4.5em; line-height: 1.1; letter-spacing: .08em; font-variant-numeric: tabular-nums; }}
.soft {{ color: #a0a7a9; font-weight: 400; }}
a {{ display: inline-block; margin-top: 1.2em; padding: 1em 1.6em; border-radius: 6px; background: #eceeec; color: #131618; text-decoration: none; }}
a:hover, a:focus {{ outline: 4px solid #eceeec; outline-offset: 4px; }}
</style></head><body>{body}</body></html>"""


class Viewer(Page):
    """Answers devices on the network. It has no do_POST, so there is nothing here that could change anything."""
    timeout = 10
    server_version, sys_version = "dispo", ""

    def parse_request(self):
        return super().parse_request() and self.may_answer()

    def send_error(self, *args, **more):
        if self.may_answer():
            super().send_error(*args, **more)

    def may_answer(self):
        """Every request passes this once it is read. Without a recent check this PC may be in another network by now."""
        share = self.server.share
        with share.lock:
            if share.server is self.server and time.time() - share.checked <= ASLEEP_SECONDS:
                return True
        self.close_connection = True
        return False

    def do_GET(self):
        share, url = self.server.share, urlsplit(self.path)
        if self.headers.get("Host") != "{}:{}".format(*self.server.server_address):
            return self.note(403, "<p>Open the address from the Share panel on the PC.</p>")
        if self.path in ICONS:
            return self.icon()
        secret, query = self.secret(), parse_qs(url.query, keep_blank_values=True)
        allowed = share.knows(secret)
        if not self.may_answer():  # knows() may have waited for a lookup that found another network
            return
        if url.path == "/" and "key" in query:
            return self.redirect() if allowed else self.try_key(query["key"][0])
        if not allowed:
            return self.ask(secret, query) if url.path == "/" else self.closed()
        share.seen(url.path == "/" or self.path == FRESH)
        if url.path == "/" and ("wait" in query or "ask" in query):
            return self.redirect()
        if url.path == "/":
            return self.reply(200, "text/html; charset=utf-8", share.page())
        if self.path == "/font.woff2":
            return self.reply(200, "font/woff2", share.font())
        if self.path == "/dispo.webmanifest":
            return self.manifest()
        if self.path in ("/api/state", FRESH):
            share.asks(secret)
            return self.answer(200, share.view())
        self.reply(404, "text/plain", b"not found")

    def secret(self):
        try:
            found = SimpleCookie(self.headers.get("Cookie", "")).get(COOKIE)
        except CookieError:
            found = None
        return found.value if found else ""

    def cookie(self, secret):
        return "Set-Cookie", f"{COOKIE}={secret}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict"

    def redirect(self):
        self.reply(303, "text/plain", b"", [("Location", "/")])

    def go_on(self, code, path, headers=()):
        """Send the browser on from a page of our own. After a link on another website it keeps our cookie back during a redirect."""
        self.note(code, "<p>One moment</p>", f'<meta http-equiv="refresh" content="0;url={path}">', headers)

    def note(self, code, body, refresh="", headers=()):
        self.reply(code, "text/html; charset=utf-8", NOTE.format(body=body, refresh=refresh).encode(), headers)

    def closed(self):
        self.note(403, "<p>Open the link from the Share panel on the PC.</p>")

    def try_key(self, key):
        secret = self.server.share.join_by_key(key, self.client_address[0], device_name(self.headers.get("User-Agent", "")))
        if secret is None:
            return self.note(429, "<p>Too many wrong links. Wait a minute, then try again.</p>")
        return self.go_on(200, "/", [self.cookie(secret)]) if secret else self.closed()

    def ask(self, secret, query):
        """Show the code to compare. The device proves itself with its secret, the code is only for the person at the PC."""
        code = self.server.share.waiting_code(secret)
        headers = ()
        if not code and "wait" in query:
            return self.note(403, '<p>This device was not allowed in time.</p><a href="/?ask">Ask again</a>')
        if not code and "ask" not in query:
            return self.go_on(403, "/?ask")  # an allowed device shows its cookie there
        if not code:
            secret, code = self.server.share.request(self.client_address[0], device_name(self.headers.get("User-Agent", "")))
            headers = [self.cookie(secret)] if code else ()
        if not code:
            return self.closed()
        self.note(403, f'<p>Allow this device on the PC</p><b>{html.escape(code)}</b><p class="soft">Open Share in Dispo there and compare this code.</p>',
                  '<meta http-equiv="refresh" content="3;url=/?wait">', headers)


class Share:
    def __init__(self, port, page, font, state, seen):
        self.port, self.page, self.font, self.state, self.seen = port, page, font, state, seen
        self.lock = threading.RLock()  # settings, waiting devices and the listener
        self.view_lock, self.viewed = threading.Lock(), (0, None)
        self.server, self.network, self.problem = None, None, ""
        self.checked, self.looked, self.changed, self.known = 0, 0, 0, None
        self.asked, self.awake = {}, False  # when each device asked the last two times; whether this PC is kept awake
        self.waiting, self.blocked, self.wrong, self.locked_until = [], {}, [], 0
        self.settings = {"on": False, "networks": [], "key": self.new_key(), "devices": []}
        try:
            saved = json.loads(SETTINGS.read_text(encoding="utf-8"))
            if (isinstance(saved["on"], bool) and re.fullmatch(f"[{KEY_LETTERS}]{{{KEY_LENGTH}}}", saved["key"])
                    and all(isinstance(n, str) for n in saved["networks"]) and all(isinstance(x["hash"], str) for x in saved["devices"])):
                self.settings = saved
        except (OSError, ValueError, KeyError, TypeError):
            pass  # a file we cannot read means off

    @staticmethod
    def new_key():
        return "".join(secrets.choice(KEY_LETTERS) for _ in range(KEY_LENGTH))

    def save(self):
        learn.write_atomic(SETTINGS, json.dumps(self.settings, indent=2, ensure_ascii=False) + "\n")

    # ---- the listener

    def refresh(self, force=False):
        """Open, move or close the listener, so that it only ever runs in a network the user chose."""
        with self.lock:
            if not self.settings["on"]:
                self.known = None
                return self.close()
            now, current = time.time(), addresses()
            asleep, self.checked = now - self.checked > ASLEEP_SECONDS, now
            moved = force or asleep or current != self.known
            soon = not self.network and now - self.changed < LOOK_AGAIN_SECONDS
            if moved or not self.server and now - self.looked > (LOOK_SOON_SECONDS if soon else LOOK_AGAIN_SECONDS):
                if force or asleep or self.server and self.server.server_address[0] not in current:
                    self.close()  # until it is clear where we are now
                # Otherwise only another adapter changed. Nobody gets an answer while this holds the lock.
                self.known, self.looked, self.changed = current, now, now if moved else self.changed
                try:
                    found = find_network()
                except (OSError, subprocess.SubprocessError):
                    found = None
                if found != self.network:
                    self.close()
                self.network = found
                self.checked = time.time()  # looking can take a while
            if not self.network or self.network[1] not in self.settings["networks"]:
                return self.close()
            if self.server:
                return
            try:
                self.server = Server((self.network[0], self.port), Viewer)
            except OSError:
                self.problem = f"Port {self.port} is in use by another program."
                return
            self.problem, self.server.share = "", self
            threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        with self.lock:
            server, self.server = self.server, None
            if server:
                server.shutdown()
                server.server_close()

    # ---- devices

    def knows(self, secret):
        hashed = digest(secret)
        with self.lock:
            return bool(secret) and any([hmac.compare_digest(x["hash"], hashed) for x in self.settings["devices"]])

    def asks(self, secret):
        with self.lock:
            hashed = digest(secret)
            self.asked[hashed] = (self.asked.get(hashed, (0, 0))[1], time.time())

    def tv_watches(self):
        """Whether an allowed television has the page open."""
        with self.lock:
            asked = [self.asked.get(x["hash"], (0, 0)) for x in self.settings["devices"] if x.get("name") in ("Fire TV", "TV")]
            return bool(self.server) and any(time.time() - now < WATCHING_SECONDS > now - before for before, now in asked)

    def allow_device(self, hashed, address, name, by):
        self.settings["devices"].append({
            "id": secrets.token_hex(8), "hash": hashed, "address": address, "name": name, "by": by, "since": d.stamp()[:10]})
        del self.settings["devices"][:-MAX_DEVICES]
        self.save()

    def join_by_key(self, key, address, name):
        """Return a new secret for the right key, "" for a wrong one and None while there were too many wrong ones."""
        with self.lock:
            now = time.time()
            if now < self.locked_until:
                return None
            if not hmac.compare_digest(key.encode("utf-8", "replace"), self.settings["key"].encode()):
                self.wrong = [t for t in self.wrong if t > now - 60] + [now]
                if len(self.wrong) >= MAX_WRONG_KEYS:
                    self.wrong, self.locked_until = [], now + 60
                return ""
            secret = secrets.token_urlsafe(32)
            self.allow_device(digest(secret), address, name, "link")
            return secret

    def still_waiting(self):
        with self.lock:  # or a device that asks right now would be lost
            self.waiting = [w for w in self.waiting if time.time() - w["at"] < WAIT_SECONDS]
            return self.waiting

    def waiting_code(self, secret):
        hashed = digest(secret)
        with self.lock:
            return next((w["code"] for w in self.still_waiting() if hmac.compare_digest(w["hash"], hashed)), None)

    def request(self, address, name):
        """Put a device on the list in the Share panel. Returns (secret, code), or (None, None) if it cannot ask now."""
        with self.lock:
            others = [w for w in self.still_waiting() if w["address"] != address]
            if len(others) >= MAX_WAITING or self.blocked.get(address, 0) > time.time():
                return None, None
            used = {w["code"] for w in others}
            code = next(c for c in iter(lambda: f"{secrets.randbelow(10000):04}", None) if c not in used)
            secret = secrets.token_urlsafe(32)
            self.waiting = others + [{"id": secrets.token_hex(8), "hash": digest(secret), "address": address, "name": name, "code": code, "at": time.time()}]
            return secret, code

    # ---- what the local page can do

    def shown(self):
        with self.lock:
            on, network = self.settings["on"], self.network
            here = f"http://{network[0]}:{self.port}" if self.server else ""
            status = ("off" if not on else "on" if self.server else "no network" if not network
                      else "paused" if network[1] not in self.settings["networks"] else "blocked")
            return {
                "awake": self.awake, "status": status, "problem": self.problem, "network": network[1] if on and network else "", "address": here,
                "link": f"{here}/?key={self.settings['key']}" if here else "",
                "waiting": [{k: w[k] for k in ("id", "code", "name", "address")} for w in self.still_waiting()],
                "devices": [{k: x.get(k, "") for k in ("id", "name", "address", "since")} for x in self.settings["devices"]],
            }

    def switch(self, on):
        with self.lock:
            self.settings["on"] = on
            self.waiting = []
            if on:
                self.refresh(force=True)
                self.add_network()
            self.save()
            self.refresh()

    def add_network(self):
        if self.network and self.network[1] not in self.settings["networks"]:
            self.settings["networks"].append(self.network[1])

    def share_here(self):
        with self.lock:
            self.add_network()
            self.save()
            self.refresh()

    def new_link(self):
        """Old links stop working, and so does every device that came in through one."""
        with self.lock:
            self.settings["key"] = self.new_key()
            self.settings["devices"] = [x for x in self.settings["devices"] if x.get("by") != "link"]
            self.save()

    def decide(self, ident, allow):
        """Allow or ignore a waiting device. Returns False if it is not waiting any more."""
        with self.lock:
            found = next((w for w in self.still_waiting() if w["id"] == ident), None)
            if not found:
                return False
            self.waiting.remove(found)
            if allow:
                self.allow_device(found["hash"], found["address"], found["name"], "code")
            else:
                self.blocked[found["address"]] = time.time() + BLOCK_SECONDS
            return True

    def remove(self, ident):
        """Take a device off the list. One that came in through the link still has it, so the link changes too."""
        with self.lock:
            found = next((x for x in self.settings["devices"] if x.get("id") == ident), None)
            if not found:
                return False
            self.settings["devices"].remove(found)
            if found.get("by") != "code":
                self.settings["key"] = self.new_key()
            self.blocked[found["address"]] = time.time() + BLOCK_SECONDS
            self.save()
            return True

    # ---- what other devices see

    def view(self):
        """The reduced state, worked out once for all viewers."""
        with self.view_lock:
            if time.time() - self.viewed[0] > CACHE_SECONDS:
                self.viewed = (time.time(), reduced(self.state()))
            return self.viewed[1]


def last_part(path):
    return re.split(r"[\\/]", str(path or "").rstrip("\\/"))[-1]


# What the page calls each type of task, for a title that must not leave the PC.
TASK_NAMES = {
    "architecture_or_multifile": "Larger change", "fast_boilerplate_or_small_edit": "Small edit",
    "windows_or_test_and_debug": "Tests and debugging", "code_review_second_opinion": "Code review",
    "audio_listening": "Listening to audio", "browser_or_apps": "Browser and apps",
}
# A folder name may contain spaces, so nobody can tell where a path ends: everything after its start goes.
PATH_TO_THE_END = re.compile(r"(?:\S*\\|\S*[a-z]:/|\bfile:|(?<![\w./])\.{0,2}/\S|(?<!\w)[~$%][a-z{/]).*", re.I)

FILE_TYPES = set("""astro bash bat c cc cfg cjs conf cpp cs css csv docx env exe gif go gz h hpp htm html ico ini ipynb java jpeg jpg js json
    jsonl jsx kt less lock log map md mdx mjs mp3 mp4 otf pdf php png pptx ps1 py pyi rb rs sass scss sh sql svelte svg swift tar toml ts tsv
    tsx ttf txt vue wav webmanifest webp woff woff2 xlsx xml yaml yml zip""".split())
DOTTED_NAME = re.compile(r"(?<![\w.-])(?:[\w-]+\.)+([^\W\d_][\w-]+)(?::\d+)?")
IP_OR_PORT = re.compile(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?!\.?\d)(?::\d+)?|(?<![\w.-])[\w-]*[^\W\d_][\w-]*:\d{2,5}\b")


def scrub(text):
    """Remove web addresses, paths, e-mail addresses and the name of the home folder. It rather removes too much."""
    text = re.sub(r"https?://\S*|www\.\S+", " ", " ".join(str(text or "").split()), flags=re.I)
    text = PATH_TO_THE_END.sub("", text)
    text = re.sub(r"\S*/.*/\S*|\S*/\S*|\S+ ?@ ?\S+\.\S+|\S*@\S+|\S*\?\S*=\S*", " ", text)
    text = DOTTED_NAME.sub(lambda m: m[0] if m[1].lower() in FILE_TYPES else " ", text)  # a file or a host
    text = IP_OR_PORT.sub(" ", text)
    home = re.escape(Path.home().name)
    if home:  # a very short name is part of too many words
        text = re.sub(rf"\w*{home}\w*" if len(home) > 3 else rf"(?<![^\W_]){home}(?![^\W_])", "Home", text, flags=re.I)
    return " ".join(text.split()).strip(" \"'`([{<,;:=&-")


def public_title(item):
    """Without a title of its own, a delegated task is called like the start of its prompt, which stays on the PC."""
    plain = TASK_NAMES.get(item.get("task_type"), "Task")
    return plain if not item.get("titled", True) else scrub(item["title"]) or plain


def public_folder(path):
    if path and os.path.normcase(os.path.normpath(path)) == os.path.normcase(os.path.normpath(Path.home())):
        return "Home"  # its real name is the name of the user
    return scrub(last_part(path))


def public_step(step):
    """Steps can quote commands, messages and searches, so only the forms known here are passed on."""
    if step.startswith("Running "):
        return "Running a command"
    known = r"(Reading|Editing|Writing) [\w.-]+\.\w+|Writing the answer|Waiting for a command|Handing in its report|On the phone with you"
    return step if re.fullmatch(known, step) else "Working"


def reduced(state):
    """Only what is listed here leaves the PC: no paths, addresses, prompts, commands or error texts."""
    def agent(a):
        return {
            **{k: a.get(k) for k in ("id", "kind", "engine", "model", "state", "since", "parent", "usual", "unchanged", "duration", "status", "failure", "until", "cost", "share")},
            "title": public_title(a), "cwd": public_folder(a["cwd"]), "own_copy": a.get("own_copy") is True,
            "steps": [public_step(step) for step in a["steps"][-1:]],
        }

    def run(r):
        return {**{k: r.get(k) for k in ("id", "engine", "start", "end", "parent")}, "title": public_title(r),
                "cwd": public_folder(r["cwd"]), "own_copy": r.get("own_copy") is True}

    def account(a):
        return {"name": a["name"], "windows": [{**w, "label": scrub(w["label"])} for w in a["windows"]], "note": "" if a["windows"] else "Not available"}

    last = next((r for r in state["history"] if r["status"] == "success"), None)
    return {
        **{k: state[k] for k in ("app", "page", "now")}, "memory": "Memory is low" if state["memory"] else "", "agents": [agent(a) for a in state["agents"]], "runs": [run(r) for r in state["runs"]],
        "history": [{"status": "success", "title": public_title(last), "task_type": last["task_type"], "end": last["end"]}] if last else [],
        "worth": state["worth"] and {k: v for k, v in state["worth"].items() if k in ("counting", "month", "total", "since", "about_month", "about")},
        "usage": {"at": state["usage"]["at"], "accounts": [account(a) for a in state["usage"]["accounts"]]},
    }
