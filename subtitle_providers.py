from __future__ import annotations

import json
import re
import time
from functools import lru_cache
from html.parser import HTMLParser
from http.cookiejar import CookieJar
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urljoin, urlsplit
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener

from subtitle_core import Candidate, Media, episode_pairs, is_persian_label, normalized


_MAX_RESPONSE = 20 * 1024 * 1024
_ORDINALS = {word: number for number, word in enumerate(
    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth".split(), 1
)}


class SiteError(OSError):
    pass


class SiteRedirect(HTTPRedirectHandler):
    def __init__(self, allowed: tuple[str, ...]):
        self.allowed = allowed

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        ensure_host(newurl, self.allowed)
        redirect = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirect and urlsplit(req.full_url).hostname != urlsplit(newurl).hostname:
            for key in ("Authorization", "X-api-key"):
                redirect.remove_header(key)
        return redirect


def ensure_host(url: str, allowed: tuple[str, ...]) -> None:
    parsed = urlsplit(url)
    hostname = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443)
            or not any(hostname == host or hostname.endswith("." + host) for host in allowed)):
        raise SiteError("پیوند دانلود خارج از دامنهٔ سرویس است")


class Site:
    name: str
    domains: tuple[str, ...]
    base: str
    interval = 0.35

    def __init__(self, headers: dict[str, str] | None = None):
        self.headers = headers or {}
        self.opener = build_opener(SiteRedirect(self.domains), HTTPCookieProcessor(CookieJar()))
        self.last_request = 0.0
        self.cooldown_until = 0.0

    def get(self, path: str, params: dict | None = None, *, referer: str = "") -> bytes:
        url = urljoin(self.base, path)
        ensure_host(url, self.domains)
        if params:
            url += ("&" if "?" in url else "?") + urlencode(params)
        if time.monotonic() < self.cooldown_until:
            raise SiteError("محدودیت تعداد درخواست‌های سایت (HTTP 429)")
        pause = self.interval - (time.monotonic() - self.last_request)
        if pause > 0:
            time.sleep(pause)
        self.last_request = time.monotonic()
        request = Request(url, headers={"User-Agent": "PersianSubtitleFinder/1.0",
                                        "Accept": "*/*"})
        if urlsplit(url).hostname == urlsplit(self.base).hostname:
            for key, value in self.headers.items():
                request.add_unredirected_header(key, value)
        if referer:
            request.add_header("Referer", referer)
        try:
            with self.opener.open(request, timeout=12) as response:
                value = response.read(_MAX_RESPONSE + 1)
        except HTTPError as error:
            if error.code == 429:
                retry = error.headers.get("Retry-After") or ""
                wait = max(60, int(retry)) if retry.isascii() and retry.isdecimal() and len(retry) < 10 else 60
                self.cooldown_until = time.monotonic() + wait
            messages = {401: "کلید API پذیرفته نشد", 403: "سایت درخواست را نپذیرفت",
                        404: "صفحه یا فایل پیدا نشد", 429: "محدودیت تعداد درخواست‌های سایت"}
            raise SiteError(f"{messages.get(error.code, 'خطای سرویس')} (HTTP {error.code})") from None
        except (URLError, TimeoutError, ConnectionError):
            raise SiteError("برقراری ارتباط با سایت ممکن نشد") from None
        if len(value) > _MAX_RESPONSE:
            raise SiteError("پاسخ سایت بیش از حد بزرگ است")
        return value

    def get_json(self, path: str, params: dict) -> dict:
        try:
            data = json.loads(self.get(path, params))
        except (UnicodeError, json.JSONDecodeError):
            raise SiteError("پاسخ API قابل خواندن نبود") from None
        if not isinstance(data, dict) or data.get("status") is False or data.get("success") is False:
            raise SiteError("API پاسخ موفق برنگرداند")
        return data


def parse_number(value) -> int | None:
    match = re.fullmatch(r"(?:season\s*)?(\d+)", str(value or "").strip(), re.I)
    return int(match[1]) if match else None


def values(data: dict, *keys: str) -> list[dict]:
    for key in keys:
        result = data.get(key)
        if isinstance(result, list):
            return [item for item in result if isinstance(item, dict)]
        if isinstance(result, dict):
            for inner in keys:
                if isinstance(result.get(inner), list):
                    return [item for item in result[inner] if isinstance(item, dict)]
    raise SiteError("ساختار پاسخ سایت تغییر کرده یا نتیجه قابل خواندن نیست")


def release_strings(item: dict) -> tuple[str, ...]:
    items = []
    for key in ("releaseInfo", "release_info", "releases", "release_name", "name", "file_name", "filename", "release"):
        value = item.get(key)
        if isinstance(value, list):
            items.extend(part for part in value if isinstance(part, str))
        elif isinstance(value, str):
            items.extend(line.strip() for line in value.splitlines() if line.strip())
    for unpacked in item.get("unpack_files") or []:
        if isinstance(unpacked, dict):
            name = unpacked.get("file_name") or unpacked.get("filename") or unpacked.get("name")
            if isinstance(name, str):
                items.append(name)
    return tuple(dict.fromkeys(items))


def matching_title(row: dict, title: str, year: int | None) -> bool:
    label = str(row.get("title") or row.get("name") or "")
    trailing_year = re.search(r"\((\d{4})\)\s*$", label)
    actual_year = parse_number(row.get("year") or row.get("releaseYear"))
    if trailing_year:
        actual_year = actual_year or int(trailing_year[1])
        label = label[:trailing_year.start()]
    labels = [label, str(row.get("originalTitle") or row.get("original_name") or "")]
    if normalized(title) not in {normalized(item) for item in labels}:
        return False
    return year is None or actual_year == year


def subtitle_language(row: dict) -> bool:
    keys = ("lang", "language", "languageCode", "language_code", "languageName", "langCode")
    labels = [str(row[key]) for key in keys if row.get(key)]
    return bool(labels and any(is_persian_label(label) for label in labels))


def release_episode(media: Media, releases: tuple[str, ...]) -> bool:
    return any((media.season, media.episode) in episode_pairs(release) for release in releases)


class SubSource(Site):
    name = "SubSource"
    base = "https://api.subsource.net/api/v1/"
    domains = ("subsource.net",)
    interval = 1.05

    def __init__(self, key: str):
        super().__init__({"X-API-Key": key})

    @lru_cache(maxsize=512)
    def title_ids(self, title: str, year: int | None, season: int | None) -> tuple[str, ...]:
        params = {"searchType": "text", "q": title}
        if season is not None:
            params["season"] = season
        rows = values(self.get_json("movies/search", params), "data", "movies", "results")
        result = []
        for row in rows:
            title_type = normalized(str(row.get("type") or ""))
            found_season = parse_number(row.get("season") or row.get("seasonNumber"))
            label = str(row.get("title") or row.get("name") or "")
            extracted = re.search(r"\s*[-–:]?\s+season\s+(\d+)\s*$", label, re.I)
            if extracted:
                found_season = found_season or int(extracted[1])
                row = dict(row, title=label[:extracted.start()])
            if season is None:
                if found_season is not None or title_type in {"tv", "series", "tv series", "tv show"}:
                    continue
            elif found_season != season:
                continue
            identifier = row.get("movieId") or row.get("id") or row.get("_id")
            if identifier and matching_title(row, title, year):
                result.append(str(identifier))
        return tuple(dict.fromkeys(result))

    @lru_cache(maxsize=200)
    def title_subtitles(self, identifier: str) -> tuple[dict, ...]:
        results = []
        for page in range(1, 11):
            data = self.get_json("subtitles", {"movieId": identifier, "language": "farsi_persian",
                                               "sort": "rating", "page": page, "limit": 100})
            batch = values(data, "data", "subtitles", "results")
            results.extend(batch)
            more = data.get("pagination") or {}
            if not batch or page >= (parse_number(more.get("pages") or more.get("totalPages")) or 1):
                break
        return tuple(results)

    def search(self, media: Media) -> list[Candidate]:
        result = []
        for identifier in self.title_ids(media.title, media.year, media.season):
            for item in self.title_subtitles(identifier):
                if not subtitle_language(item):
                    continue
                reference = item.get("subtitleId") or item.get("id") or item.get("_id")
                releases = release_strings(item)
                exact = release_episode(media, releases) if media.episode is not None else False
                if reference and (media.episode is None or exact or not any(episode_pairs(name) for name in releases)):
                    result.append(Candidate(self.name, str(reference), releases, exact))
        return result

    def download(self, candidate: Candidate) -> bytes:
        return self.get(f"subtitles/{quote(candidate.reference, safe='')}/download")


class SubDL(Site):
    name = "SubDL"
    base = "https://api.subdl.com/api/v2/"
    domains = ("subdl.com",)

    def __init__(self, key: str):
        super().__init__({"Authorization": f"Bearer {key}"})

    @lru_cache(maxsize=512)
    def title_ids(self, title: str, year: int | None, kind: str) -> tuple[str, ...]:
        response = self.get_json("movies/search", {"q": title, "type": kind})
        rows = values(response, "results", "data", "movies")
        return tuple(str(item["sd_id"]) for item in rows if item.get("sd_id")
                     and str(item.get("type") or kind).casefold() == kind and matching_title(item, title, year))

    def search(self, media: Media) -> list[Candidate]:
        kind = "tv" if media.episode is not None else "movie"
        result = []
        for identifier in self.title_ids(media.title, media.year, kind):
            params = {"sd_id": identifier, "type": kind, "languages": "fa", "unpack": 1}
            if media.episode is not None:
                params.update(season=media.season, episode=media.episode)
            response = self.get_json("subtitles/search", params)
            for item in values(response, "subtitles", "data", "results"):
                if not subtitle_language(item):
                    continue
                releases = release_strings(item)
                exact = False
                if media.episode is not None:
                    pairs = set().union(*(episode_pairs(part) for part in releases))
                    reported_season = parse_number(item.get("season"))
                    reported_episode = parse_number(item.get("episode"))
                    if (reported_season is not None and reported_season != media.season
                            or reported_episode is not None and reported_episode != media.episode):
                        continue
                    exact = (media.season, media.episode) in pairs or (
                        reported_season == media.season and reported_episode == media.episode)
                    if pairs and not exact:
                        continue
                    if not pairs and not item.get("full_season"):
                        exact = True  # The query applies an exact season/episode filter.
                reference = item.get("n_id") or item.get("nId")
                if reference:
                    path = f"subtitles/{quote(str(reference), safe='')}/download?format=zip"
                elif item.get("url"):
                    path = urljoin("https://dl.subdl.com/", str(item["url"]))
                else:
                    continue
                result.append(Candidate(self.name, path, releases, exact))
        return result

    def download(self, candidate: Candidate) -> bytes:
        return self.get(candidate.reference)


class SubtitlePage(HTMLParser):
    """Read the public anchors and release labels from Subf2m."""

    def __init__(self, html: bytes):
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str, str]] = []
        self.rows: list[tuple[list[str], str]] = []
        self._anchor: tuple[str, str, list[str]] | None = None
        self._row: tuple[list[str], list[str]] | None = None
        self._row_tag = ""
        self._row_depth = 0
        self.feed(html.decode("utf-8", errors="replace"))

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if self._row is not None and tag == self._row_tag:
            self._row_depth += 1
        elif self._row is None and (tag == "tr" or tag == "li" and "item" in attributes.get("class", "").split()):
            self._row = ([], [])
            self._row_tag = tag
            self._row_depth = 1
        if tag == "a" and attributes.get("href"):
            href = attributes["href"]
            self._anchor = (href, attributes.get("id", ""), [])
            if self._row is not None:
                self._row[0].append(href)

    def handle_endtag(self, tag):
        if tag == "a" and self._anchor is not None:
            href, identifier, parts = self._anchor
            self.links.append((href, " ".join(parts), identifier))
            self._anchor = None
        if self._row is not None and tag == self._row_tag:
            self._row_depth -= 1
            if not self._row_depth:
                paths, parts = self._row
                self.rows.append((paths, "\n".join(parts)))
                self._row = None

    def handle_data(self, data):
        text = " ".join(data.split())
        if text and self._anchor is not None:
            self._anchor[2].append(text)
        if text and self._row is not None:
            self._row[1].append(text)


def subf2m_title(label: str, path: str, title: str, year: int | None, season: int | None) -> bool:
    title_slug = normalized(title)
    text = normalized(label)
    slug = normalized(urlsplit(path).path.rsplit("/", 1)[-1])
    if season is not None:
        for value in (text, slug):
            value = re.sub(r"\b(?:19|20)\d{2}\b", "", value).strip()
            match = re.fullmatch(r"(.+?)\s+(?:season\s+(\d+)|(\w+)\s+season)", value)
            if match and match[1] == title_slug:
                number = int(match[2]) if match[2] else _ORDINALS.get(match[3])
                if number == season:
                    return True
        return False
    for value in (text, slug):
        match = re.fullmatch(r"(.+?)(?:\s+((?:19|20)\d{2}))?", value)
        if match and match[1] == title_slug and (year is None or match[2] == str(year)):
            return True
    return False


class Subf2m(Site):
    name = "Subf2m"
    base = "https://subf2m.co/"
    domains = ("subf2m.co", "isubcdn.com")
    interval = 0.7

    @lru_cache(maxsize=512)
    def title_paths(self, title: str, year: int | None, season: int | None) -> tuple[str, ...]:
        page = SubtitlePage(self.get("subtitles/searchbytitle", {"query": title, "l": ""}))
        results = []
        for href, label, _ in page.links:
            path = urlsplit(href).path.rstrip("/")
            if re.fullmatch(r"/subtitles/[^/]+", path) and subf2m_title(label, path, title, year, season):
                results.append(path)
        return tuple(dict.fromkeys(results))

    @lru_cache(maxsize=200)
    def persian_list(self, path: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
        try:
            page = SubtitlePage(self.get(path + "/farsi_persian"))
        except SiteError as error:
            if "HTTP 404" in str(error):
                return ()
            raise
        releases: dict[str, list[str]] = {}
        for href, label, _ in page.links:
            path = urlsplit(href).path
            if re.fullmatch(r"/subtitles/[^/]+/farsi_persian/\d+/?", path, re.I):
                releases.setdefault(path, []).append(label)
        for links, content in page.rows:
            for href in links:
                path = urlsplit(href).path
                if path in releases:
                    releases[path].extend(content.splitlines())
        return tuple((path, tuple(dict.fromkeys(parts))) for path, parts in releases.items())

    def search(self, media: Media) -> list[Candidate]:
        matches = []
        for title_path in self.title_paths(media.title, media.year, media.season):
            for href, releases in self.persian_list(title_path):
                exact = release_episode(media, releases) if media.episode is not None else False
                if media.episode is not None and not exact and any(episode_pairs(name) for name in releases):
                    continue
                matches.append(Candidate(self.name, href, releases, exact, urljoin(self.base, href)))
        return matches

    def download(self, candidate: Candidate) -> bytes:
        page = SubtitlePage(self.get(candidate.reference))
        for href, _, identifier in page.links:
            if identifier.casefold() == "downloadbutton":
                return self.get(href, referer=candidate.page)
        raise SiteError("پیوند مستقیم دانلود در صفحهٔ سایت پیدا نشد")
