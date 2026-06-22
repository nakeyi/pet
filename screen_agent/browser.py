import base64
import io
import json
import os
import queue
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from typing import Any
from urllib import request


DEFAULT_DEBUG_HOST = "127.0.0.1"
DEFAULT_PROFILE_COPY_NAME = "screen-agent-chrome-profile"
DEFAULT_START_URL = "https://www.baidu.com"
LOG_TAIL_LIMIT = 60
CDP_READ_TIMEOUT = 5
DOM_BLOCK_LIMIT = 300
DOM_TEXT_LIMIT = 240
PANEL_URL = "http://127.0.0.1:8765/capture/preview?mode=overlay&auto=1"
PLAYWRIGHT_AVAILABLE = False

sync_playwright: Any | None
try:
    from playwright.sync_api import sync_playwright  # type: ignore

    PLAYWRIGHT_AVAILABLE = True
except Exception:  # pragma: no cover
    sync_playwright = None

ImageGrab: Any | None
try:
    from PIL import ImageGrab  # type: ignore
except Exception:  # pragma: no cover
    ImageGrab = None

PROFILE_SKIP_NAMES = {
    "lockfile",
    "SingletonLock",
    "SingletonCookie",
    "SingletonSocket",
    "Cache",
    "Code Cache",
    "GPUCache",
    "ShaderCache",
    "GrShaderCache",
    "GraphiteDawnCache",
    "Crashpad",
    "DawnCache",
    "Media Cache",
}

PROFILE_KEEP_FILES = {
    "Local State",
    os.path.join("Default", "Preferences"),
    os.path.join("Default", "Bookmarks"),
    os.path.join("Default", "Cookies"),
    os.path.join("Default", "History"),
    os.path.join("Default", "Login Data"),
    os.path.join("Default", "Web Data"),
    os.path.join("Default", "Secure Preferences"),
    os.path.join("Default", "Visited Links"),
}


def _is_windows():
    return os.name == "nt"


def find_chrome_executable():
    candidates = []
    for env_name in ["CHROME_PATH", "GOOGLE_CHROME_PATH"]:
        env_value = os.environ.get(env_name)
        if env_value:
            candidates.append(env_value)

    local_app_data = os.environ.get("LOCALAPPDATA", "")
    program_files = os.environ.get("ProgramFiles", "")
    program_files_x86 = os.environ.get("ProgramFiles(x86)", "")

    candidates.extend(
        [
            shutil.which("chrome"),
            shutil.which("chrome.exe"),
            os.path.join(program_files, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(program_files_x86, "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(local_app_data, "Google", "Chrome", "Application", "chrome.exe"),
        ]
    )

    for candidate in candidates:
        if candidate and os.path.exists(candidate):
            return candidate
    return None


def get_default_user_data_dir():
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    default_dir = os.path.join(local_app_data, "Google", "Chrome", "User Data")
    if default_dir and os.path.exists(default_dir):
        return default_dir
    return None


def get_free_port():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind((DEFAULT_DEBUG_HOST, 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def is_port_open(host, port):
    try:
        with socket.create_connection((host, port), timeout=0.4):
            return True
    except OSError:
        return False


def fetch_debug_version(host, port):
    url = "http://%s:%s/json/version" % (host, port)
    with request.urlopen(url, timeout=CDP_READ_TIMEOUT) as response:
        return json.loads(response.read().decode("utf-8"))


def _build_startup_info():
    if not _is_windows():
        return None
    startup_info = subprocess.STARTUPINFO()
    startup_info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup_info.wShowWindow = 0
    return startup_info


def build_profile_copy(source_dir, profile_root=None):
    if not source_dir or not os.path.exists(source_dir):
        return None, [], []

    if profile_root is None:
        profile_root = tempfile.mkdtemp(prefix=DEFAULT_PROFILE_COPY_NAME + "-")
    elif os.path.exists(profile_root):
        shutil.rmtree(profile_root, ignore_errors=True)
        os.makedirs(profile_root)

    skipped = []
    copied = []

    for rel_path in sorted(PROFILE_KEEP_FILES):
        source_path = os.path.join(source_dir, rel_path)
        target_path = os.path.join(profile_root, rel_path)
        if not os.path.exists(source_path):
            skipped.append(rel_path)
            continue
        if any(token in rel_path for token in PROFILE_SKIP_NAMES):
            skipped.append(rel_path)
            continue
        parent_dir = os.path.dirname(target_path)
        if parent_dir and not os.path.exists(parent_dir):
            os.makedirs(parent_dir)
        try:
            shutil.copy2(source_path, target_path)
            copied.append(rel_path)
        except Exception:
            skipped.append(rel_path)

    return profile_root, copied, skipped


def _tail_lines(lines):
    if len(lines) <= LOG_TAIL_LIMIT:
        return list(lines)
    return list(lines[-LOG_TAIL_LIMIT:])


def _normalize_dom_text(text):
    if text is None:
        return ""
    normalized = " ".join(str(text).split())
    if len(normalized) > DOM_TEXT_LIMIT:
        return normalized[:DOM_TEXT_LIMIT]
    return normalized


def _guess_dom_type(tag_name, text):
    tag = (tag_name or "").lower()
    if tag in ["h1", "h2", "h3", "h4", "h5", "h6"]:
        return "heading"
    if tag == "img":
        return "image"
    if tag in ["button", "a", "input", "select", "textarea"]:
        return "interactive"
    if tag in ["li", "dd", "dt"]:
        return "list_item"
    if tag in ["article", "section", "main", "nav", "aside"]:
        return "section"
    if tag in ["table", "thead", "tbody", "tr", "td", "th"]:
        return "table"
    if tag in ["p", "div", "span", "label"] and text:
        return "text"
    return tag or "unknown"


def _has_playwright():
    return bool(PLAYWRIGHT_AVAILABLE and sync_playwright is not None)


def _safe_playwright_text(value):
    if value is None:
        return ""
    try:
        return str(value)
    except Exception:
        return ""


def _find_playwright_chrome_executable():
    return find_chrome_executable()


class SimpleWebSocketClient(object):
    def __init__(self, host, port, path):
        self.host = host
        self.port = port
        self.path = path
        self.sock = None

    def connect(self):
        self.sock = socket.create_connection((self.host, self.port), timeout=CDP_READ_TIMEOUT)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request_lines = [
            "GET %s HTTP/1.1" % self.path,
            "Host: %s:%s" % (self.host, self.port),
            "Upgrade: websocket",
            "Connection: Upgrade",
            "Sec-WebSocket-Key: %s" % key,
            "Sec-WebSocket-Version: 13",
            "\r\n",
        ]
        self.sock.sendall("\r\n".join(request_lines).encode("utf-8"))

        response = []
        while True:
            chunk = self.sock.recv(1)
            if not chunk:
                break
            response.append(chunk.decode("latin1"))
            if "".join(response).endswith("\r\n\r\n"):
                break

        status_line = "".join(response).split("\r\n", 1)[0]
        if "101" not in status_line:
            raise RuntimeError("WebSocket handshake failed: %s" % "".join(response))
        return self

    def send_text(self, text):
        payload = text.encode("utf-8")
        frame = bytearray()
        frame.append(0x81)
        length = len(payload)
        if length <= 125:
            frame.append(0x80 | length)
        elif length <= 65535:
            frame.append(0x80 | 126)
            frame.extend(length.to_bytes(2, "big"))
        else:
            frame.append(0x80 | 127)
            frame.extend(length.to_bytes(8, "big"))
        mask = os.urandom(4)
        frame.extend(mask)
        for idx, byte in enumerate(payload):
            frame.append(byte ^ mask[idx % 4])
        self.sock.sendall(bytes(frame))

    def recv_text(self):
        header = self._recv_exact(2)
        if len(header) < 2:
            raise RuntimeError("WebSocket read failed")
        first = header[0]
        second = header[1]
        opcode = first & 0x0F
        length = second & 0x7F
        if length == 126:
            length = int.from_bytes(self._recv_exact(2), "big")
        elif length == 127:
            length = int.from_bytes(self._recv_exact(8), "big")
        masked = bool(second & 0x80)
        mask = self._recv_exact(4) if masked else None
        payload = bytearray(self._recv_exact(length))
        if masked and mask:
            for idx in range(len(payload)):
                payload[idx] ^= mask[idx % 4]
        if opcode == 0x1:
            return payload.decode("utf-8", "ignore")
        return ""

    def _recv_exact(self, size):
        data = bytearray()
        while len(data) < size:
            chunk = self.sock.recv(size - len(data))
            if not chunk:
                break
            data.extend(chunk)
        return bytes(data)

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass


class ChromeController(object):
    def __init__(self, host=DEFAULT_DEBUG_HOST, port=None, chrome_path=None, user_data_dir=None, start_url=DEFAULT_START_URL, use_playwright=None):
        self.host = host
        self.port = port or get_free_port()
        self.chrome_path = chrome_path or find_chrome_executable()
        self.user_data_dir = user_data_dir or get_default_user_data_dir()
        self.start_url = start_url
        self.use_playwright = bool(use_playwright) if use_playwright is not None else False
        self.profile_copy_dir = None
        self.profile_copy_copied = []
        self.profile_copy_skipped = []
        self.process = None
        self.last_error = None
        self.version_info = None
        self.state = "idle"
        self.attempt_count = 0
        self.last_attempt_at = None
        self.last_success_at = None
        self.launch_command = None
        self.exit_code = None
        self.stdout_tail = []
        self.stderr_tail = []
        self.launch_stage = None
        self._log_queue = queue.Queue()
        self._panel_entry_script_registered = False

    def _enqueue_log(self, stream_name, line):
        if not line:
            return
        self._log_queue.put((stream_name, line.rstrip()))

    def _drain_logs(self):
        while True:
            try:
                stream_name, line = self._log_queue.get_nowait()
            except queue.Empty:
                break
            if stream_name == "stdout":
                self.stdout_tail.append(line)
                self.stdout_tail = _tail_lines(self.stdout_tail)
            else:
                self.stderr_tail.append(line)
                self.stderr_tail = _tail_lines(self.stderr_tail)

    def _start_reader_thread(self, pipe, stream_name):
        def _reader():
            try:
                for raw_line in iter(pipe.readline, b""):
                    try:
                        line = raw_line.decode("utf-8", "ignore")
                    except Exception:
                        line = str(raw_line)
                    self._enqueue_log(stream_name, line)
            finally:
                try:
                    pipe.close()
                except Exception:
                    pass

        thread = threading.Thread(target=_reader, daemon=True)
        thread.start()
        return thread

    def status(self):
        self._drain_logs()
        return {
            "ok": self.version_info is not None,
            "state": self.state,
            "launch_stage": self.launch_stage,
            "attempt_count": self.attempt_count,
            "last_attempt_at": self.last_attempt_at,
            "last_success_at": self.last_success_at,
            "host": self.host,
            "port": self.port,
            "endpoint": "http://%s:%s" % (self.host, self.port),
            "chrome_path": self.chrome_path,
            "start_url": self.start_url,
            "user_data_dir": self.user_data_dir,
            "profile_copy_dir": self.profile_copy_dir,
            "profile_copy_copied": list(self.profile_copy_copied),
            "profile_copy_skipped": list(self.profile_copy_skipped),
            "version_info": self.version_info,
            "error": self.last_error,
            "process_running": self.process is not None and self.process.poll() is None,
            "exit_code": self.exit_code,
            "launch_command": self.launch_command,
            "stdout_tail": list(self.stdout_tail),
            "stderr_tail": list(self.stderr_tail),
            "playwright_available": _has_playwright(),
            "use_playwright": self.use_playwright,
        }

    def connect(self):
        self.attempt_count += 1
        self.last_attempt_at = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
        if is_port_open(self.host, self.port):
            try:
                self.version_info = fetch_debug_version(self.host, self.port)
                self.last_error = None
                self.state = "ready"
                self.launch_stage = "connected"
                self.last_success_at = self.last_attempt_at
                return self.version_info
            except Exception as exc:
                self.last_error = str(exc)
                self.state = "error"
                self.launch_stage = "connect_failed"
                raise

        self.state = "starting"
        self.launch_stage = "waiting_for_port"
        return None

    def start(self):
        if not self.chrome_path:
            self.last_error = "Chrome executable not found"
            self.state = "error"
            self.launch_stage = "missing_chrome"
            raise RuntimeError(self.last_error)

        args = [
            self.chrome_path,
            "--remote-debugging-address=%s" % self.host,
            "--remote-debugging-port=%s" % self.port,
        ]

        if self.user_data_dir:
            self.launch_stage = "copying_profile"
            profile_dir, copied, skipped = build_profile_copy(self.user_data_dir)
            self.profile_copy_dir = profile_dir
            self.profile_copy_copied = copied
            self.profile_copy_skipped = skipped
            self.launch_stage = "profile_copied"
        else:
            self.profile_copy_dir = tempfile.mkdtemp(prefix=DEFAULT_PROFILE_COPY_NAME + "-")
            self.launch_stage = "temp_profile_ready"

        if self.profile_copy_dir:
            args.append("--user-data-dir=%s" % self.profile_copy_dir)
        if self.start_url:
            args.append(self.start_url)

        self.launch_command = list(args)
        startup_info = _build_startup_info()
        creationflags = 0
        if _is_windows():
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        self.state = "starting"
        self.launch_stage = "launching"
        self.process = subprocess.Popen(
            args,
            startupinfo=startup_info,
            creationflags=creationflags,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        if self.process.stdout:
            self._start_reader_thread(self.process.stdout, "stdout")
        if self.process.stderr:
            self._start_reader_thread(self.process.stderr, "stderr")

        deadline = time.time() + 20
        last_port_error = None
        while time.time() < deadline:
            self._drain_logs()
            if is_port_open(self.host, self.port):
                self.launch_stage = "port_open"
                try:
                    self.version_info = fetch_debug_version(self.host, self.port)
                    self.last_error = None
                    self.state = "ready"
                    self.launch_stage = "ready"
                    self.last_success_at = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
                    return self.version_info
                except Exception as exc:
                    last_port_error = str(exc)
                    self.last_error = last_port_error
                    self.state = "error"
                    self.launch_stage = "debug_version_failed"
            if self.process.poll() is not None:
                self.exit_code = self.process.returncode
                self._drain_logs()
                self.last_error = self._build_start_failure_message(last_port_error)
                self.state = "error"
                self.launch_stage = "exited"
                raise RuntimeError(self.last_error)
            time.sleep(0.5)

        self._drain_logs()
        self.exit_code = self.process.poll()
        self.last_error = self._build_timeout_message(last_port_error)
        self.state = "error"
        self.launch_stage = "timeout"
        raise RuntimeError(self.last_error)

    def _build_start_failure_message(self, port_error=None):
        parts = [
            "Chrome startup failed",
            "exit_code=%s" % self.exit_code,
            "chrome_path=%s" % self.chrome_path,
            "start_url=%s" % self.start_url,
            "profile_copy_dir=%s" % self.profile_copy_dir,
        ]
        if port_error:
            parts.append("debug_version_error=%s" % port_error)
        if self.stderr_tail:
            parts.append("stderr_tail=%s" % " | ".join(self.stderr_tail[-10:]))
        if self.stdout_tail:
            parts.append("stdout_tail=%s" % " | ".join(self.stdout_tail[-10:]))
        return "; ".join(parts)

    def _build_timeout_message(self, port_error=None):
        parts = [
            "Chrome did not expose remote debugging port in time",
            "chrome_path=%s" % self.chrome_path,
            "start_url=%s" % self.start_url,
            "profile_copy_dir=%s" % self.profile_copy_dir,
            "launch_stage=%s" % self.launch_stage,
        ]
        if port_error:
            parts.append("debug_version_error=%s" % port_error)
        if self.stderr_tail:
            parts.append("stderr_tail=%s" % " | ".join(self.stderr_tail[-10:]))
        if self.stdout_tail:
            parts.append("stdout_tail=%s" % " | ".join(self.stdout_tail[-10:]))
        return "; ".join(parts)

    def _playwright_capture_snapshot(self):
        if not _has_playwright():
            raise RuntimeError("Playwright is not available")
        with sync_playwright() as playwright:
            chrome_executable = _find_playwright_chrome_executable()
            if chrome_executable:
                browser = playwright.chromium.launch(headless=True, executable_path=chrome_executable)
            else:
                browser = playwright.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.goto(self.start_url or "about:blank", wait_until="domcontentloaded")
                page.wait_for_timeout(1000)
                title = _safe_playwright_text(page.title())
                url = _safe_playwright_text(page.url)
                content = _safe_playwright_text(page.content())
                viewport = page.viewport_size or {"width": 0, "height": 0}
                screenshot_bytes = page.screenshot(type="png", full_page=False)
                screenshot_base64 = base64.b64encode(screenshot_bytes).decode("ascii")
                return {
                    "target": {
                        "type": "page",
                        "url": url,
                        "title": title,
                    },
                    "url": url,
                    "title": title,
                    "screen_text": _safe_playwright_text(page.locator("body").inner_text() if page.locator("body").count() else ""),
                    "dom_html": content,
                    "dom_blocks": [],
                    "iframe_refs": [],
                    "frame_tree": {},
                    "iframe_count": 0,
                    "viewport": {
                        "width": int(viewport.get("width") or 0),
                        "height": int(viewport.get("height") or 0),
                        "scroll_x": 0,
                        "scroll_y": 0,
                    },
                    "capture_mode": "playwright",
                    "capture_scope": "window",
                    "screenshot_base64": screenshot_base64,
                }
            finally:
                browser.close()

    def _fullscreen_capture_snapshot(self):
        if ImageGrab is None:
            raise RuntimeError("PIL.ImageGrab is not available")
        image = ImageGrab.grab()
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        screenshot_base64 = base64.b64encode(buffer.getvalue()).decode("ascii")
        width, height = image.size
        target = self.get_current_page_target() or {}
        return {
            "target": target,
            "url": str(target.get("url") or ""),
            "title": str(target.get("title") or "fullscreen_capture"),
            "screen_text": "",
            "dom_html": "",
            "dom_blocks": [],
            "iframe_refs": [],
            "frame_tree": {},
            "iframe_count": 0,
            "viewport": {
                "width": int(width or 0),
                "height": int(height or 0),
                "scroll_x": 0,
                "scroll_y": 0,
                "desktop_offset_x": 0,
                "desktop_offset_y": 0,
            },
            "capture_mode": "fullscreen",
            "capture_scope": "fullscreen",
            "screenshot_base64": screenshot_base64,
        }

    def ensure(self):
        if self.connect():
            return self.version_info
        return self.start()

    def warmup(self, retries=5, delay_seconds=2):
        last_error = None
        for _ in range(retries):
            try:
                return self.ensure()
            except Exception as exc:
                last_error = str(exc)
                self._drain_logs()
                time.sleep(delay_seconds)
        self.last_error = last_error
        self.state = "error"
        self.launch_stage = "warmup_failed"
        raise RuntimeError(last_error or "Chrome not ready")

    def _fetch_json(self, path):
        url = "http://%s:%s%s" % (self.host, self.port, path)
        with request.urlopen(url, timeout=CDP_READ_TIMEOUT) as response:
            return json.loads(response.read().decode("utf-8"))

    def _fetch_target_list(self):
        try:
            targets = self.cdp_call("Target.getTargets", websocket_url=self._browser_websocket_url())
            if isinstance(targets, dict):
                return targets.get("targetInfos") or []
        except Exception:
            pass
        try:
            return self._fetch_json("/json/list")
        except Exception:
            return []

    def _browser_websocket_url(self):
        try:
            version_info = self._fetch_json("/json/version")
            return version_info.get("webSocketDebuggerUrl") or ""
        except Exception:
            return ""

    def _page_websocket_url(self, target):
        if not isinstance(target, dict):
            return ""
        return target.get("webSocketDebuggerUrl") or ""

    def _attach_session(self, browser_ws_url, target_id):
        if not browser_ws_url or not target_id:
            return None
        client = self._ws_handshake(browser_ws_url)
        try:
            request_id = int(time.time() * 1000) % 1000000000
            payload = {
                "id": request_id,
                "method": "Target.attachToTarget",
                "params": {
                    "targetId": target_id,
                    "flatten": True,
                },
            }
            client.send_text(json.dumps(payload))
            while True:
                raw = client.recv_text()
                if not raw:
                    continue
                message = json.loads(raw)
                if message.get("id") != request_id:
                    continue
                if "error" in message:
                    raise RuntimeError(message["error"])
                result = message.get("result", {}) or {}
                session_id = result.get("sessionId")
                if session_id:
                    return {
                        "client": client,
                        "session_id": session_id,
                    }
                return None
        except Exception:
            try:
                client.close()
            except Exception:
                pass
            raise

    def get_current_page_target(self):
        targets = self._fetch_target_list()

        page_targets = []
        for target in targets:
            target_type = target.get("type")
            if target_type not in ["page", "browser_ui"]:
                continue
            url = target.get("url") or ""
            if url.startswith("devtools://"):
                continue
            page_targets.append(target)

        if not page_targets:
            return None

        if self.start_url:
            preferred = []
            for target in page_targets:
                url = target.get("url") or ""
                if url.startswith(self.start_url):
                    preferred.append(target)
            if preferred:
                return preferred[0]

        non_internal = []
        for target in page_targets:
            url = target.get("url") or ""
            if url.startswith("http://127.0.0.1:8765/capture/preview"):
                continue
            if not url.startswith("chrome://") and not url.startswith("chrome-extension://"):
                non_internal.append(target)
        if non_internal:
            return non_internal[0]

        return page_targets[0] if page_targets else None

    def _resolve_page_connection(self, target=None):
        page_target = target or self.get_current_page_target()
        if not page_target:
            return None, None, None

        page_ws_url = self._page_websocket_url(page_target)
        if page_ws_url:
            return page_target, page_ws_url, None

        target_id = page_target.get("targetId") or page_target.get("id") or ""
        browser_ws_url = self._browser_websocket_url()
        if not browser_ws_url or not target_id:
            return page_target, "", None

        session_info = self._attach_session(browser_ws_url, target_id)
        if not session_info:
            return page_target, "", None
        return page_target, browser_ws_url, session_info

    def wait_for_target_url(self, timeout_seconds=15):
        deadline = time.time() + timeout_seconds
        while time.time() < deadline:
            target = self.get_current_page_target()
            if target:
                url = target.get("url") or ""
                if self.start_url and url.startswith(self.start_url):
                    return target
            time.sleep(0.5)
        return self.get_current_page_target()

    def _parse_ws_url(self, ws_url):
        if not ws_url.startswith("ws://"):
            raise RuntimeError("Unsupported WebSocket url: %s" % ws_url)
        rest = ws_url[5:]
        host_port, path = rest.split("/", 1)
        if ":" in host_port:
            host, port_text = host_port.split(":", 1)
        else:
            host, port_text = host_port, "80"
        return host, int(port_text), "/" + path

    def _ws_handshake(self, ws_url):
        host, port, path = self._parse_ws_url(ws_url)
        client = SimpleWebSocketClient(host, port, path)
        return client.connect()

    def cdp_call(self, method, params=None, websocket_url=None, session_id=None, client=None):
        target = None
        owns_client = False
        if websocket_url is None:
            target, websocket_url, session_info = self._resolve_page_connection()
            if session_info:
                client = session_info.get("client")
                session_id = session_info.get("session_id")
        if client is None:
            if not websocket_url:
                raise RuntimeError("No usable page target found")
            client = self._ws_handshake(websocket_url)
            owns_client = True
        try:
            request_id = int(time.time() * 1000) % 1000000000
            payload = {
                "id": request_id,
                "method": method,
                "params": params or {},
            }
            if session_id:
                payload["sessionId"] = session_id
            client.send_text(json.dumps(payload))
            while True:
                raw = client.recv_text()
                if not raw:
                    continue
                message = json.loads(raw)
                if message.get("id") != request_id:
                    continue
                if "error" in message:
                    raise RuntimeError(message["error"])
                return message.get("result", {})
        finally:
            if owns_client and client:
                try:
                    client.close()
                except Exception:
                    pass

    def _extract_eval_value(self, result):
        if not isinstance(result, dict):
            return ""
        result_obj = result.get("result", {})
        if isinstance(result_obj, dict):
            return result_obj.get("value", "")
        return ""

    def _extract_eval_object(self, result, default=None):
        if default is None:
            default = {}
        if not isinstance(result, dict):
            return dict(default)
        result_obj = result.get("result", {})
        if not isinstance(result_obj, dict):
            return dict(default)
        value = result_obj.get("value", default)
        if isinstance(value, dict):
            return value
        return dict(default)

    def _count_child_frames(self, frame_tree):
        def walk(node):
            total = 0
            for child in node.get("childFrames", []) or []:
                total += 1
                total += walk(child)
            return total

        if not isinstance(frame_tree, dict):
            return 0
        return walk(frame_tree)

    def _extract_viewport(self, layout_result):
        viewport = {"width": 0, "height": 0, "scroll_x": 0, "scroll_y": 0}
        if not isinstance(layout_result, dict):
            return viewport
        visual_viewport = layout_result.get("visualViewport", {}) or {}
        if isinstance(visual_viewport, dict):
            viewport["width"] = visual_viewport.get("clientWidth", 0) or 0
            viewport["height"] = visual_viewport.get("clientHeight", 0) or 0
            viewport["scroll_x"] = visual_viewport.get("pageX", 0) or 0
            viewport["scroll_y"] = visual_viewport.get("pageY", 0) or 0
        return viewport

    def _capture_viewport_screenshot(self, ws_url, viewport, session_id=None, client=None):
        clip = {
            "x": max(0, float(viewport.get("scroll_x") or 0)),
            "y": max(0, float(viewport.get("scroll_y") or 0)),
            "width": max(1, float(viewport.get("width") or 1)),
            "height": max(1, float(viewport.get("height") or 1)),
            "scale": 1,
        }
        result = self.cdp_call(
            "Page.captureScreenshot",
            {
                "format": "png",
                "fromSurface": True,
                "captureBeyondViewport": False,
                "clip": clip,
            },
            websocket_url=ws_url,
            session_id=session_id,
            client=client,
        )
        if not isinstance(result, dict):
            return None
        return result.get("data")

    def _panel_entry_script(self):
        preview_url = PANEL_URL.replace("?mode=overlay&auto=1", "")
        trigger_window_url = PANEL_URL.replace("/capture/preview?mode=overlay&auto=1", "/capture/trigger?scope=window")
        trigger_fullscreen_url = PANEL_URL.replace("/capture/preview?mode=overlay&auto=1", "/capture/trigger?scope=fullscreen")
        return """
(() => {
  if (window.__screenAgentPanelEntryInstalled) {
    return;
  }
  window.__screenAgentPanelEntryInstalled = true;

  const previewUrl = %r;
  const triggerWindowUrl = %r;
  const triggerFullscreenUrl = %r;
  const entryBarId = 'screen-agent-entry-bar';
  const entryId = 'screen-agent-panel-entry';
  const windowScanEntryId = 'screen-agent-window-scan-entry';
  const fullscreenScanEntryId = 'screen-agent-fullscreen-scan-entry';

  function buildButton(tagName, text, ariaLabel, href, styles) {
    const node = document.createElement(tagName);
    if (tagName === 'a') {
      node.href = href;
    }
    node.textContent = text;
    node.setAttribute('aria-label', ariaLabel);
    node.style.cssText = styles.join(';');
    node.addEventListener('mouseenter', function () {
      node.style.transform = 'translateY(-1px)';
    });
    node.addEventListener('mouseleave', function () {
      node.style.transform = 'translateY(0)';
    });
    return node;
  }

  function mount() {
    if (document.getElementById(entryBarId)) {
      return;
    }

    const bar = document.createElement('div');
    bar.id = entryBarId;
    bar.style.cssText = [
      'position:fixed',
      'right:16px',
      'bottom:16px',
      'z-index:2147483647',
      'display:flex',
      'align-items:center',
      'gap:10px'
    ].join(';');

    const sharedStyles = [
      'display:inline-flex',
      'align-items:center',
      'justify-content:center',
      'padding:10px 14px',
      'border-radius:999px',
      'font-size:14px',
      'line-height:1',
      'font-weight:600',
      'text-decoration:none',
      'box-shadow:0 12px 24px rgba(15,23,42,0.14)',
      'cursor:pointer',
      'user-select:none',
      'transition:transform 120ms ease, background 120ms ease'
    ];

    const windowScanButton = buildButton(
      'a',
      '扫窗口',
      '扫描当前窗口',
      triggerWindowUrl,
      sharedStyles.concat([
        'border:1px solid rgba(15,23,42,0.24)',
        'background:rgba(15,23,42,0.92)',
        'color:#ffffff'
      ])
    );
    windowScanButton.id = windowScanEntryId;

    const fullscreenScanButton = buildButton(
      'a',
      '扫全屏',
      '扫描全屏',
      triggerFullscreenUrl,
      sharedStyles.concat([
        'border:1px solid rgba(14,116,144,0.24)',
        'background:rgba(8,145,178,0.92)',
        'color:#ffffff'
      ])
    );
    fullscreenScanButton.id = fullscreenScanEntryId;

    const panelButton = buildButton(
      'a',
      '助手面板',
      '打开桌宠助手面板',
      previewUrl,
      sharedStyles.concat([
        'border:1px solid rgba(194,65,12,0.35)',
        'background:rgba(255,255,255,0.95)',
        'color:#9a3412'
      ])
    );
    panelButton.id = entryId;

    const avatarManagerButton = buildButton(
      'a',
      '妗屽疇褰㈣薄',
      '鎵撳紑妗屽疇褰㈣薄绠＄悊',
      'http://127.0.0.1:8765/avatar-manager',
      sharedStyles.concat([
        'border:1px solid rgba(154,52,18,0.30)',
        'background:rgba(154,52,18,0.92)',
        'color:#ffffff'
      ])
    );
    avatarManagerButton.id = 'screen-agent-avatar-manager-entry';

    bar.appendChild(windowScanButton);
    bar.appendChild(fullscreenScanButton);
    bar.appendChild(avatarManagerButton);
    bar.appendChild(panelButton);
    (document.body || document.documentElement || document).appendChild(bar);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mount, { once: true });
  } else {
    mount();
  }
})();
""" % (
            preview_url.replace("'", "\\'"),
            trigger_window_url.replace("'", "\\'"),
            trigger_fullscreen_url.replace("'", "\\'"),
        )

    def _ensure_panel_entry_script(self, ws_url, session_id=None, client=None):
        script = self._panel_entry_script()
        if not self._panel_entry_script_registered:
            try:
                self.cdp_call(
                    "Page.addScriptToEvaluateOnNewDocument",
                    {"source": script},
                    websocket_url=ws_url,
                    session_id=session_id,
                    client=client,
                )
                self._panel_entry_script_registered = True
            except Exception:
                pass
        try:
            self.cdp_call(
                "Runtime.evaluate",
                {"expression": script, "returnByValue": True},
                websocket_url=ws_url,
                session_id=session_id,
                client=client,
            )
        except Exception:
            pass

    def _extract_dom_blocks(self, ws_url, session_id=None, client=None):
        expression = """
(() => {
  const maxBlocks = 300;
  const maxFrameDepth = 4;
  const textLimit = 240;
  const results = [];
  const iframeRefs = [];
  const seen = new Set();
  const preferredTags = new Set([
    'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
    'p', 'li', 'dd', 'dt',
    'a', 'button', 'label',
    'input', 'select', 'textarea',
    'pre', 'code', 'blockquote',
    'table', 'thead', 'tbody', 'tr', 'td', 'th',
    'img'
  ]);
  const leafTextTags = new Set(['div', 'span', 'section', 'article', 'main', 'nav', 'aside', 'header', 'footer']);

  function cleanText(value) {
    if (!value) return '';
    const text = String(value).replace(/\\s+/g, ' ').trim();
    return text.length > textLimit ? text.slice(0, textLimit) : text;
  }
  function getFallbackText(el, tag) {
    if (!el || tag !== 'img') return '';
    return cleanText(
      el.getAttribute('alt')
      || el.getAttribute('aria-label')
      || el.getAttribute('title')
      || ''
    );
  }
  function isVisible(el, rect) {
    if (!el || !rect) return false;
    if (!rect.width || !rect.height) return false;
    const style = window.getComputedStyle(el);
    if (!style) return false;
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
    if (style.pointerEvents === 'none') return false;
    if (el.hidden) return false;
    if (el.closest('[hidden],[aria-hidden="true"],[inert]')) return false;
    if (rect.right <= 0 || rect.bottom <= 0) return false;
    if (rect.left >= (viewport.width || window.innerWidth || 0)) return false;
      if (rect.top >= (viewport.height || window.innerHeight || 0)) return false;
      return true;
  }
  function framePathText(framePath) {
    return (framePath || []).join('>');
  }
  function depthOf(el) {
      let depth = 0;
      let current = el;
      while (current) {
        depth += 1;
      current = current.parentElement;
      }
      return depth;
  }
  function shouldKeep(el, tag, text) {
      if (tag === 'img') return true;
      if (tag === 'iframe' || tag === 'frame') return false;
      if (preferredTags.has(tag)) return !!text;
      if (leafTextTags.has(tag) && el.childElementCount === 0 && text.length >= 6) return true;
      return false;
  }

  function addBlock(item) {
    if (results.length >= maxBlocks) return;
    const key = [
      item.frame_path || 'top',
      item.tag_name || '',
      item.text || '',
      Math.round(item.bbox[0] || 0),
      Math.round(item.bbox[1] || 0),
      Math.round(item.bbox[2] || 0),
      Math.round(item.bbox[3] || 0)
    ].join('|');
    if (seen.has(key)) return;
    seen.add(key);
    results.push(item);
  }

  function collectFrameRefs(doc, framePath, offsetX, offsetY, depth) {
    const frameElements = Array.from(doc.querySelectorAll('iframe, frame'));
    frameElements.forEach((frameEl, index) => {
      const rect = frameEl.getBoundingClientRect();
      const ref = {
        frame_path: framePathText(framePath.concat(index)),
        parent_frame_path: framePathText(framePath),
        index: index,
        tag_name: (frameEl.tagName || '').toLowerCase(),
        src: frameEl.getAttribute('src') || '',
        name: frameEl.getAttribute('name') || frameEl.name || '',
        title: frameEl.getAttribute('title') || '',
        bbox: [
          Math.max(0, Math.round(rect.left + offsetX)),
          Math.max(0, Math.round(rect.top + offsetY)),
          Math.max(0, Math.round(rect.width)),
          Math.max(0, Math.round(rect.height))
        ],
        accessible: false,
        same_origin: false,
        url: '',
        depth: depth
      };
      try {
        const childWin = frameEl.contentWindow;
        if (childWin && childWin.document) {
          ref.accessible = true;
          ref.same_origin = true;
          ref.url = childWin.location.href || '';
          if (depth < maxFrameDepth) {
            collectWindow(childWin, offsetX + rect.left, offsetY + rect.top, framePath.concat(index), depth + 1, true);
          }
        }
      } catch (error) {
        ref.accessible = false;
        ref.same_origin = false;
        ref.error = String(error && error.name ? error.name : error || 'cross_origin');
      }
      iframeRefs.push(ref);
    });
  }

  function collectWindow(win, offsetX, offsetY, framePath, frameDepth, sameOrigin) {
    const viewport = win.visualViewport || { width: win.innerWidth, height: win.innerHeight };
    const root = win.document.body || win.document.documentElement;
    if (!root) return;
    const walker = win.document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT);
    let node;
    while ((node = walker.nextNode())) {
      if (results.length >= maxBlocks) break;
      const rect = node.getBoundingClientRect();
      if (!isVisible(node, rect)) continue;
      const tag = (node.tagName || '').toLowerCase();
      const text = cleanText(node.innerText || node.textContent || getFallbackText(node, tag));
      if (!shouldKeep(node, tag, text)) continue;
      const absLeft = Math.max(0, Math.round(rect.left + offsetX));
      const absTop = Math.max(0, Math.round(rect.top + offsetY));
      addBlock({
        tag_name: tag,
        text: text,
        bbox: [
          absLeft,
          absTop,
          Math.max(0, Math.round(rect.width)),
          Math.max(0, Math.round(rect.height))
        ],
        depth: depthOf(node),
        order: results.length,
        is_leaf: node.childElementCount === 0,
        visible: true,
        frame_path: framePathText(framePath),
        frame_depth: frameDepth,
        frame_same_origin: !!sameOrigin,
        frame_url: win.location.href || '',
        frame_width: viewport.width || win.innerWidth || 0,
        frame_height: viewport.height || win.innerHeight || 0
      });
    }
    collectFrameRefs(win.document, framePath, offsetX, offsetY, frameDepth);
  }

  collectWindow(window, 0, 0, ['top'], 0, true);
  return {
    width: window.innerWidth || (window.visualViewport && window.visualViewport.width) || 0,
    height: window.innerHeight || (window.visualViewport && window.visualViewport.height) || 0,
    scroll_x: window.scrollX || 0,
    scroll_y: window.scrollY || 0,
    blocks: results,
    iframe_refs: iframeRefs
  };
})()
"""
        dom_result = self.cdp_call(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True},
            websocket_url=ws_url,
            session_id=session_id,
            client=client,
        )
        return self._extract_eval_value(dom_result) if False else dom_result.get("result", {}).get("value", {})

    def capture_page_snapshot(self, scope="window"):
        normalized_scope = str(scope or "window").strip().lower()
        if normalized_scope == "fullscreen":
            return self._fullscreen_capture_snapshot()
        if self.use_playwright and _has_playwright():
            try:
                return self._playwright_capture_snapshot()
            except Exception as exc:
                self.last_error = str(exc)
        self.ensure()
        target, ws_url, session_info = self._resolve_page_connection(self.wait_for_target_url())
        if not target:
            raise RuntimeError("Current page target not found")
        if not ws_url:
            raise RuntimeError("Current page is missing websocket connection")

        session_id = None
        browser_client = None
        if session_info:
            browser_client = session_info.get("client")
            session_id = session_info.get("session_id")

        self._ensure_panel_entry_script(ws_url, session_id=session_id, client=browser_client)
        frame_tree_result = self.cdp_call("Page.getFrameTree", websocket_url=ws_url, session_id=session_id, client=browser_client)
        layout_result = self.cdp_call("Page.getLayoutMetrics", websocket_url=ws_url, session_id=session_id, client=browser_client)
        title_result = self.cdp_call(
            "Runtime.evaluate",
            {"expression": "document.title || ''", "returnByValue": True},
            websocket_url=ws_url,
            session_id=session_id,
            client=browser_client,
        )
        text_result = self.cdp_call(
            "Runtime.evaluate",
            {
                "expression": "(document.body && document.body.innerText) ? document.body.innerText : ''",
                "returnByValue": True,
            },
            websocket_url=ws_url,
            session_id=session_id,
            client=browser_client,
        )
        dom_result = self.cdp_call(
            "Runtime.evaluate",
            {
                "expression": "document.documentElement ? document.documentElement.outerHTML : ''",
                "returnByValue": True,
            },
            websocket_url=ws_url,
            session_id=session_id,
            client=browser_client,
        )
        window_metrics_result = self.cdp_call(
            "Runtime.evaluate",
            {
                "expression": """
(() => {
  const vv = window.visualViewport || {};
  const screenX = Number(window.screenX || window.screenLeft || 0);
  const screenY = Number(window.screenY || window.screenTop || 0);
  const outerWidth = Number(window.outerWidth || 0);
  const outerHeight = Number(window.outerHeight || 0);
  const innerWidth = Number(window.innerWidth || vv.width || 0);
  const innerHeight = Number(window.innerHeight || vv.height || 0);
  const visualOffsetLeft = Number(vv.offsetLeft || 0);
  const visualOffsetTop = Number(vv.offsetTop || 0);
  const chromeLeft = Math.max(0, (outerWidth - innerWidth) / 2);
  const chromeTop = Math.max(0, outerHeight - innerHeight);
  return {
    screen_x: screenX,
    screen_y: screenY,
    outer_width: outerWidth,
    outer_height: outerHeight,
    inner_width: innerWidth,
    inner_height: innerHeight,
    device_pixel_ratio: Number(window.devicePixelRatio || 1),
    visual_offset_left: visualOffsetLeft,
    visual_offset_top: visualOffsetTop,
    desktop_offset_x: screenX + chromeLeft + visualOffsetLeft,
    desktop_offset_y: screenY + chromeTop + visualOffsetTop
  };
})()
""",
                "returnByValue": True,
            },
            websocket_url=ws_url,
            session_id=session_id,
            client=browser_client,
        )
        dom_blocks_result = self._extract_dom_blocks(ws_url, session_id=session_id, client=browser_client)

        frame_tree = frame_tree_result.get("frameTree", {})
        iframe_count = self._count_child_frames(frame_tree)
        viewport = self._extract_viewport(layout_result)
        viewport.update(self._extract_eval_object(window_metrics_result, default={}))
        screenshot_base64 = self._capture_viewport_screenshot(ws_url, viewport, session_id=session_id, client=browser_client)

        if browser_client:
            try:
                browser_client.close()
            except Exception:
                pass

        return {
            "target": target,
            "url": target.get("url") or "",
            "title": self._extract_eval_value(title_result),
            "screen_text": self._extract_eval_value(text_result),
            "dom_html": self._extract_eval_value(dom_result),
            "dom_blocks": (dom_blocks_result or {}).get("blocks", []),
            "iframe_refs": (dom_blocks_result or {}).get("iframe_refs", []),
            "frame_tree": frame_tree,
            "iframe_count": iframe_count,
            "viewport": viewport,
            "capture_mode": "dom_first",
            "capture_scope": "window",
            "screenshot_base64": screenshot_base64,
        }
