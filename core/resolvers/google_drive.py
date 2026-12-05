import re
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse

from .base import BaseResolver, ResolvedDownload, ResolveError


DRIVE_HOSTS = frozenset({
    "drive.google.com", "docs.google.com", "drive.usercontent.google.com",
})
_DOWNLOAD_HOST = "drive.usercontent.google.com"
_LOGIN_HOST = "accounts.google.com"
_PRESERVED_PARAMS = ("resourcekey", "authuser")
_FILE_PATH = re.compile(r"^/file/d/([^/]+)(?:/|$)")


class _DownloadFormParser(HTMLParser):
    def __init__(self, url):
        super().__init__()
        self.url = url
        self.origin = urlparse(url)
        self.action = None
        self.hidden_fields = []
        self._in_form = False
        self._in_download_form = False
        self._name_span_depth = 0
        self._in_name_link = False
        self._name_text = []
        self._name_link_text = []
        self.login_form = False

    @property
    def filename(self):
        return ("".join(self._name_link_text).strip() or "".join(self._name_text).strip()) or None

    def handle_starttag(self, tag, attrs):
        attrs = {name: value or "" for name, value in attrs}
        if tag == "form":
            self._in_form = True
            self._start_form(attrs)
        elif tag == "input" and self._in_form:
            input_type = attrs.get("type", "").lower()
            if input_type == "password":
                self.login_form = True
            elif self._in_download_form and input_type == "hidden" and attrs.get("name"):
                self.hidden_fields.append((attrs["name"], attrs.get("value", "")))
        elif tag == "span":
            if self._name_span_depth or "uc-name-size" in attrs.get("class", "").split():
                self._name_span_depth += 1
        elif tag == "a" and self._name_span_depth:
            self._in_name_link = True

    def _start_form(self, attrs):
        self._in_download_form = False
        action_value = attrs.get("action", "").strip()
        try:
            action = urlparse(urljoin(self.url, action_value))
        except ValueError:
            return
        form_id = attrs.get("id", "").lower()
        if (action.hostname == _LOGIN_HOST or "servicelogin" in action.path.lower()
                or form_id in {"gaia_loginform", "login-form", "loginform"}):
            self.login_form = True
        if self.action is not None or action.scheme not in ("http", "https"):
            return
        if action.username is not None or action.password is not None:
            return

        is_download_action = (
            action.hostname in {_DOWNLOAD_HOST, "usercontent.google.com"}
            and action.path.rstrip("/") == "/download"
        ) or (action.hostname == "drive.google.com" and action.path.rstrip("/") == "/uc")
        same_origin = (action.scheme, action.netloc) == (self.origin.scheme, self.origin.netloc)
        if (action_value and is_download_action) or (form_id == "download-form" and same_origin):
            self.action = action
            self._in_download_form = True

    def handle_endtag(self, tag):
        if tag == "form":
            self._in_form = False
        elif tag == "span" and self._name_span_depth:
            self._name_span_depth -= 1
            if not self._name_span_depth:
                self._in_name_link = False
        elif tag == "a":
            self._in_name_link = False

    def handle_data(self, data):
        if self._name_span_depth:
            self._name_text.append(data)
            if self._in_name_link:
                self._name_link_text.append(data)


class GoogleDriveResolver(BaseResolver):
    def _get_file_id(self, parsed):
        if parsed.hostname == "drive.google.com":
            path_match = _FILE_PATH.match(parsed.path)
            if path_match:
                return path_match.group(1)
            paths = ("/open", "/uc")
        elif parsed.hostname == "docs.google.com":
            paths = ("/uc",)
        elif parsed.hostname == _DOWNLOAD_HOST:
            paths = ("/download",)
        else:
            return None
        if parsed.path.rstrip("/") in paths:
            return dict(parse_qsl(parsed.query)).get("id")
        return None

    def matches(self, url):
        return bool(self._get_file_id(urlparse(url)))

    def matches_html(self, url):
        return urlparse(url).hostname in DRIVE_HOSTS | {_LOGIN_HOST, "usercontent.google.com"}

    async def resolve(self, url, session, headers):
        parsed = urlparse(url)
        original = dict(parse_qsl(parsed.query, keep_blank_values=True))
        params = {
            "id": self._get_file_id(parsed),
            "export": "download",
            "confirm": "t",
        }
        if parsed.hostname == _DOWNLOAD_HOST:
            # Conserva los tokens de enlaces de confirmación que ya son directos.
            params.update(original)
        else:
            params.update((key, original[key]) for key in _PRESERVED_PARAMS if key in original)
        return ResolvedDownload(f"https://{_DOWNLOAD_HOST}/download?{urlencode(params)}")

    async def resolve_html(self, url, html_text, session, headers):
        lower_html = html_text.casefold()
        if "too many users have viewed or downloaded" in lower_html or "demasiados usuarios" in lower_html:
            raise ResolveError("Google Drive ha superado la cuota de descargas de este archivo")
        if re.search(r"\b(?:g-recaptcha|h-captcha|recaptcha_challenge)\b", lower_html):
            raise ResolveError("Google Drive requiere completar un CAPTCHA en el navegador")

        parser = _DownloadFormParser(url)
        parser.feed(html_text)
        parser.close()
        if urlparse(url).hostname == _LOGIN_HOST or parser.login_form or (
            parser.action is None and ("accounts.google.com" in lower_html or "servicelogin" in lower_html)
        ):
            raise ResolveError("Google Drive requiere iniciar sesión para descargar el archivo")
        if parser.action is None:
            return None

        hidden_names = {name for name, _ in parser.hidden_fields}
        query = [
            (name, value)
            for name, value in parse_qsl(parser.action.query, keep_blank_values=True)
            if name not in hidden_names
        ]
        query.extend(parser.hidden_fields)
        names = {name for name, _ in query}
        original = dict(parse_qsl(urlparse(url).query, keep_blank_values=True))
        query.extend((key, original[key]) for key in _PRESERVED_PARAMS if key in original and key not in names)
        return ResolvedDownload(
            parser.action._replace(query=urlencode(query), fragment="").geturl(),
            suggested_filename=parser.filename,
        )
